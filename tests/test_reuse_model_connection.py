"""One model call after another uses the same connection, and a connection that
died in between does not cost the user anything new."""

from __future__ import annotations

import asyncio
import gc
import json
import socket
import struct
import time
import unittest
from unittest import mock

import httpx

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.providers import _http
from freefall.providers import base as base_mod
from freefall.providers.anthropic import AnthropicProvider
from freefall.providers.base import ProviderError
from freefall.providers.gemini import GeminiProvider
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.providers.openai_responses import OpenAIResponses
from freefall.safety.gate import SafetyGate
from freefall.types import Frame, Message

ASK = [Message("user", "go")]
OK, HOLD, CUT, RESET, FIN, SILENT, ERROR, SLOW = "ok hold cut reset fin silent error slow".split()


def sse(obj) -> bytes:
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def events(path: str, text: str) -> tuple[bytes, bytes]:
    """(the reply's text events, its final event)"""
    if path.endswith("/messages"):
        delta = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}
        start = {"type": "message_start", "message": {"usage": {"input_tokens": 7}}}
        usage = {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 3}}
        return sse(start) + sse(delta) + sse(usage), sse({"type": "message_stop"})
    if path.endswith("/responses"):
        done = {"type": "response.completed", "response": {"usage": {"input_tokens": 7, "output_tokens": 3}}}
        return sse({"type": "response.output_text.delta", "delta": text}), sse(done)
    if "streamGenerateContent" in path:
        usage = {"promptTokenCount": 7, "candidatesTokenCount": 3}
        return sse({"candidates": [{"content": {"parts": [{"text": text}]}}], "usageMetadata": usage}), b""
    usage = {"prompt_tokens": 7, "completion_tokens": 3}
    return sse({"choices": [{"delta": {"content": text}}]}) + sse({"choices": [], "usage": usage}), b"data: [DONE]\n\n"


class Server:
    """Answers request number n the way `plan[n]` says; the last way repeats."""

    def __init__(self, *plan: str, texts: tuple[str, ...] = ("hi\n",), idle: str = ""):
        self.plan, self.texts, self.idle = plan, texts, idle
        self.conns = self.requests = 0
        self.open: set[asyncio.StreamWriter] = set()
        self.closed = asyncio.Event()  # a connection ended

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/v1"
        return self

    async def __aexit__(self, *_):
        await _http.aclose_all()
        self.server.close()
        for w in list(self.open):
            w.transport.abort()

    async def serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter):
        self.conns += 1
        self.open.add(w)
        try:
            while True:
                head = (await r.readuntil(b"\r\n\r\n")).decode("latin-1")
                n, self.requests = self.requests, self.requests + 1
                how = self.plan[min(n, len(self.plan) - 1)]
                if how == RESET:  # RST, with the request unread
                    w.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    w.transport.abort()
                    return
                if how == FIN:
                    return
                if how == SILENT:
                    await asyncio.sleep(3600)
                size = next(int(x.split(":")[1]) for x in head.split("\r\n") if x.lower().startswith("content-length"))
                await r.readexactly(size)
                if how == ERROR:
                    w.write(b"HTTP/1.1 503 Busy\r\ncontent-length: 4\r\n\r\nbu")
                    return
                text, final = events(head.split()[1], self.texts[min(n, len(self.texts) - 1)])
                w.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n")
                w.write(b"connection: close\r\n" if self.idle == "header" else b"")
                w.write(b"transfer-encoding: chunked\r\n\r\n")
                w.write(b"%x\r\n%s\r\n" % (len(text), text))
                if how == CUT:
                    await w.drain()
                    return
                if how == SLOW:
                    await asyncio.sleep(0.3)
                if final:
                    w.write(b"%x\r\n%s\r\n" % (len(final), final))
                if how == HOLD:
                    await r.read()  # until the client closes
                    return
                w.write(b"0\r\n\r\n")
                await w.drain()
                if self.idle == "408":  # some proxies say so before they close
                    await asyncio.sleep(0.03)
                    w.write(b"HTTP/1.1 408 Request Timeout\r\ncontent-length: 0\r\n\r\n")
                elif self.idle == "half":
                    w.write_eof()
                elif self.idle == "close":
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.open.discard(w)
            self.closed.set()
            w.close()


def providers(url: str) -> list:
    return [
        OpenAICompatibleProvider("m", "k", url),
        AnthropicProvider("m", "k", url),
        OpenAIResponses("m", api_key="k", base_url=url),
        GeminiProvider("m", "k", url),
    ]


