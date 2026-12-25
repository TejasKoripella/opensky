"""Live connecting must not keep the session from reading, and must not outlive it.

Offline: no microphone, network (only 127.0.0.1) or model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import unittest
from contextlib import suppress
from unittest import mock

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.utils import accept_key

from freefall.config import Config
from freefall.live import gemini, interactions, link, openai
from freefall.live.base import LiveEvent
from freefall.server import Hub
from freefall.server.session import HEADER, LiveStartError, Session

FIRST, SECOND = "gemini-live:gemini-live-1", "gemini-live:gemini-4-live"  # the second is the first's fallback
OTHER = "openai-realtime:test"
PCM = b"\x01\x00" * 480


async def until(check, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.002)


class Socket:
    def __init__(self):
        self.sent = []

    async def send(self, msg):
        self.sent.append(json.loads(msg))


class Backend:
    max_fps = 1.0
    prefers_crops = False

    def __init__(self, name, fail=None):
        self.name = self.model = name
        self.fail = fail
        self.connecting, self.go, self.let_close = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.let_close.set()
        self.swallow_cancel = False
        self.closed = 0
        self.audio, self.frames = [], []

    async def connect(self, system, tools):
        self.connecting.set()
        try:
            await self.go.wait()
        except asyncio.CancelledError:
            if not self.swallow_cancel:
                raise
        if self.fail:
            raise self.fail

    async def send_audio(self, pcm, rate):
        self.audio.append(pcm)

    async def send_frame(self, frame, note=""):
        self.frames.append(frame)
        return True

    async def send_text(self, text): ...

    async def send_tool_result(self, call_id, name, result): ...

    async def events(self):
        await asyncio.Event().wait()
        yield LiveEvent("closed")

    async def close(self):
        await self.let_close.wait()
        self.closed += 1


class LiveStart(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.made: list[Backend] = []
        self.plan: dict[str, Exception] = {}  # spec -> how its connect fails
        patch = mock.patch("freefall.live.make_backend", side_effect=self.make)
        patch.start()
        self.addCleanup(patch.stop)
        self.s = self.session()

    def make(self, spec, cfg, **kw):
        self.made.append(Backend(spec, self.plan.get(spec)))
        return self.made[-1]

    def session(self, **cfg):
        s = Session(Config(**{"stt": "fake:", "decider": "fake", "provider": "fake:scripted", **cfg}), Socket())
        s.owner = True
        self.addAsyncCleanup(s.close)
        return s

    async def send(self, kind, **data):
        # A receive that waits for Live to connect fails here.
        async with asyncio.timeout(1):
            await self.s.receive(json.dumps({"type": kind, "data": data}))

    async def talk(self, *chunks):
        for pcm in chunks:
            await self.s.receive(HEADER.pack(2, 1.0, 1) + pcm)

    async def connecting(self, spec=FIRST) -> Backend:
        """live.start sent, and its model still connecting."""
        n = len(self.made)
        await self.send("live.start", provider=spec)
        await until(lambda: len(self.made) > n and self.made[-1].connecting.is_set())
        return self.made[-1]

    def told(self, *kinds):
        """What the client was sent, in order: labels, live.state and errors."""
        out = []
        for m in self.s.ws.sent:
            d = m["data"]
            if m["type"] == "live.state":
                out.append(("live", d["on"], d["provider"], d.get("error")))
            elif m["type"] == "computer.label.updated":
                out.append(("label", d["label"]))
            elif m["type"] == "error":
                out.append(("error", d["code"]))
        return [o for o in out if not kinds or o[0] in kinds]

    async def test_a_start_that_connects(self):
        b = await self.connecting()
        self.assertEqual(self.told(), [])
        self.s.status = "Paused"
        b.go.set()
        await until(lambda: ("label", "Listening") in self.told())
        self.assertEqual(self.told(), [("live", True, FIRST, None), ("label", "Listening")])
        self.assertIs(self.s.live.backend, b)
        self.assertIsNone(self.s.live_starting)

    async def test_a_second_start_is_ignored_while_the_first_connects(self):
        b = await self.connecting()
        await self.send("live.start", provider=FIRST)
        await self.send("live.start", provider=OTHER)
        b.go.set()
        await until(lambda: self.s.live is not None)
        await asyncio.sleep(0.02)
        self.assertEqual(len(self.made), 1)
        self.assertEqual(self.told("live"), [("live", True, FIRST, None)])

    async def test_stop_while_connecting(self):
        b = await self.connecting()
        b.let_close.clear()  # a server that does not answer the close either
        await self.send("live.stop")
        self.assertEqual(self.told("live"), [("live", False, FIRST, None)])
        b.go.set()
        b.let_close.set()
        await until(lambda: b.closed)
        self.assertEqual(len(self.made), 1)  # no fallback model
        self.assertIsNone(self.s.live)
        self.assertEqual(self.told("live"), [("live", False, FIRST, None)])

    async def test_stop_before_the_start_took_its_first_step(self):
        await self.send("live.start", provider=FIRST)
        await self.send("live.stop")
        await asyncio.sleep(0.02)
        self.assertEqual((self.made, self.s.live, self.s.live_starting), ([], None, None))
        self.assertEqual(self.told("live"), [("live", False, FIRST, None)])

    async def test_a_backend_that_swallows_the_stop_never_comes_on(self):
        for fail in (None, RuntimeError("cancelled inside")):
            with self.subTest(fail=fail):
                self.plan[FIRST] = fail
                n = len(self.made)
                b = await self.connecting()
                b.swallow_cancel = True
                await self.send("live.stop")
                await until(lambda b=b: b.closed)
                await asyncio.sleep(0.02)
                self.assertIsNone(self.s.live)
                self.assertEqual(len(self.made), n + 1)
        self.assertEqual(self.told("live"), [("live", False, FIRST, None)] * 2)

    async def test_stop_as_a_failed_model_closes_still_closes_it_and_tries_no_other(self):
        self.plan[FIRST] = RuntimeError("no quota")
        b = await self.connecting()
        b.let_close.clear()
        b.go.set()
        await asyncio.sleep(0.02)
        await self.send("live.stop")
        await asyncio.sleep(0.02)
        b.let_close.set()
        await until(lambda: b.closed == 1)
        self.assertEqual(len(self.made), 1)
        self.assertEqual(self.told("live"), [("live", False, FIRST, None)])

    async def test_stop_then_start_again_on_another_provider(self):
        old = await self.connecting()
        old.let_close.clear()
        await self.send("live.stop")
        new = await self.connecting(OTHER)
        new.go.set()
        await until(lambda: self.s.live is not None)
        old.let_close.set()
        await until(lambda: old.closed)
        await asyncio.sleep(0.02)
        self.assertIs(self.s.live.backend, new)
        self.assertEqual(self.told("live"), [("live", False, FIRST, None), ("live", True, OTHER, None)])

    async def test_a_late_end_of_an_older_live_is_not_reported_over_a_stopped_start(self):
        old = await self.connecting()
        old.go.set()
        await until(lambda: self.s.live is not None)
        old.let_close.clear()
        end = asyncio.create_task(self.s.live_stop(disconnected=True))
        await asyncio.sleep(0.01)
        await self.connecting(OTHER)
        await self.send("live.stop")
        old.let_close.set()
        await end
        self.assertEqual(self.told("live"), [("live", True, FIRST, None), ("live", False, OTHER, None)])

    async def test_esc_twice_while_connecting(self):
        b = await self.connecting()
        # The model connects while stop() still waits for the running task.
        slow = asyncio.Event()

        async def job():
            try:
                await asyncio.Event().wait()
            finally:
                b.go.set()
                await asyncio.sleep(0.03)
                slow.set()

        self.s.job = asyncio.create_task(job())
        await asyncio.sleep(0)
        await self.send("computer.input.nack", scope="escape")
        await until(lambda: b.closed)
        self.assertTrue(slow.is_set())
        self.assertIsNone(self.s.live)
        self.assertEqual(self.told(), [("label", "Paused"), ("live", False, FIRST, None)])

    async def test_the_users_own_input_stops_the_task_but_not_the_start(self):
        b = await self.connecting()
        await self.send("computer.input.nack", scope="user-input")
        self.assertEqual(self.told(), [("label", "Paused")])
        b.go.set()
        await until(lambda: self.s.live is not None)

    async def test_a_tripped_frame_guard_stops_the_start(self):
        b = await self.connecting()
        self.s.frame_guard = mock.Mock(tripped="another app showed")
        await self.s.stop_for_guard()
        await until(lambda: b.closed)
        self.assertIsNone(self.s.live)

    async def test_close_ends_the_start_and_waits_for_its_socket(self):
        b = await self.connecting()
        b.let_close.clear()
        closing = asyncio.create_task(self.s.close())
        await asyncio.sleep(0.03)
        self.assertFalse(closing.done())
        b.let_close.set()
        await asyncio.wait_for(closing, 1)
        self.assertEqual((b.closed, len(self.made), self.s.live_tasks), (1, 1, set()))
        self.assertEqual(self.told("live"), [])

    async def test_live_does_not_come_on_while_the_session_closes(self):
        b = await self.connecting()
        await self.talk(PCM)

        async def job():
            try:
                await asyncio.Event().wait()
            finally:
                b.go.set()  # the model connects while close() still waits for the task
                await asyncio.sleep(0.03)

        self.s.job = asyncio.create_task(job())
        await asyncio.sleep(0)
        await self.s.close()
        self.assertEqual((self.told("live"), b.audio, b.closed), ([], [], 1))

    async def test_a_failed_start_says_why_once_and_can_be_retried(self):
        self.plan = {FIRST: RuntimeError("no quota"), SECOND: RuntimeError("not served")}
        await self.send("live.start", provider=FIRST)
        for n in (1, 2):
            await until(lambda n=n: len(self.made) == n)
            self.made[-1].go.set()
        await until(lambda: self.told("live"))
        self.assertEqual(self.told("live"), [("live", False, FIRST, "RuntimeError: no quota")])
        self.assertEqual([b.closed for b in self.made], [1, 1])
        self.plan = {}
        (await self.connecting()).go.set()
        await until(lambda: self.s.live is not None)

    async def test_the_fallback_model_is_used(self):
        self.plan = {FIRST: RuntimeError("no quota")}
        (await self.connecting()).go.set()
        await until(lambda: len(self.made) == 2)
        self.made[1].go.set()
        await until(lambda: self.s.live is not None)
        self.assertEqual(self.told("live"), [("live", True, SECOND, None)])

    async def test_refusals_come_before_connecting(self):
        self.s = self.session(stt="whisper-local")
        with self.assertRaisesRegex(ValueError, "voice stays on this Mac"):
            await self.send("live.start", provider=FIRST)
        self.assertIn("would stream your voice", self.told("live")[0][3])
        self.s.owner = False  # only the app can say the user agreed
        with self.assertRaisesRegex(ValueError, "voice stays on this Mac"):
            await self.send("live.start", voice_ok=True)
        await self.send("live.start", provider="openai-realtime:x")  # not in the brain's config
        self.assertEqual([t[1] for t in self.told("live")], [False] * 3)
        with self.assertRaisesRegex(ValueError, "invalid live provider"):
            await self.send("live.start", provider=7)
        self.assertEqual((self.made, self.s.live_starting), ([], None))
        # After a refusal the microphone is push to talk, as before.
        await self.talk(PCM)
        self.assertEqual(bytes(self.s.audio), PCM)

    async def test_speech_while_connecting_goes_to_live_only_and_once(self):
        with mock.patch.object(self.s, "listen") as listen, mock.patch.object(self.s, "feed_early") as early:
            await self.talk(b"\x09\x00")  # a recording that was still open
            early.reset_mock()
            b = await self.connecting()
            await self.talk(b"\x01\x00", b"\x02\x00")
            with self.assertRaises(ValueError):
                await self.talk(b"\x01")
            await self.send("input.audio.end")
            b.go.set()
            await until(lambda: self.s.live is not None)
            await self.talk(b"\x03\x00")
            await until(lambda: len(b.audio) == 3)
            self.assertEqual(b.audio, [b"\x01\x00", b"\x02\x00", b"\x03\x00"])
            self.assertEqual(self.told("error"), [("error", "audio_empty")])
            listen.assert_not_called()
            early.assert_not_called()

    async def test_speech_is_dropped_when_live_does_not_start(self):
        self.plan = {OTHER: RuntimeError("refused")}
        with mock.patch.object(self.s, "listen") as listen, mock.patch.object(self.s, "feed_early") as early:
            b = await self.connecting(OTHER)
            await self.talk(PCM)
            b.go.set()
            await until(lambda: self.told("live"))
            await self.talk(PCM)  # the rest of the same recording
            await self.send("input.audio.end")
            self.assertEqual(self.told("error"), [("error", "audio")])
            self.assertEqual((b.audio, bytes(self.s.audio)), ([], b""))
            listen.assert_not_called()
            early.assert_not_called()
            await self.talk(PCM)  # the next one is push to talk again
            self.assertEqual(bytes(self.s.audio), PCM)

    async def test_no_half_of_a_recording_runs_after_a_failed_start(self):
        """Whether it began before the start, or the user's own input came in between."""
        self.plan = {OTHER: RuntimeError("refused")}

        async def before():
            await self.talk(PCM)
            return await self.connecting(OTHER)

        async def between():
            b = await self.connecting(OTHER)
            await self.talk(PCM)
            await self.send("computer.input.nack", scope="user-input")
            return b

        with mock.patch.object(self.s, "listen") as listen, mock.patch.object(self.s, "feed_early"):
            for begin in (before, between):
                with self.subTest(begin.__name__):
                    self.s.ws.sent.clear()
                    (await begin()).go.set()
                    await until(lambda: self.told("live"))
                    await self.talk(PCM)
                    await self.send("input.audio.end")
                    self.assertEqual(self.told("error"), [("error", "audio")])
                    listen.assert_not_called()

    async def test_esc_twice_as_live_comes_on_ends_on_paused(self):
        b = await self.connecting()
        drained, send = asyncio.Event(), self.s.ws.send

        async def slow(msg):
            await send(msg)
            if '"on": true' in msg:
                await drained.wait()  # the client reads slowly

        self.s.ws.send = slow
        b.go.set()
        await until(lambda: self.s.live is not None and self.told("live"))
        await self.send("computer.input.nack", scope="escape")
        drained.set()
        await until(lambda: not self.s.live_tasks)
        self.assertEqual(
            self.told(), [("live", True, FIRST, None), ("label", "Paused"), ("live", False, FIRST, None)]
        )

    async def test_speech_after_a_stopped_start_is_push_to_talk(self):
        b = await self.connecting()
        await self.talk(b"\x01\x00")
        await self.send("live.stop")
        await self.talk(PCM)
        self.assertEqual((bytes(self.s.audio), b.audio), (PCM, []))
        self.s.drop_audio()

    async def test_a_typed_request_runs_while_connecting(self):
        b = await self.connecting()
        with mock.patch.object(self.s, "start") as start:
            await self.send("input.text.append", text="click the thing")
        start.assert_awaited_once_with("click the thing", user=True)
        self.s.job = asyncio.create_task(asyncio.sleep(60))
        self.s.status = "Thinking"
        b.go.set()
        await until(lambda: self.s.live is not None)
        await asyncio.sleep(0.02)
        self.assertEqual(self.told(), [("live", True, FIRST, None)])  # Thinking stays: the task runs on

    async def test_direct_callers_wait_until_live_is_on(self):
        start = asyncio.create_task(self.s.live_start(FIRST))
        await until(lambda: self.made)
        self.assertFalse(start.done())
        self.made[0].go.set()
        await start
        self.assertIsNotNone(self.s.live)
        await self.s.live_stop()

        self.plan = {OTHER: RuntimeError("refused")}
        start = asyncio.create_task(self.s.live_start(OTHER))
        await until(lambda: len(self.made) == 2)
        self.made[1].go.set()
        with self.assertRaisesRegex(LiveStartError, "refused"):
            await start

    async def test_a_direct_caller_that_is_stopped_or_cancelled(self):
        start = asyncio.create_task(self.s.live_start(FIRST))
        await until(lambda: self.made)
        await self.s.live_stop()
        await start  # returns: Live was stopped on purpose
        self.assertIsNone(self.s.live)

        start = asyncio.create_task(self.s.live_start(FIRST))
        await until(lambda: len(self.made) == 2 and self.made[1].connecting.is_set())
        start.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await start
        await until(lambda: self.made[1].closed)
        self.assertIsNone(self.s.live_starting)


