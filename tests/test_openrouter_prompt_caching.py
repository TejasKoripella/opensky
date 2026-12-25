"""Focused unit tests for OpenRouter Anthropic prompt caching."""

from __future__ import annotations

import unittest

from freefall.brain.prompt import system_prompt
from freefall.providers.base import Message
from freefall.providers.openrouter import ANTHROPIC_CACHE_MIN_CHARS, OpenRouterProvider


def _provider(model: str) -> OpenRouterProvider:
    return OpenRouterProvider(model, "test-key", "https://openrouter.ai/api/v1")


class TestOpenRouterPromptCaching(unittest.TestCase):
    def test_anthropic_long_system_prompt_uses_ephemeral_cache_control(self) -> None:
        provider = _provider("anthropic/claude-sonnet-4-5")
        long_system = "x" * ANTHROPIC_CACHE_MIN_CHARS
        messages = [
            Message("system", long_system),
            Message("user", "click the blue button"),
        ]

        payload = provider.payload(messages, images=(), max_tokens=600)

        self.assertEqual(
            payload["messages"][0],
            {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": long_system,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
            },
        )
        # User message remains a plain string and original Message is untouched.
        self.assertEqual(payload["messages"][1], {"role": "user", "content": "click the blue button"})
        self.assertEqual(messages[0].content, long_system)
        self.assertEqual(payload["usage"], {"include": True})

    def test_anthropic_real_planner_system_prompt_is_cached(self) -> None:
        provider = _provider("anthropic/claude-sonnet-4-5")
        planner_prompt = system_prompt(platform="macos", app_client=True, elements=True)
        self.assertGreaterEqual(len(planner_prompt), ANTHROPIC_CACHE_MIN_CHARS)

        payload = provider.payload(
            [Message("system", planner_prompt), Message("user", "open Safari")],
            images=(),
            max_tokens=600,
        )

        self.assertEqual(
            payload["messages"][0]["content"],
            [
                {
                    "type": "text",
                    "text": planner_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
        )

    def test_anthropic_short_system_prompt_stays_plain_string(self) -> None:
        provider = _provider("anthropic/claude-sonnet-4-5")
        short_system = "x" * (ANTHROPIC_CACHE_MIN_CHARS - 1)
        messages = [
            Message("system", short_system),
            Message("user", "show me where Settings is"),
        ]

        payload = provider.payload(messages, images=(), max_tokens=600)

        self.assertEqual(payload["messages"][0], {"role": "system", "content": short_system})

    def test_anthropic_guide_system_prompt_stays_plain_string(self) -> None:
        provider = _provider("anthropic/claude-sonnet-4-5")
        guide_prompt = system_prompt(platform="macos", guide=True)
        self.assertLess(len(guide_prompt), ANTHROPIC_CACHE_MIN_CHARS)

        payload = provider.payload(
            [Message("system", guide_prompt), Message("user", "where is Wi-Fi?")],
            images=(),
            max_tokens=600,
        )

        self.assertEqual(payload["messages"][0], {"role": "system", "content": guide_prompt})

    def test_non_anthropic_models_stay_plain_string_for_long_system_prompt(self) -> None:
        long_system = "x" * (ANTHROPIC_CACHE_MIN_CHARS + 1500)
        messages = [
            Message("system", long_system),
            Message("user", "open Notes"),
        ]

        for model in ("openai/gpt-6-luna", "google/gemini-3.1-flash-lite"):
            with self.subTest(model=model):
                payload = _provider(model).payload(messages, images=(), max_tokens=600)
                self.assertEqual(payload["messages"][0], {"role": "system", "content": long_system})


if __name__ == "__main__":
    unittest.main()
