"""Tests for ChangeGate single-diff/same-image fast paths and Capturer heartbeat JPEG reuse."""

from __future__ import annotations

import unittest
from unittest import mock

from PIL import Image, ImageDraw

from freefall.capture import capturer as capturer_mod
from freefall.capture import gate as gate_mod
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate, changed_inside, encode_jpeg
from freefall.types import DisplayGeometry


class _FakeClock:
    def __init__(self, t: float = 0.0):
        self.t = t

    def now(self) -> float:
        return self.t


class _FakeBackend:
    name = "fake"

    def __init__(self, img: Image.Image):
        self.img = img

    def grab(self, display, max_edge: int) -> Image.Image:
        return self.img


class CaptureHeartbeatCacheTests(unittest.TestCase):
    def test_change_gate_skips_diff_when_same_image_returned(self):
        img = Image.new("RGB", (640, 360), (20, 40, 60))
        gate = ChangeGate(threshold=1.5, heartbeat_s=2.0, peak=25.0)
        keep, changed, score = gate.check(img, 0.0)
        self.assertEqual((keep, changed, score), (True, True, 255.0))

        with mock.patch.object(gate_mod.ImageChops, "difference", side_effect=AssertionError("should not diff")):
            self.assertEqual(gate.check(img, 0.5), (False, False, 0.0))
            self.assertEqual(gate.check(img, 2.5), (True, False, 0.0))

    def test_change_gate_computes_single_difference_when_peak_enabled(self):
        base = Image.new("RGB", (640, 360), (30, 30, 30))
        spot = base.copy()
        ImageDraw.Draw(spot).rectangle((100, 100, 140, 140), fill=(240, 240, 240))
        gate = ChangeGate(threshold=5.0, heartbeat_s=10.0, peak=40.0)
        gate.check(base, 0.0)

        with mock.patch.object(gate_mod.ImageChops, "difference", wraps=gate_mod.ImageChops.difference) as spy:
            keep, changed, score = gate.check(spot, 0.5)
        self.assertEqual(spy.call_count, 1)
        self.assertTrue(keep)
        self.assertTrue(changed)
        self.assertLess(score, 5.0)

    def test_capturer_reuses_jpeg_on_heartbeat_for_same_image(self):
        img = Image.new("RGB", (640, 360), (80, 90, 100))
        backend = _FakeBackend(img)
        clock = _FakeClock(0.0)
        display = DisplayGeometry(1, 0, 0, 640, 360, scale=1.0)
        cap = Capturer(backend, display, clock, gate=ChangeGate(threshold=1.5, heartbeat_s=2.0))

        with mock.patch.object(capturer_mod, "encode_jpeg", wraps=encode_jpeg) as enc:
            f1 = cap.capture_once()
            self.assertIsNotNone(f1)
            self.assertEqual(enc.call_count, 1)

            # Unchanged before heartbeat: dropped.
            clock.t = 1.0
            self.assertIsNone(cap.capture_once())
            self.assertEqual(enc.call_count, 1)

            # Heartbeat with same Image object: reuses cached JPEG bytes.
            clock.t = 2.5
            f2 = cap.capture_once()
            self.assertIsNotNone(f2)
            self.assertFalse(f2.changed)
            self.assertIs(f2.jpeg, f1.jpeg)
            self.assertEqual(enc.call_count, 1)

            # Quality change invalidates cached JPEG.
            cap.jpeg_quality = 85
            clock.t = 5.0
            f3 = cap.capture_once()
            self.assertIsNotNone(f3)
            self.assertEqual(enc.call_count, 2)

            # New image object encodes fresh JPEG.
            backend.img = Image.new("RGB", (640, 360), (200, 10, 10))
            clock.t = 5.5
            f4 = cap.capture_once()
            self.assertIsNotNone(f4)
            self.assertTrue(f4.changed)
            self.assertEqual(enc.call_count, 3)

    def test_changed_inside_detects_text_change_with_luma_draft(self):
        a = Image.new("RGB", (320, 120), (255, 255, 255))
        b = a.copy()
        ImageDraw.Draw(b).rectangle((40, 40, 80, 56), fill=(0, 0, 0))
        ja, jb = encode_jpeg(a, 75), encode_jpeg(b, 75)
        self.assertFalse(changed_inside(ja, ja, (20, 20, 120, 60)))
        self.assertTrue(changed_inside(ja, jb, (20, 20, 120, 60)))


if __name__ == "__main__":
    unittest.main()
