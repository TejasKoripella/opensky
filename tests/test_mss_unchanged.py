"""An unchanged screen is copied and compared, not shrunk again."""

import unittest
from types import SimpleNamespace

from PIL import Image

from freefall.capture.backends import DXGIBackend, MSSBackend
from freefall.capture.gate import ChangeGate, downscale
from freefall.types import DisplayGeometry

W, H = 64, 40
DISPLAY = DisplayGeometry(1, 0, 0, W, H, 1.0)


def screen(shade=0, w=W, h=H):
    return bytearray(bytes((shade, 20, 30, 255)) * (w * h))


class FakeMSS:
    """Stands for mss.MSS: a new buffer for each screenshot, as the real one."""

    now = screen()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def grab(self, region):
        w, h = region["width"], region["height"]
        return SimpleNamespace(raw=bytearray(self.now[: w * h * 4]), size=(w, h))


def backend():
    b = MSSBackend.__new__(MSSBackend)
    b._mss, b._last = FakeMSS, None
    return b


class UnchangedScreenTests(unittest.TestCase):
    def setUp(self):
        FakeMSS.now = screen()

    def test_same_pixels_same_picture(self):
        b = backend()
        first = b.grab(DISPLAY, 32)
        self.assertEqual(first.size, (32, 20))
        self.assertIs(b.grab(DISPLAY, 32), first)

    def test_one_pixel_is_a_new_picture(self):
        b = backend()
        first = b.grab(DISPLAY, 1280)
        FakeMSS.now[4 * (W * 7 + 5)] = 255
        second = b.grab(DISPLAY, 1280)
        self.assertIsNot(second, first)
        self.assertEqual(second.getpixel((5, 7)), (30, 20, 255))
        self.assertEqual(first.getpixel((5, 7)), (30, 20, 0))

    def test_same_picture_as_before_this_change(self):
        FakeMSS.now = bytearray((i * 7 + i // 256) % 256 for i in range(W * H * 4))
        want = downscale(Image.frombytes("RGB", (W, H), bytes(FakeMSS.now), "raw", "BGRX"), 32)
        b = backend()
        for _ in range(2):
            self.assertEqual(b.grab(DISPLAY, 32).tobytes(), want.tobytes())

    def test_another_size_or_display_is_not_mixed_up(self):
        b = backend()
        self.assertEqual(b.grab(DISPLAY, 32).size, (32, 20))
        self.assertEqual(b.grab(DISPLAY, 16).size, (16, 10))
        left = b.grab(DISPLAY, 16)
        self.assertIsNot(b.grab(DisplayGeometry(2, W, 0, W, H, 1.0), 16), left)
        # As many pixels in another shape.
        self.assertEqual(b.grab(DisplayGeometry(1, 0, 0, H, W, 1.0), 1280).size, (H, W))

    def test_the_change_gate_still_keeps_heartbeats(self):
        b, gate = backend(), ChangeGate(heartbeat_s=2.0)
        kept = [gate.check(b.grab(DISPLAY, 32), t)[:2] for t in (0.0, 0.5, 2.0, 2.5)]
        self.assertEqual(kept, [(True, True), (False, False), (True, False), (False, False)])
        FakeMSS.now = screen(200)
        self.assertEqual(gate.check(b.grab(DISPLAY, 32), 3.0)[:2], (True, True))

    def test_a_region_is_always_read_again(self):
        b = backend()
        self.assertIsNot(b.grab_region(0, 0, 8, 8), b.grab_region(0, 0, 8, 8))

    def test_the_copy_is_freed_once_dxgi_serves(self):
        class Screen:
            ready = False

            def next_frame(self):
                return self.ready

            def read(self, x, y, w, h):
                return Image.new("RGB", (w, h))

        mss, duplication = backend(), Screen()
        d = DXGIBackend(open_screen=lambda *area: duplication, fallback=mss)
        first = d.grab(DISPLAY, 32)  # nothing from Windows yet: mss's picture
        self.assertIsNone(mss._last)
        self.assertIs(d.grab(DISPLAY, 32), first)
        mss.grab(DISPLAY, 32)
        duplication.ready = True
        d.grab(DISPLAY, 32)
        self.assertIsNone(mss._last)


if __name__ == "__main__":
    unittest.main()
