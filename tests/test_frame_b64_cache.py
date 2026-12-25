"""Tests for lazy Frame.b64() memoization and openai_responses.image_part() reuse."""

from __future__ import annotations

import base64
import unittest
from unittest import mock

from freefall import types as types_mod
from freefall.providers import openai_responses
from freefall.types import Frame


class FrameB64CacheTests(unittest.TestCase):
    def test_b64_returns_expected_string_and_caches_across_calls(self):
        payload = b"\xff\xd8\xff\xe0fake-jpeg-bytes" * 16
        expected = base64.b64encode(payload).decode("ascii")
        frame = Frame(jpeg=payload, width=1280, height=720, t=1.25)

        with mock.patch.object(types_mod.base64, "b64encode", wraps=base64.b64encode) as spy:
            first = frame.b64()
            second = frame.b64()
            third = frame.data_url()

        self.assertEqual(first, expected)
        self.assertIs(second, first)
        self.assertEqual(third, f"data:image/jpeg;base64,{expected}")
        self.assertEqual(spy.call_count, 1)

    def test_equality_and_repr_unaffected_by_b64_cache(self):
        payload = b"\xff\xd8\xff\xe0same-bytes"
        cached = Frame(jpeg=payload, width=640, height=360, t=2.5, seq=3, label="screen 1")
        uncached = Frame(jpeg=payload, width=640, height=360, t=2.5, seq=3, label="screen 1")

        repr_before = repr(cached)
        _ = cached.b64()
        repr_after = repr(cached)

        self.assertEqual(cached, uncached)
        self.assertEqual(repr_before, repr_after)
        self.assertEqual(repr_after, repr(uncached))
        self.assertNotIn("_b64", repr_after)

    def test_openai_responses_image_part_populates_and_reuses_frame_cache(self):
        payload = b"\xff\xd8\xff\xe0openai-responses-frame" * 8
        expected = base64.b64encode(payload).decode("ascii")
        frame = Frame(jpeg=payload, width=1280, height=800, t=4.0)

        with mock.patch.object(types_mod.base64, "b64encode", wraps=base64.b64encode) as spy:
            part1 = openai_responses.image_part(frame)
            part2 = openai_responses.image_part(frame)
            b64_val = frame.b64()

        expected_part = {"type": "input_image", "image_url": f"data:image/jpeg;base64,{expected}"}
        self.assertEqual(part1, expected_part)
        self.assertEqual(part2, expected_part)
        self.assertEqual(b64_val, expected)
        self.assertEqual(spy.call_count, 1)


if __name__ == "__main__":
    unittest.main()
