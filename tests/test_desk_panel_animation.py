"""Tests for Windows panel animation caching and interior dirty-rect fast paths."""

from __future__ import annotations

import unittest

from PIL import Image, ImageChops

from freefall.desk import look
from freefall.desk.glass import pixels
from freefall.desk.paint import Painter, Stage, _scale_lut, _scaled_ring
from freefall.desk.panel import Panel


class DeskPanelAnimationTests(unittest.TestCase):
    def test_interior_stage_cut_is_pixel_identical_to_full_cut(self):
        for theme in (look.DARK, look.LIGHT):
            for scale in (1.0, 1.25, 1.5, 2.0):
                p = Panel(None, lambda *a, **k: None)
                p.painter = Painter(scale, theme)
                p.stage = Stage(p.painter)
                p.handle("task", {"text": "Open Chrome and check the weather"})
                p.handle("step", {"id": 1, "text": "Press Chrome", "state": "now"})
                now = p.now()
                p.frame(now)
                changed, _ = p.stage.frame(now + 0.5)
                self.assertTrue(changed)
                full = p.stage.cut()
                for box in changed:
                    patch = p.stage.cut(box)
                    expected = full.crop(box)
                    self.assertEqual(patch.mode, expected.mode)
                    self.assertEqual(patch.size, expected.size)
                    diff = ImageChops.difference(patch, expected).getbbox()
                    self.assertIsNone(diff, f"mismatch for theme={theme.dark} scale={scale} box={box}")

    def test_listening_and_thinking_render_cleanly_with_cached_rings(self):
        _scaled_ring.cache_clear()
        _scale_lut.cache_clear()
        p = Panel(None, lambda *a, **k: None)
        p.painter = Painter(1.25, look.DARK)
        p.stage = Stage(p.painter)
        p.handle("state", {"state": "idle"})
        p.talk(True)
        now = p.now()
        for i in range(5):
            p.handle("level", {"v": 0.2 + 0.15 * i})
        p.frame(now)
        for i in range(1, 61):
            changed, due = p.stage.frame(now + i / 60.0)
            self.assertIsNotNone(due)
            if changed:
                full = p.stage.cut()
                for box in changed:
                    self.assertIsNone(ImageChops.difference(p.stage.cut(box), full.crop(box)).getbbox())
        info = _scaled_ring.cache_info()
        self.assertGreater(info.hits, info.misses)

        # Thinking state (shimmer + spinner + clock)
        p2 = Panel(None, lambda *a, **k: None)
        p2.painter = Painter(1.25, look.LIGHT)
        p2.stage = Stage(p2.painter)
        p2.handle("task", {"text": "Check email"})
        now2 = p2.now()
        p2.frame(now2)
        for i in range(1, 45):
            changed, _ = p2.stage.frame(now2 + i / 60.0)
            if changed:
                full = p2.stage.cut()
                for box in changed:
                    self.assertIsNone(ImageChops.difference(p2.stage.cut(box), full.crop(box)).getbbox())

    def test_glass_pixels_rgb_matches_premultiplied_bgra(self):
        img = Image.new("RGB", (17, 11), (0x12, 0x34, 0x56))
        self.assertEqual(pixels(img), img.convert("RGBa").tobytes("raw", "BGRa"))
        rgba = Image.new("RGBA", (17, 11), (0x80, 0x40, 0x20, 0x80))
        self.assertEqual(pixels(rgba), bytes([0x10, 0x20, 0x40, 0x80]) * (17 * 11))


if __name__ == "__main__":
    unittest.main()
