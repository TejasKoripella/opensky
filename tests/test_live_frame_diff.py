"""Tests for LiveAgent draft-mode frame diffing, fast voiced check, and bounded diagnostics."""

from __future__ import annotations

import asyncio
import math
import struct
import time
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from freefall.capture.ring import FrameRing
from freefall.live import agent as agent_mod
from freefall.live.agent import METRICS_KEPT, TRACE_KEPT, LiveAgent, diff_box, voiced
from freefall.live.base import LiveEvent
from freefall.types import Frame


def _encode(img: Image.Image, quality: int = 75) -> bytes:
    buf = BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _frame(img: Image.Image, t: float, seq: int = 0) -> Frame:
    return Frame(_encode(img), img.width, img.height, t, seq=seq)


class FakeBackend:
    name = model = "test"
    max_fps = 100.0

    def __init__(self, *, prefers_crops: bool = False):
        self.prefers_crops = prefers_crops
        self.q: asyncio.Queue = asyncio.Queue()
        self.frames: list[tuple[Frame, str]] = []
        self.audio: list[bytes] = []

    async def connect(self, system, tools):
        pass

    async def send_audio(self, pcm, rate):
        self.audio.append(pcm)

    async def send_frame(self, frame, note=""):
        self.frames.append((frame, note))
        return True

    async def send_text(self, text):
        pass

    async def send_tool_result(self, call_id, name, result):
        pass

    async def events(self):
        while True:
            yield await self.q.get()

    async def close(self):
        pass


class FakeSession:
    def __init__(self):
        self.clock = SimpleNamespace(now=time.monotonic)
        self.ring = FrameRing()
        self.sent = []
        self.live = None

    async def emit(self, kind, **data):
        self.sent.append((kind, data))

    async def emit_media(self, kind, payload):
        pass

    async def stop(self):
        pass

    async def live_stop(self, *, disconnected=False):
        self.live = None


