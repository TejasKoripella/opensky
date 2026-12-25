"""Tests for fast-path PCM RMS, VAD pre-roll deque, and PCM16 resampling."""

from __future__ import annotations

import array
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from freefall.audio import sources, vad
from freefall.audio.sources import read_wav, resample
from freefall.audio.vad import EnergyVAD, rms_dbfs
from freefall.live import base as live_base
from freefall.live.base import resample_pcm16


def _sine(samples: int, amp: int = 10000, freq_step: float = 0.13) -> bytes:
    return struct.pack(f"<{samples}h", *[int(amp * math.sin(i * freq_step)) for i in range(samples)])


class AudioPCMFastPathTests(unittest.TestCase):
    def test_rms_dbfs_matches_fallback_across_levels(self):
        cases = [b"", b"\x01", bytes(960), _sine(480, 100), _sine(480, 5000), _sine(480, 20000), _sine(480, 12000) + b"\x7f"]
        for pcm in cases:
            fast = rms_dbfs(pcm)
            with mock.patch.object(vad, "_audioop", None):
                slow = rms_dbfs(pcm)
            self.assertAlmostEqual(fast, slow, delta=0.15)

    def test_vad_preroll_and_utterance_lifecycle(self):
        v = EnergyVAD(rate=16000)
        quiet = bytes(960)  # 30 ms
        loud = _sine(480, 14000)
        # Feed 15 quiet chunks to exercise bounded deque pre-roll (maxlen=10).
        for _ in range(15):
            self.assertEqual(v.feed(quiet), [])
        self.assertEqual(len(v._pre), 10)
        # 3 voiced chunks = 90 ms opens utterance with 10-chunk pre-roll.
        events = []
        for _ in range(3):
            events.extend(v.feed(loud))
        self.assertEqual([e.kind for e in events], ["start"])
        self.assertEqual(len(v.utterance()), 10 * 960)
        # 17 quiet chunks = 510 ms closes utterance via hangover.
        ended = []
        for _ in range(17):
            ended.extend(v.feed(quiet, emit_speech=False))
        self.assertEqual([e.kind for e in ended], ["end"])
        self.assertEqual(len(v._pre), 0)

    def test_resample_pcm16_matches_fallback(self):
        for src, dst in ((24000, 16000), (48000, 16000), (44100, 16000), (16000, 24000), (48000, 24000)):
            for n in (3, 10, 480, 720, 1440):
                pcm = _sine(n, 10000)
                fast = array.array("h")
                fast.frombytes(resample_pcm16(pcm, src, dst))
                with mock.patch.object(live_base, "_audioop", None):
                    slow = array.array("h")
                    slow.frombytes(resample_pcm16(pcm, src, dst))
                self.assertEqual(len(fast), len(slow), f"{src}->{dst} n={n}")
                max_diff = max((abs(a - b) for a, b in zip(fast, slow)), default=0)
                self.assertLessEqual(max_diff, 2, f"{src}->{dst} n={n} max_diff={max_diff}")

    def test_sources_resample_matches_fallback(self):
        for src, dst in ((24000, 16000), (48000, 16000), (44100, 16000), (16000, 24000)):
            for n in (0, 1, 3, 10, 720, 1440):
                pcm = _sine(n, 10000)
                fast = array.array("h")
                fast.frombytes(resample(pcm, src, dst))
                with mock.patch.object(sources, "_audioop", None):
                    slow = array.array("h")
                    slow.frombytes(resample(pcm, src, dst))
                self.assertEqual(len(fast), len(slow), f"{src}->{dst} n={n}")
                max_diff = max((abs(a - b) for a, b in zip(fast, slow)), default=0)
                self.assertLessEqual(max_diff, 2, f"{src}->{dst} n={n} max_diff={max_diff}")

    def test_read_wav_stereo_matches_fallback(self):
        stereo = struct.pack("<200h", *[i * 40 if i % 2 == 0 else -i * 20 for i in range(200)])
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "stereo.wav"
            with wave.open(str(p), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(stereo)
            fast_pcm, rate1 = read_wav(p)
            with mock.patch.object(sources, "_audioop", None):
                slow_pcm, rate2 = read_wav(p)
        self.assertEqual(rate1, rate2)
        fast = array.array("h")
        fast.frombytes(fast_pcm)
        slow = array.array("h")
        slow.frombytes(slow_pcm)
        self.assertEqual(len(fast), len(slow))
        self.assertLessEqual(max(abs(a - b) for a, b in zip(fast, slow)), 1)


if __name__ == "__main__":
    unittest.main()
