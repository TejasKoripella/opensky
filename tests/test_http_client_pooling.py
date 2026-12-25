"""Tests for HTTP client pooling in JevDecider and LocalWhisper."""

from __future__ import annotations

import unittest
from unittest import mock

import httpx

from freefall.audio import stt as stt_mod
from freefall.audio.stt import LocalSpeechError, LocalWhisper
from freefall.decide import base as dq
from freefall.decide import jev as jev_mod
from freefall.decide.jev import JevDecider
from freefall.providers import _http


class HTTPClientPoolingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await _http.aclose_all()

    async def test_jev_decider_reuses_pooled_http_client(self):
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                200,
                json={"answers": {"risk": {"type": "noul", "noul": 0.1, "confidence": 0.9}}},
            )

        pooled = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(pooled.aclose)

        decider = JevDecider(api_key="test-key", base_url="https://api.typesafe.ai/v1")
        q = [dq.Question(name="risk", kind="predicate", instructions="is it risky?")]
        with mock.patch.object(jev_mod, "client", return_value=pooled) as get_client:
            a1 = await decider.decide(q, text="click 1 2")
            a2 = await decider.decide(q, text="click 3 4")

        self.assertEqual(calls, 2)
        self.assertEqual(get_client.call_count, 2)
        self.assertAlmostEqual(a1[0].probability, 0.1)
        self.assertAlmostEqual(a2[0].probability, 0.1)

    async def test_local_whisper_reuses_pooled_loopback_client_without_env_or_redirects(self):
        seen_urls = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            return httpx.Response(200, json={"text": "hello world"})

        url = "http://127.0.0.1:8178/v1"
        # Verify the real pooled client enforces trust_env=False and follow_redirects=False.
        real_client = _http.client(url)
        self.assertFalse(real_client._trust_env)
        self.assertFalse(real_client.follow_redirects)
        self.assertIs(_http.client(url), real_client)

        pooled = httpx.AsyncClient(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        )
        self.addAsyncCleanup(pooled.aclose)

        w1 = LocalWhisper("whisper-1", url)
        w2 = LocalWhisper("whisper-1", url)
        with mock.patch.object(stt_mod, "client", return_value=pooled) as get_client:
            t1 = await w1.transcribe(b"\x00\x00" * 160, 16000)
            t2 = await w2.transcribe(b"\x00\x00" * 160, 16000)

        self.assertEqual((t1, t2), ("hello world", "hello world"))
        self.assertEqual(get_client.call_count, 2)
        self.assertEqual(len(seen_urls), 2)

    async def test_local_whisper_still_refuses_redirects(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "https://example.com/steal"})

        pooled = httpx.AsyncClient(
            transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False
        )
        self.addAsyncCleanup(pooled.aclose)

        w = LocalWhisper("whisper-1", "http://127.0.0.1:8178/v1")
        with mock.patch.object(stt_mod, "client", return_value=pooled):
            with self.assertRaises(LocalSpeechError) as ctx:
                await w.transcribe(b"\x00\x00" * 160, 16000)
        self.assertIn("redirected", str(ctx.exception))

    async def test_local_whisper_respects_client_override(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"text": "from override"})

        class CustomWhisper(LocalWhisper):
            def _client(self) -> httpx.AsyncClient:
                return httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)

        w = CustomWhisper("whisper-1", "http://127.0.0.1:8178/v1")
        self.assertEqual(await w.transcribe(b"\x00\x00" * 160, 16000), "from override")


if __name__ == "__main__":
    unittest.main()