class LiveFrameDiffTests(unittest.IsolatedAsyncioTestCase):
    def test_identical_jpeg_skips_decode(self):
        a = LiveAgent(FakeSession(), FakeBackend(), SimpleNamespace(stats={}), None)
        img = Image.new("RGB", (640, 360), (40, 80, 120))
        f1 = _frame(img, 1.0, seq=1)
        f2 = Frame(f1.jpeg, f1.width, f1.height, 2.0, seq=2)

        state, frac, box = a._changed(f1, None)
        self.assertEqual(frac, 1.0)
        self.assertEqual(box, (0, 0, 640, 360))
        # Cached thumbnail is tiny grayscale (160x90), not full-res RGB.
        self.assertEqual(state[1], (640, 360))
        self.assertEqual(state[2].mode, "L")
        self.assertEqual(state[2].size, (160, 90))

        with mock.patch.object(agent_mod.Image, "open", side_effect=AssertionError("should not decode")):
            state2, frac2, box2 = a._changed(f2, state)
        self.assertIs(state2, state)
        self.assertEqual(frac2, 0.0)
        self.assertIsNone(box2)

    def test_changed_region_detected_and_scaled_to_full_frame(self):
        a = LiveAgent(FakeSession(), FakeBackend(), SimpleNamespace(stats={}), None)
        base = Image.new("RGB", (1280, 720), (30, 30, 30))
        edited = base.copy()
        ImageDraw.Draw(edited).rectangle((900, 500, 1020, 620), fill=(240, 240, 240))

        state1, _, _ = a._changed(_frame(base, 1.0), None)
        state2, frac, box = a._changed(_frame(edited, 2.0), state1)
        self.assertIsNotNone(box)
        self.assertGreater(frac, 0.0)
        self.assertLess(frac, 0.15)
        x0, y0, x1, y1 = box
        self.assertLessEqual(x0, 908)
        self.assertLessEqual(y0, 508)
        self.assertGreaterEqual(x1, 1012)
        self.assertGreaterEqual(y1, 612)
        self.assertEqual(state2[1], (1280, 720))

    def test_diff_box_matches_image_changes(self):
        base = Image.new("RGB", (320, 180), (10, 10, 10))
        self.assertEqual(diff_box(base, base.copy()), (0.0, None))
        changed = base.copy()
        ImageDraw.Draw(changed).rectangle((100, 40, 160, 100), fill=(250, 250, 250))
        frac, box = diff_box(base, changed)
        self.assertGreater(frac, 0.0)
        self.assertIsNotNone(box)

    async def test_prefers_crops_decodes_full_frame_only_for_small_crop(self):
        s = FakeSession()
        b = FakeBackend(prefers_crops=True)
        a = LiveAgent(s, b, SimpleNamespace(stats={}), None, idle_gap_s=0.0)
        s.live = a
        await a.start()
        self.addAsyncCleanup(a.close)

        base = Image.new("RGB", (1280, 720), (20, 20, 20))
        small = base.copy()
        ImageDraw.Draw(small).rectangle((100, 100, 200, 200), fill=(255, 255, 255))

        s.ring.push(_frame(base, 1.0))
        async with asyncio.timeout(2.0):
            while len(b.frames) < 1:
                await asyncio.sleep(0.005)
        self.assertNotIn("crop", b.frames[0][0].meta)

        s.ring.push(_frame(small, 2.0))
        async with asyncio.timeout(2.0):
            while len(b.frames) < 2:
                await asyncio.sleep(0.005)
        self.assertIn("crop", b.frames[1][0].meta)
        self.assertEqual(a.metrics.crops_sent, 1)

    async def test_hold_starting_during_async_crop_skips_frame(self):
        s = FakeSession()
        b = FakeBackend(prefers_crops=True)
        a = LiveAgent(s, b, SimpleNamespace(stats={}), None, idle_gap_s=0.0)
        s.live = a
        held: list[str] = []
        s.frame_hold = lambda f: held[0] if held else None

        orig_crop = a._crop_frame

        def crop_then_hold(f, box):
            out = orig_crop(f, box)
            held.append("password_field")
            return out

        a._crop_frame = crop_then_hold
        await a.start()
        self.addAsyncCleanup(a.close)

        base = Image.new("RGB", (1280, 720), (20, 20, 20))
        small = base.copy()
        ImageDraw.Draw(small).rectangle((100, 100, 200, 200), fill=(255, 255, 255))

        s.ring.push(_frame(base, 1.0))
        async with asyncio.timeout(2.0):
            while len(b.frames) < 1:
                await asyncio.sleep(0.005)

        s.ring.push(_frame(small, 2.0))
        async with asyncio.timeout(2.0):
            while a.metrics.frames_skipped < 1:
                await asyncio.sleep(0.005)
        self.assertEqual(len(b.frames), 1)
        self.assertEqual(a.metrics.crops_sent, 0)

    def test_voiced_matches_fallback(self):
        silence = bytes(4800)
        loud = struct.pack("<2400h", *[int(12000 * math.sin(i * 0.1)) for i in range(2400)])
        quiet = struct.pack("<2400h", *[int(100 * math.sin(i * 0.1)) for i in range(2400)])
        for sample, expected in ((b"", False), (b"\x01", False), (silence, False), (quiet, False), (loud, True)):
            self.assertEqual(voiced(sample), expected)
            with mock.patch.object(agent_mod, "_audioop", None):
                self.assertEqual(voiced(sample), expected)

    async def test_long_session_diagnostics_stay_bounded(self):
        s = FakeSession()
        b = FakeBackend()
        a = LiveAgent(s, b, SimpleNamespace(stats={}), None)

        for i in range(TRACE_KEPT + 250):
            await a._on_event(LiveEvent("activity", active=bool(i % 2)))
        for i in range(METRICS_KEPT + 100):
            await a._on_event(LiveEvent("error", text=f"err-{i}"))

        self.assertLessEqual(len(a.trace), TRACE_KEPT)
        self.assertLessEqual(len(a.metrics.speech_events), METRICS_KEPT)
        self.assertLessEqual(len(a.metrics.errors), METRICS_KEPT)
        self.assertEqual(a.metrics.errors[-1], f"err-{METRICS_KEPT + 99}")


if __name__ == "__main__":
    unittest.main()
