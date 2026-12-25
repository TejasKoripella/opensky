"""Tests for thinkingConfig defaults and HTTP 400 fallback in GeminiTranscription."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import httpx

from freefall.audio import stt as stt_mod
from freefall.audio.stt import GeminiTranscription
from freefall.providers.gemini import THINKING_HEADROOM, output_budget

_PCM = b"\x00\x00" * 160
_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


def _ok_reply(text: str = "hello world") -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


class GeminiSTTThinkingTests(unittest.IsolatedAsyncioTestCase):
    async def _run_transcribe(self, model: str, handler):
        pooled = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(pooled.aclose)
        stt = GeminiTranscription(model, "test-key", _BASE_URL)
        with mock.patch.object(stt_mod, "client", return_value=pooled):
            text = await stt.transcribe(_PCM, 16000)
        return stt, text

    async def test_gemini_3_5_flash_lite_uses_minimal_thinking(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return _ok_reply("open safari")

        _, text = await self._run_transcribe("gemini-3.5-flash-lite", handler)
        self.assertEqual(text, "open safari")
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            seen[0]["generationConfig"],
            {
                "temperature": 0.0,
                "maxOutputTokens": 256,
                "thinkingConfig": {"thinkingLevel": "minimal"},
            },
        )

    async def test_default_model_uses_minimal_thinking(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return _ok_reply("hello")

        stt, text = await self._run_transcribe("", handler)
        self.assertEqual(stt.model, "gemini-3.5-flash-lite")
        self.assertEqual(text, "hello")
        self.assertEqual(seen[0]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "minimal"})
        self.assertEqual(seen[0]["generationConfig"]["maxOutputTokens"], 256)

    async def test_gemini_2_5_flash_disables_thinking_budget(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return _ok_reply("click submit")

        _, text = await self._run_transcribe("gemini-2.5-flash", handler)
        self.assertEqual(text, "click submit")
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            seen[0]["generationConfig"],
            {
                "temperature": 0.0,
                "maxOutputTokens": 256,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        )

    async def test_gemini_4_flash_and_3_8_flash_get_thinking_headroom(self):
        for model in ("gemini-4-flash", "gemini-3.8-flash"):
            with self.subTest(model=model):
                seen: list[dict] = []

                def handler(request: httpx.Request, bucket=seen) -> httpx.Response:
                    bucket.append(json.loads(request.content))
                    return _ok_reply("scroll down")

                _, text = await self._run_transcribe(model, handler)
                self.assertEqual(text, "scroll down")
                self.assertEqual(len(seen), 1)
                gen = seen[0]["generationConfig"]
                self.assertEqual(gen["thinkingConfig"], {"thinkingLevel": "low"})
                self.assertEqual(gen["maxOutputTokens"], output_budget(256, {"thinkingLevel": "low"}))
                self.assertEqual(gen["maxOutputTokens"], 256 + THINKING_HEADROOM)
                self.assertGreater(gen["maxOutputTokens"], 256)

    async def test_http_400_rejecting_thinking_retries_and_remembers_fallback(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append(body)
            if "thinkingConfig" in body["generationConfig"]:
                return httpx.Response(400, json={"error": {"message": "Unknown field thinkingConfig"}})
            return _ok_reply("fallback transcript")

        pooled = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(pooled.aclose)

        stt = GeminiTranscription("gemini-4-flash-custom", "test-key", _BASE_URL)
        with mock.patch.object(stt_mod, "client", return_value=pooled):
            first = await stt.transcribe(_PCM, 16000)
            second = await stt.transcribe(_PCM, 16000)

        self.assertEqual(first, "fallback transcript")
        self.assertEqual(second, "fallback transcript")
        self.assertEqual(len(seen), 3)

        # Call 1, attempt 1: includes thinkingConfig and headroom.
        self.assertEqual(seen[0]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertEqual(seen[0]["generationConfig"]["maxOutputTokens"], 256 + THINKING_HEADROOM)

        # Call 1, retry: drops thinkingConfig and resets maxOutputTokens to 256.
        self.assertEqual(seen[1]["generationConfig"], {"temperature": 0.0, "maxOutputTokens": 256})

        # Call 2: remembers to skip thinkingConfig with no extra 400 round-trip.
        self.assertEqual(seen[2]["generationConfig"], {"temperature": 0.0, "maxOutputTokens": 256})
        self.assertIsNone(stt.thinking)

    async def test_http_400_unrelated_error_does_not_retry_or_disable_thinking(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(400, json={"error": {"message": "Invalid audio payload"}})

        pooled = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(pooled.aclose)

        stt = GeminiTranscription("gemini-3.5-flash-lite", "test-key", _BASE_URL)
        with mock.patch.object(stt_mod, "client", return_value=pooled):
            with self.assertRaises(RuntimeError) as ctx:
                await stt.transcribe(_PCM, 16000)

        self.assertIn("STT HTTP 400", str(ctx.exception))
        self.assertEqual(len(seen), 1)
        self.assertEqual(stt.thinking, {"thinkingLevel": "minimal"})

    async def test_malformed_200_after_thinking_400_does_not_commit_sticky_fallback(self):
        for name, bad_response, exc_type in (
            ("invalid_json", httpx.Response(200, content=b"not-valid-json"), RuntimeError),
            ("null_candidates", httpx.Response(200, json={"candidates": None}), TypeError),
        ):
            with self.subTest(case=name):
                seen: list[dict] = []

                def handler(request: httpx.Request, bucket=seen, resp=bad_response) -> httpx.Response:
                    body = json.loads(request.content)
                    bucket.append(body)
                    if "thinkingConfig" in body["generationConfig"]:
                        return httpx.Response(400, json={"error": {"message": "Unknown field thinkingConfig"}})
                    return resp

                pooled = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                self.addAsyncCleanup(pooled.aclose)

                stt = GeminiTranscription("gemini-4-flash-custom", "test-key", _BASE_URL)
                with mock.patch.object(stt_mod, "client", return_value=pooled):
                    with self.assertRaises(exc_type):
                        await stt.transcribe(_PCM, 16000)

                self.assertEqual(len(seen), 2)
                self.assertEqual(stt.thinking, {"thinkingLevel": "low"})
                self.assertFalse(stt._thinking_rejected)

    async def test_model_without_default_thinking_omits_thinking_config_with_headroom(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return _ok_reply("pro transcript")

        stt, text = await self._run_transcribe("gemini-2.5-pro", handler)
        self.assertEqual(text, "pro transcript")
        self.assertIsNone(stt.thinking)
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            seen[0]["generationConfig"],
            {"temperature": 0.0, "maxOutputTokens": 256 + THINKING_HEADROOM},
        )

    async def test_non_400_error_does_not_retry(self):
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(500, json={"error": {"message": "Internal error"}})

        pooled = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(pooled.aclose)

        stt = GeminiTranscription("gemini-2.5-flash", "test-key", _BASE_URL)
        with mock.patch.object(stt_mod, "client", return_value=pooled):
            with self.assertRaises(RuntimeError) as ctx:
                await stt.transcribe(_PCM, 16000)

        self.assertIn("STT HTTP 500", str(ctx.exception))
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
