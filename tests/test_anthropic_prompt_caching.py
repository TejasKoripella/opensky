"""Tests for Anthropic prompt caching and cached token accounting."""

from __future__ import annotations

import unittest
from unittest import mock

from freefall.providers import anthropic as anthropic_mod
from freefall.providers.anthropic import CACHE_MIN_CHARS, AnthropicProvider, build_payload
from freefall.providers.base import Message


class AnthropicBuildPayloadCachingTests(unittest.TestCase):
    def test_long_system_prompt_emits_ephemeral_cache_control(self):
        long_system = "x" * CACHE_MIN_CHARS
        payload = build_payload(
            "claude-sonnet-4-5",
            [Message(role="system", content=long_system), Message(role="user", content="hi")],
            images=(),
            max_tokens=256,
        )
        self.assertEqual(
            payload["system"],
            [{"type": "text", "text": long_system, "cache_control": {"type": "ephemeral"}}],
        )

    def test_short_system_prompt_stays_plain_string(self):
        short_system = "x" * (CACHE_MIN_CHARS - 1)
        payload = build_payload(
            "claude-sonnet-4-5",
            [Message(role="system", content=short_system), Message(role="user", content="hi")],
            images=(),
            max_tokens=256,
        )
        self.assertEqual(payload["system"], short_system)
        self.assertIsInstance(payload["system"], str)

    def test_empty_system_prompt_omits_system_key(self):
        payload = build_payload(
            "claude-sonnet-4-5",
            [Message(role="user", content="hi")],
            images=(),
            max_tokens=256,
        )
        self.assertNotIn("system", payload)

    def test_multiple_system_messages_joined_before_threshold_check(self):
        part = "a" * (CACHE_MIN_CHARS // 2)
        payload = build_payload(
            "claude-sonnet-4-5",
            [
                Message(role="system", content=part),
                Message(role="system", content=part),
                Message(role="user", content="hi"),
            ],
            images=(),
            max_tokens=256,
        )
        expected = f"{part}\n\n{part}"
        self.assertEqual(
            payload["system"],
            [{"type": "text", "text": expected, "cache_control": {"type": "ephemeral"}}],
        )


class AnthropicCachedTokenAccountingTests(unittest.IsolatedAsyncioTestCase):
    async def _run_stream(self, events: list[dict]) -> AnthropicProvider:
        async def fake_sse_json(*args, **kwargs):
            for ev in events:
                yield ev

        provider = AnthropicProvider("claude-sonnet-4-5", api_key="sk-test", base_url="https://api.anthropic.com/v1")
        with mock.patch.object(anthropic_mod, "sse_json", side_effect=fake_sse_json):
            chunks = [c async for c in provider.stream([Message(role="user", content="hello")])]
        self.assertEqual("".join(chunks), "ok")
        return provider

    async def test_message_start_sums_input_and_cache_tokens(self):
        provider = await self._run_stream(
            [
                {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 120,
                            "cache_creation_input_tokens": 1400,
                            "cache_read_input_tokens": 300,
                        }
                    },
                },
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
                {"type": "message_delta", "usage": {"output_tokens": 5}},
                {"type": "message_stop"},
            ]
        )
        self.assertEqual(provider.timing.input_tokens, 1820)
        self.assertEqual(provider.timing.output_tokens, 5)

    async def test_message_start_handles_missing_and_none_cache_fields(self):
        provider = await self._run_stream(
            [
                {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 250,
                            "cache_creation_input_tokens": None,
                        }
                    },
                },
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
                {"type": "message_stop"},
            ]
        )
        self.assertEqual(provider.timing.input_tokens, 250)

    async def test_message_start_empty_usage_leaves_input_tokens_none(self):
        provider = await self._run_stream(
            [
                {"type": "message_start", "message": {"usage": {}}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
                {"type": "message_stop"},
            ]
        )
        self.assertIsNone(provider.timing.input_tokens)


if __name__ == "__main__":
    unittest.main()