async def ask(p) -> str:
    return "".join([str(x) async for x in p.stream(ASK)])


class ReuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_calls_share_one_connection_with_the_same_text_and_usage(self):
        for i in range(4):
            async with Server(OK) as s:
                p = providers(s.url)[i]
                with self.subTest(p.name):
                    for _ in range(3):
                        self.assertEqual(await ask(p), "hi\n")
                        self.assertEqual((p.timing.input_tokens, p.timing.output_tokens), (7, 3))
                        self.assertIsNotNone(p.timing.done_at)
                    self.assertEqual((s.conns, s.requests), (1, 3))

    async def test_idle_connections_are_kept_longer_than_httpx_does(self):
        async with Server(OK) as s:
            await ask(p := providers(s.url)[0])
            now = time.monotonic()
            with mock.patch("httpcore._async.http11.time", mock.Mock(monotonic=lambda: now + 15)):
                await ask(p)
            self.assertEqual(s.conns, 1)
            with mock.patch("httpcore._async.http11.time", mock.Mock(monotonic=lambda: now + 40)):
                await ask(p)
            self.assertEqual(s.conns, 2)

    async def test_calls_without_a_second_try_share_only_a_recent_connection(self):
        async with Server(OK) as s:
            now, p = time.monotonic(), providers(s.url)[0]
            post = lambda: _http.client(s.url).post(s.url + "/chat/completions", json={})  # noqa: E731
            steps = ((0, "post", 1), (4, "ask", 1), (8, "post", 1), (20, "ask", 1), (32, "post", 2), (33, "ask", 2))
            for later, kind, conns in steps:
                clock = mock.Mock(monotonic=lambda t=now + later: t, time=time.time)
                with (
                    mock.patch("httpcore._async.http11.time", clock),
                    mock.patch.object(_http, "time", clock),
                    mock.patch.object(_http, "_network", return_value=("10.0.0.1", 0.0)),
                ):
                    await (post() if kind == "post" else ask(p))
                self.assertEqual(s.conns, conns, (later, kind))

    async def test_a_replaced_client_lets_go_of_its_connection(self):
        async with Server(OK) as s:
            await _http.client(s.url).post(s.url + "/chat/completions", json={})
            await _http.client(s.url, -1).post(s.url + "/chat/completions", json={})
            gc.collect()
            await asyncio.wait_for(s.closed.wait(), 1)
            self.assertEqual(len(s.open), 1)

    async def test_two_calls_at_once_do_not_share_a_stream(self):
        async with Server(SLOW, texts=("one\n", "two\n")) as s:
            for i in range(4):
                s.requests, conns = 0, s.conns
                got = await asyncio.gather(ask(providers(s.url)[i]), ask(providers(s.url)[i]))
                self.assertEqual(sorted(got), ["one\n", "two\n"])
                self.assertEqual(s.conns, 2 if conns == 0 else conns)


class DrainTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_body_costs_a_quarter_second_after_the_last_text(self):
        for i in range(3):  # Gemini has no final event: it always read to the end
            async with Server(HOLD, OK) as s:
                p = providers(s.url)[i]
                with self.subTest(p.name):
                    t0 = time.monotonic()
                    stream = p.stream(ASK)
                    self.assertEqual(await anext(stream), "hi\n")
                    text_at = time.monotonic() - t0
                    self.assertEqual([x async for x in stream], [])
                    self.assertLess(text_at, 0.2)
                    self.assertGreater(time.monotonic() - t0 - text_at, 0.2)
                    self.assertLess(time.monotonic() - t0 - text_at, 1.0)
                    await asyncio.wait_for(s.closed.wait(), 1)
                    self.assertEqual(await ask(p), "hi\n")
                    self.assertEqual(s.conns, 2)

    async def test_event_without_a_blank_line_is_delivered_before_the_drain(self):
        body = b'data: {"choices": [{"delta":\ndata: {"content": "hi"}}]}\ndata: [DONE]\n'

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield body
                await asyncio.sleep(3600)

        reply = httpx.Response(200, stream=Body(), request=httpx.Request("POST", "http://x"))
        c = httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: reply))
        self.addAsyncCleanup(c.aclose)
        with mock.patch.object(_http, "client", return_value=c), mock.patch.object(_http, "DRAIN_S", 3600):
            stream = OpenAICompatibleProvider("m", "k", "http://x").stream(ASK)
            self.assertEqual(await asyncio.wait_for(anext(stream), 1), "hi")
            await stream.aclose()

    async def test_cancel_during_the_drain_ends_at_once(self):
        for i in range(3):
            async with Server(HOLD) as s:
                p = providers(s.url)[i]
                with self.subTest(p.name), mock.patch.object(_http, "DRAIN_S", 3600):
                    task = asyncio.create_task(ask(p))
                    while getattr(getattr(p, "timing", None), "first_token_at", None) is None:
                        await asyncio.sleep(0.01)
                    await asyncio.sleep(0.05)
                    t0 = time.monotonic()
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertLess(time.monotonic() - t0, 0.2)
                    await asyncio.wait_for(s.closed.wait(), 1)

    async def test_failed_or_abandoned_reply_closes_the_connection(self):
        for how in (CUT, ERROR, SLOW):
            for i in range(4):
                async with Server(how, OK) as s:
                    p = providers(s.url)[i]
                    with self.subTest(how=how, provider=p.name):
                        if how == SLOW:
                            stream = p.stream(ASK)
                            await anext(stream)
                            await stream.aclose()  # what the brain does on Esc
                        else:
                            with self.assertRaises((ProviderError, httpx.HTTPError)):
                                await ask(p)
                        self.assertEqual(await ask(p), "hi\n")
                        self.assertEqual(s.conns, 2)


class DeadConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_the_server_closed_while_idle_is_replaced(self):
        for idle in ("close", "half", "408", "header"):
            for i in range(4):
                async with Server(OK, idle=idle) as s:
                    p = providers(s.url)[i]
                    with self.subTest(idle=idle, provider=p.name):
                        await ask(p)
                        await asyncio.sleep(0.08)
                        self.assertEqual(await ask(p), "hi\n")
                        self.assertEqual((s.conns, s.requests), (2, 2))  # nothing was sent twice

    async def test_connection_that_dies_as_the_request_goes_out_does_not_fail_the_task(self):
        for how in (RESET, FIN):
            for i in range(4):
                async with Server(OK, how, OK, texts=("click 100 100\n", "", 'done "finished"\n')) as s:
                    p = providers(s.url)[i]
                    with self.subTest(how=how, provider=p.name), mock.patch.object(base_mod, "BLIP_WAIT_S", 0.01):
                        result, said = await run_task(p)
                        self.assertEqual(result.status, "done", said)
                        self.assertEqual(sum(x.startswith("cmd ") and " click " in x for x in said), 1, said)
                        self.assertEqual((s.conns, s.requests), (2, 3))

    async def test_after_sleep_or_a_network_change_a_new_connection_is_used(self):
        for after in (("10.0.0.2", 0.0), ("", 0.0), ("10.0.0.1", 600.0)):
            async with Server(OK, OK, SILENT) as s:
                p = providers(s.url)[0]
                with self.subTest(after), mock.patch.object(_http, "_network", return_value=("10.0.0.1", 0.0)) as net:
                    await ask(p)
                    net.return_value = ("10.0.0.1", 1.0)  # the clock was set by a second
                    await ask(p)
                    self.assertEqual(s.conns, 1)
                    net.return_value = after
                    s.plan = (OK,)
                    await asyncio.wait_for(ask(p), 5)
                    self.assertEqual(s.conns, 2)

    async def test_a_reply_still_streaming_survives_a_network_change(self):
        async with Server(SLOW) as s:
            p, q = providers(s.url)[:2]
            with mock.patch.object(_http, "_network", return_value=("10.0.0.1", 0.0)) as net:
                stream = p.stream(ASK)
                await anext(stream)
                net.return_value = ("10.0.0.2", 0.0)
                self.assertEqual(await ask(q), "hi\n")
                self.assertEqual([x async for x in stream], [])

    def test_the_network_mark_is_steady(self):
        self.assertFalse(_http._moved(_http._network(), _http._network()))
        with mock.patch.object(_http.socket.socket, "connect", side_effect=OSError):
            self.assertEqual(_http._network()[0], "")


async def run_task(provider):
    clock, ring, said = SessionClock(), FrameRing(size=4), []
    ring.push(Frame(jpeg=b"\xff\xd8\xff\xd9", width=1280, height=800, t=1.0, seq=1))
    brain = Brain(
        provider=provider,
        decider=None,
        ring=ring,
        executor=Executor(DryRunBackend(), clock=clock, live=False),
        gate=SafetyGate(),
        clock=clock,
        config=BrainConfig(dry_run=True, platform="macos", replan_check=False, frames_per_turn=1, max_turns=4),
        printer=said.append,
    )
    return await asyncio.wait_for(brain.run("click the button"), 20), said


if __name__ == "__main__":
    unittest.main()