class RealSockets(unittest.IsolatedAsyncioTestCase):
    async def test_an_app_that_drops_mid_start_leaves_nothing_behind(self):
        """A real brain and a stand-in Gemini that never finishes its setup."""
        opened, gone = asyncio.Event(), asyncio.Event()

        async def gemini(ws):
            opened.set()
            await ws.wait_closed()
            gone.set()

        async with serve(gemini, "127.0.0.1", 0) as g:
            env = {
                "GEMINI_API_KEY": "x",
                "FREEFALL_GEMINI_BASE_URL": f"http://127.0.0.1:{g.sockets[0].getsockname()[1]}",
            }
            with mock.patch.dict("os.environ", env):
                hub = Hub(Config(stt="fake:", decider="fake", provider="fake:scripted", live_provider=FIRST))
                async with serve(hub.websocket, "127.0.0.1", 0) as brain:
                    ws = await connect(f"ws://127.0.0.1:{brain.sockets[0].getsockname()[1]}/v1/session")
                    await ws.send(json.dumps({"type": "session.create", "data": {}}))
                    await ws.send(json.dumps({"type": "live.start", "data": {}}))
                    async with asyncio.timeout(5):
                        await opened.wait()
                        ws.transport.abort()
                        await gone.wait()
                        await until(lambda: not hub.sessions)


    async def test_a_stop_at_any_moment_of_a_real_handshake_leaves_no_socket(self):
        """All three protocols, against a server slow to upgrade and to finish setup."""
        logging.disable(logging.ERROR)  # the server logs each handshake cut short
        self.addCleanup(logging.disable, logging.NOTSET)
        sockets = set()  # the server's ends

        async def upgrade(ws, request):
            sockets.add(ws)
            await asyncio.sleep(0.02)

        async def model(ws):
            with suppress(Exception):
                first = json.loads(await ws.recv())
                await asyncio.sleep(0.02)
                duplex = {"event_type": "interaction.created", "interaction_id": "i"}
                await ws.send(json.dumps({"setupComplete": {}} if "setup" in first else duplex))
                await ws.wait_closed()

        self.enterContext(mock.patch("ssl.create_default_context"))  # slow, and unused on ws://

        def plain(url, ssl=None, **kw):
            return connect(url, **kw)

        async with serve(model, "127.0.0.1", 0, process_request=upgrade) as server:
            at = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
            backends = {
                "gemini": lambda: gemini.GeminiLiveBackend(api_key="x", base_url=f"http://{at}"),
                "duplex": lambda: interactions.GeminiInteractionsBackend(api_key="x", base_url=f"ws://{at}"),
                "openai": lambda: openai.OpenAIRealtimeBackend(api_key="x", base_url=f"ws://{at}"),
            }

            async def stop_after(delay):
                s = Session(Config(stt="fake:", decider="fake", provider="fake:scripted"), Socket())
                s.owner = True
                await s.receive(json.dumps({"type": "live.start", "data": {"provider": OTHER}}))
                await asyncio.sleep(delay)
                async with asyncio.timeout(5):
                    await s.receive(json.dumps({"type": "live.stop", "data": {}}))
                self.assertEqual((s.live, s.live_starting), (None, None))
                await s.close()
                self.assertEqual(s.live_tasks, set())

            for name, make in backends.items():
                patched = mock.patch("freefall.live.make_backend", side_effect=lambda *a, make=make, **k: make())
                with self.subTest(name), patched, mock.patch.object(openai, "connect", plain):
                    async with asyncio.timeout(20):
                        await asyncio.gather(*(stop_after(ms / 1000) for ms in range(0, 70, 2)))
                        await until(lambda: all(ws.state.name == "CLOSED" for ws in sockets), 15)
            self.assertGreater(len(sockets), 5)  # fewer on a busy computer: the stop comes first

    async def test_a_link_that_dies_during_setup_holds_up_neither_stop_nor_close_for_good(self):
        """The model's side takes bytes no more and says nothing: only the
        watchdog in live/link.py can end the closing of that socket."""

        class Fast(link.LiveConnection):
            quiet_limit_s, check_s = 3.0, 0.05  # longer than Esc may take below

        upgraded, peers = asyncio.Event(), []

        async def deaf(reader, writer):
            peers.append(writer)
            head = await reader.readuntil(b"\r\n\r\n")
            key = next(v for k, _, v in (h.partition(b": ") for h in head.split(b"\r\n")) if k == b"Sec-WebSocket-Key")
            writer.transport.pause_reading()
            writer.write(
                b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: " + accept_key(key.decode()).encode() + b"\r\n\r\n"
            )
            upgraded.set()

        async with await asyncio.start_server(deaf, "127.0.0.1", 0) as server:
            b = gemini.GeminiLiveBackend(api_key="x", base_url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            s = Session(Config(stt="fake:", decider="fake", provider="fake:scripted"), Socket())
            s.owner = True
            with (
                mock.patch("freefall.live.make_backend", return_value=b),
                mock.patch.object(gemini.ResumingSession, "connection_class", Fast),
                mock.patch("freefall.live.agent.live_prompt", return_value="x" * 8_000_000),  # fills the buffers
            ):
                await s.receive(json.dumps({"type": "live.start", "data": {"provider": OTHER}}))
                async with asyncio.timeout(3):
                    await upgraded.wait()
                    await until(lambda: b.session._ws is not None)
                    await asyncio.sleep(0.05)
                async with asyncio.timeout(2):
                    await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape"}}))
                self.assertTrue(s.live_tasks)  # still closing, and nobody waits for it
                async with asyncio.timeout(8):  # under the 10 s websockets itself gives a close
                    await s.close()
                self.assertEqual(s.live_tasks, set())
            for w in peers:
                w.transport.abort()


class Chaos(unittest.IsolatedAsyncioTestCase):
    """Random orders of start, stop, Esc twice, speech, a dying Live, a tripped
    frame guard and a client that goes away, over models that connect, fail,
    ignore being cancelled and close late. Everything waits in loop turns, not
    in time, so a seed always plays the same way."""

    async def play(self, seed):
        r = random.Random(seed)
        made, heard, accepted, spoken = [], [], [], {}
        sent_at_stop = None

        async def turns(most):
            for _ in range(r.randint(0, most)):
                await asyncio.sleep(0)

        class Slow(Backend):
            def __init__(self, spec):
                super().__init__(spec)
                self.end = asyncio.Event()

            async def connect(self, system, tools):
                fail, stubborn = r.random() < 0.3, r.random() < 0.3
                try:
                    await turns(12)
                except asyncio.CancelledError:
                    if not stubborn:
                        raise
                if fail:
                    raise RuntimeError("refused")

            async def send_audio(self, pcm, rate):
                await turns(1)
                self.audio.append(pcm)

            async def events(self):
                await self.end.wait()
                yield LiveEvent("closed")

            async def close(self):
                await turns(12)
                self.closed += 1

        class Client(Socket):
            async def send(self, msg):
                await super().send(msg)  # websockets writes first, then waits for the buffer
                await turns(2)

        def make(spec, cfg, **kw):
            self.assertIsNotNone(s.live_starting, "a model is tried after the stop")
            self.assertIsNone(s.live)
            made.append(Slow(spec))
            return made[-1]

        async def listen(pcm, *a, **k):
            heard.append(pcm)

        async def event(kind, **data):
            await s.receive(json.dumps({"type": kind, "data": data}))

        def states(since=0):
            return [m["data"] for m in s.ws.sent[since:] if m["type"] == "live.state"]

        s = Session(Config(stt="fake:", decider="fake", provider="fake:scripted"), Client())
        s.owner = True
        s.listen = listen
        s.feed_early = lambda payload: heard.append(bytes(payload))
        guard = None
        with (
            mock.patch("freefall.live.make_backend", side_effect=make),
            mock.patch("freefall.live.fallbacks", side_effect=lambda spec: (spec + "+",)),
            mock.patch("builtins.print"),
        ):
            for n in range(40):
                op = r.choice(["start"] * 5 + ["stop", "esc", "nack", "job", "die"] + ["talk"] * 6 + ["end", "end"])
                if op == "start":
                    before = s.live_starts
                    await event("live.start", provider=f"openai-realtime:{n}")
                    if s.live_starts != before:
                        accepted.append(f"openai-realtime:{n}")
                    sent_at_stop = None
                elif op in ("stop", "esc"):
                    await (event("live.stop") if op == "stop" else event("computer.input.nack", scope="escape"))
                    self.assertEqual((s.live, s.live_starting), (None, None))
                    sent_at_stop = len(s.ws.sent)
                elif op == "nack":
                    await event("computer.input.nack", scope="user-input")
                elif op == "job" and not s.turn_busy():

                    async def job():
                        try:
                            await asyncio.Event().wait()
                        finally:
                            await turns(8)

                    s.job = asyncio.create_task(job())
                elif op == "die" and s.live is not None:
                    s.live.backend.end.set()
                elif op == "talk":
                    pcm = (n + 1).to_bytes(2, "little")
                    if s.live is not None or s.live_starting is not None:
                        spoken[pcm] = accepted[-1]
                    await s.receive(HEADER.pack(2, 1.0, 1) + pcm)
                elif op == "end":
                    await event("input.audio.end")
                if guard is None and r.random() < 0.01:
                    s.frame_guard = mock.Mock(tripped="another app showed")
                    guard = asyncio.create_task(s.stop_for_guard())
                await turns(6)
                self.assertFalse(s.live is not None and s.live_starting is not None)
                if sent_at_stop is not None:
                    self.assertEqual([d for d in states(sent_at_stop) if d["on"]], [], "Live came on after a stop")
            if guard is not None:
                await guard
                self.assertEqual((s.live, s.live_starting), (None, None))
            s.job = None if s.job is None or s.job.done() else s.job
            before_close = len(s.ws.sent)
            await s.close()
            for _ in range(60):  # one that ended by itself just now may still be closing
                await asyncio.sleep(0)
            self.assertEqual([d for d in states(before_close) if d["on"]], [], "Live came on for a client that left")
            self.assertEqual(s.live_tasks, set())
            self.assertTrue(all(b.closed for b in made), "a model's connection was left open")

        told = {spec: [d["on"] for d in states() if d["provider"].rstrip("+") == spec] for spec in accepted}
        self.assertEqual(sum(map(len, told.values())), len(states()))
        for spec, ons in told.items():
            # Its one outcome, then its end unless a newer start or the close came first.
            self.assertIn(ons, ([True], [False], [True, False]) + (([],) if spec == accepted[-1] else ()))
        got = [(pcm, b.name.rstrip("+")) for b in made for pcm in b.audio]
        self.assertEqual(len({pcm for pcm, _ in got}), len(got), "speech was sent twice")
        for pcm, spec in got:
            self.assertEqual(spoken[pcm], spec, "speech went to another Live")
        for b in made:
            self.assertEqual(b.audio, sorted(b.audio), "speech out of order")
        for pcm in heard:
            words = {pcm[i : i + 2] for i in range(0, len(pcm), 2)}
            self.assertFalse(words & spoken.keys(), "speech for Live reached speech-to-text")
        return told

    async def test_random_orders(self):
        loose = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: loose.append(context))
        outcomes = []
        for seed in range(120):
            with self.subTest(seed=seed):
                async with asyncio.timeout(5):
                    outcomes += map(tuple, (await self.play(seed)).values())
        self.assertEqual(loose, [])
        for outcome in ((True,), (False,), (True, False)):
            self.assertGreater(outcomes.count(outcome), 30)  # the orders are worth playing


if __name__ == "__main__":
    unittest.main()
