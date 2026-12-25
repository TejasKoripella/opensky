"""Live over a link that dies silently, offline: a local server behind a proxy
that stops passing bytes. No microphone, model or outside network.

.venv/bin/python -m unittest tests.test_live_link
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
import unittest
from contextlib import contextmanager, suppress
from unittest import mock

from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.frames import Opcode

from freefall.config import Config
from freefall.live import gemini, interactions, link, openai, qwen
from freefall.live.agent import LiveAgent
from freefall.providers.gemini_live import GeminiLiveSession
from freefall.server.session import Session

PCM = b"\x01\x02" * 16_000


class Fast(link.LiveConnection):
    quiet_limit_s = 0.4
    check_s = 0.05


class NoPongs(ServerConnection):
    """A server, or one behind a proxy, that never answers a ping."""

    def __init__(self, protocol, *args, **kwargs):
        send = protocol.send_frame
        protocol.send_frame = lambda frame: None if frame.opcode is Opcode.PONG else send(frame)
        super().__init__(protocol, *args, **kwargs)


GEMINI_SETUP = [{"setupComplete": {}}, {"sessionResumptionUpdate": {"newHandle": "h", "resumable": True}}]
DUPLEX_SETUP = [{"event_type": "interaction.created", "interaction_id": "i1"}]
OPENAI_SETUP = [{"type": "session.updated"}]
BACKENDS = {
    "gemini": (GEMINI_SETUP, lambda url: gemini.GeminiLiveBackend(api_key="x", base_url=url)),
    "duplex": (
        DUPLEX_SETUP,
        lambda url: interactions.GeminiInteractionsBackend(api_key="x", base_url=url + "/interactions/live"),
    ),
    "openai": (OPENAI_SETUP, lambda url: openai.OpenAIRealtimeBackend(api_key="x", base_url=url)),
    "qwen": (OPENAI_SETUP, lambda url: qwen.QwenOmniBackend(api_key="x", base_url=url)),
}


@contextmanager
def fast_links():
    """Every Live backend with the short limits, and no TLS to the local server."""
    with (
        mock.patch.object(gemini.ResumingSession, "connection_class", Fast),
        mock.patch.object(interactions, "LiveConnection", Fast),
        mock.patch.object(openai, "LiveConnection", Fast),
        mock.patch.object(openai, "connect", lambda url, ssl=None, **kw: connect(url, **kw)),
    ):
        yield


class Link:
    """A server that answers setup, behind a proxy with small buffers.
    `silent`: connections through it stop passing bytes, without a reset."""

    def __init__(self, server=None):
        self.server_class = server
        self.got: list[list[dict]] = []  # messages per connection
        self.first: list[dict] = []
        self.silent: asyncio.Event = asyncio.Event()
        self.die_on_connect = False  # only the handshake gets through
        self.refuse = False  # new connections fail at once
        self.accepted = 0
        self.rate = 1 << 30  # bytes per second towards the server
        self.tasks: list[asyncio.Task] = []
        self.socks: list[socket.socket] = []

    async def __aenter__(self):
        async def handler(ws):
            seen: list[dict] = []
            self.got.append(seen)
            with suppress(ConnectionClosed):
                async for raw in ws:
                    seen.append(json.loads(raw))
                    if len(seen) == 1:
                        for reply in self.first:
                            await ws.send(json.dumps(reply))

        self.server = await serve(
            handler,
            "127.0.0.1",
            0,
            compression=None,
            max_size=None,
            close_timeout=0.1,
            create_connection=self.server_class,
        )
        self.listener = self.sock()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.tasks.append(asyncio.create_task(self.accept()))
        return self

    async def __aexit__(self, *exc):
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for s in self.socks:
            s.close()
        self.server.close()
        await self.server.wait_closed()

    def sock(self) -> socket.socket:
        s = socket.socket()
        s.setblocking(False)
        self.socks.append(s)
        return s

    async def accept(self):
        loop = asyncio.get_running_loop()
        while True:
            a, _ = await loop.sock_accept(self.listener)
            a.setblocking(False)
            self.socks.append(a)
            self.accepted += 1
            if self.refuse:
                a.close()
                continue
            b = self.sock()
            await loop.sock_connect(b, self.server.sockets[0].getsockname())
            dead = self.silent  # a connection made after the drop has its own
            self.tasks += [asyncio.create_task(self.pump(*p, dead)) for p in ((a, b), (b, a))]

    async def pump(self, a, b, dead):
        loop = asyncio.get_running_loop()
        try:
            while data := await loop.sock_recv(a, 4096):
                if dead.is_set() or (self.die_on_connect and not data.startswith((b"GET ", b"HTTP/"))):
                    return
                await loop.sock_sendall(b, data)
                await asyncio.sleep(len(data) / self.rate)
            b.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def die(self):
        self.silent.set()
        self.silent = asyncio.Event()

    async def connection(self, cls):
        cm = connect(f"ws://127.0.0.1:{self.port}", create_connection=cls, compression=None, proxy=None)
        return await cm.__aenter__()


async def until(check, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


class DeadLink(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)

    async def back(self, b, net):
        """Kill the link while audio flows; what reaches the new socket."""
        await b.connect("", [])
        self.addAsyncCleanup(b.close)
        events: list = []

        async def listen():
            async for ev in b.events():
                events.append(ev.kind)

        async def talk():
            while True:
                try:
                    await b.send_audio(PCM, 16_000)
                except Exception:
                    pass
                await asyncio.sleep(0.01)

        tasks = [asyncio.create_task(listen()), asyncio.create_task(talk())]
        try:
            await until(lambda: len(net.got[0]) > 3)
            net.die()
            await until(lambda: "closed" in events or (len(net.got) > 1 and len(net.got[1]) > 1), 8)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return events

    async def test_gemini_resumes_with_full_send_buffers(self):
        async with Link() as net:
            net.first = [{"setupComplete": {}}, {"sessionResumptionUpdate": {"newHandle": "h", "resumable": True}}]
            b = gemini.GeminiLiveBackend(api_key="x", base_url=f"http://127.0.0.1:{net.port}")
            with mock.patch.object(gemini.ResumingSession, "connection_class", Fast):
                self.assertEqual(await self.back(b, net), [])
            self.assertEqual(net.got[1][0]["setup"]["sessionResumption"], {"handle": "h"})
            self.assertIn("audio", net.got[1][1]["realtimeInput"])

    async def test_duplex_resumes_with_full_send_buffers(self):
        async with Link() as net:
            net.first = [{"event_type": "interaction.created", "interaction_id": "i1"}]
            url = f"ws://127.0.0.1:{net.port}/interactions/live"
            b = interactions.GeminiInteractionsBackend(api_key="x", base_url=url)
            with mock.patch.object(interactions, "LiveConnection", Fast):
                self.assertEqual(await self.back(b, net), [])
            self.assertEqual(net.got[1][0], {"event_type": "interaction.connect", "id": "i1"})

    async def test_openai_says_that_live_ended(self):
        async with Link() as net:
            b = BACKENDS["openai"][1](f"ws://127.0.0.1:{net.port}")
            with fast_links():
                self.assertEqual(await self.back(b, net), ["error", "closed"])

    async def test_qwen_says_that_live_ended(self):
        async with Link() as net:
            b = BACKENDS["qwen"][1](f"ws://127.0.0.1:{net.port}")
            with fast_links():
                self.assertEqual(await self.back(b, net), ["error", "closed"])

    async def test_only_live_connections_are_watched(self):
        self.assertIsNone(GeminiLiveSession.connection_class)  # the planner's socket
        self.assertIs(gemini.ResumingSession.connection_class, link.LiveConnection)
        self.assertGreaterEqual(link.LiveConnection.quiet_limit_s, 30)  # see its docstring before lowering it


class LivingLink(unittest.IsolatedAsyncioTestCase):
    async def test_a_silent_server_and_a_slow_uplink_are_not_dead(self):
        async with Link() as net:
            ws = await net.connection(Fast)
            await asyncio.sleep(1.2)  # three limits without a message
            ws.quiet_limit_s = 1.0
            # Loopback buffers can grow to seconds of data at this rate.
            ws.transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65_536)
            net.rate = 1_000_000
            t = time.monotonic()
            for _ in range(250):  # far more than the buffers hold: pongs wait behind it
                await ws.send(json.dumps("x" * 10_000))
            await until(lambda: len(net.got[0]) == 250)
            self.assertGreater(time.monotonic() - t, 2 * ws.quiet_limit_s)
            self.assertFalse(ws.went_quiet)
            await ws.close()

    async def test_a_reader_that_does_not_read_is_not_a_dead_link(self):
        async with Link() as net:
            net.first = [{"n": n} for n in range(60)]
            ws = await net.connection(Fast)
            await until(lambda: ws._answers_pings)
            await ws.send("{}")
            await until(lambda: ws.recv_messages.paused)
            await asyncio.sleep(1.0)
            self.assertFalse(ws.went_quiet)
            self.assertEqual([json.loads(await ws.recv())["n"] for _ in range(60)], list(range(60)))
            await ws.close()

    async def test_closing_a_dead_link_ends(self):
        async with Link() as net:
            ws = await net.connection(Fast)
            await until(lambda: ws._answers_pings)
            net.die()
            blocked = asyncio.create_task(ws.send("x" * 4_000_000))
            await asyncio.sleep(0.05)
            async with asyncio.timeout(3):
                await ws.close()
            await asyncio.gather(blocked, return_exceptions=True)


class HealthySessions(unittest.IsolatedAsyncioTestCase):
    """Each backend's own socket, with a server that has nothing to say."""

    async def open(self, name, server=None, act=lambda: asyncio.sleep(1.2)):
        """Connect, do `act` (three limits of silence); (events, connections)."""
        setup, make = BACKENDS[name]
        async with Link(server) as net:
            net.first = setup
            b = make(f"ws://127.0.0.1:{net.port}")
            await b.connect("", [])
            events: list = []

            async def listen():
                async for ev in b.events():
                    events.append(ev.kind)

            task = asyncio.create_task(listen())
            try:
                await until(lambda: net.got and net.got[0])
                await act()
                return events, len(net.got)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await b.close()

    async def all_stay_open(self, **kw):
        with fast_links():
            results = await asyncio.gather(*(self.open(name, **kw) for name in BACKENDS))
        self.assertEqual(dict(zip(BACKENDS, results)), {name: ([], 1) for name in BACKENDS})

    async def test_a_quiet_session_stays_open(self):
        # Nobody speaks, the model thinks, or a tool runs: only pongs arrive.
        await self.all_stay_open()

    async def test_a_server_that_never_answers_pings_is_not_cut_off(self):
        await self.all_stay_open(server=NoPongs)

    async def test_a_hung_process_or_a_sleeping_computer_is_not_a_dead_link(self):
        async def hang():
            await asyncio.sleep(0.2)
            time.sleep(1.5 * Fast.quiet_limit_s)  # the clock moves on, nothing is read
            await asyncio.sleep(0.2)

        await self.all_stay_open(act=hang)


class DiesBeforeTheFirstPong(unittest.IsolatedAsyncioTestCase):
    async def test_during_setup(self):
        # Nobody closes it: the setup is still being sent, which has no time limit.
        for name, (_, make) in BACKENDS.items():
            with self.subTest(name), fast_links():
                async with Link(NoPongs) as net:
                    net.die_on_connect = True
                    b = make(f"ws://127.0.0.1:{net.port}")
                    start = asyncio.create_task(b.connect("x" * 4_000_000, []))
                    done, _ = await asyncio.wait({start}, timeout=4)
                    await self.end(b, start)
                    self.assertTrue(done, "still connecting")

    async def test_after_setup_then_live_is_turned_off(self):
        for name, (setup, make) in BACKENDS.items():
            with self.subTest(name), fast_links():
                async with Link(NoPongs) as net:
                    net.first = setup
                    b = make(f"ws://127.0.0.1:{net.port}")
                    await b.connect("", [])
                    ws = b.session._ws if name == "gemini" else b._ws
                    await until(lambda ws=ws: ws._spoke)
                    net.die()
                    talk = asyncio.create_task(b.send_audio(b"\x01\x02" * 2_000_000, b.audio_rate))
                    await until(lambda ws=ws: ws.paused)  # the send buffers are full
                    close = asyncio.create_task(b.close())
                    done, _ = await asyncio.wait({close}, timeout=4)
                    ws.transport.abort()
                    await self.end(b, talk, close)
                    self.assertTrue(done, "still closing")

    async def end(self, b, *tasks):
        """Let go of a socket that hangs, so that a failure cannot hang the tests."""
        for t in tasks:
            t.cancel()
        for t in [t for t in asyncio.all_tasks() if "keepalive" in repr(t)]:
            t.cancel()
        await asyncio.wait(tasks, timeout=1)


class Reconnecting(unittest.IsolatedAsyncioTestCase):
    async def test_a_network_that_stays_away_ends_live_after_bounded_attempts(self):
        for name in ("gemini", "duplex"):
            with self.subTest(name), fast_links():
                await self.gone(name)

    async def gone(self, name):
        setup, make = BACKENDS[name]
        module = {"gemini": gemini, "duplex": interactions}[name]
        with (
            mock.patch.object(module, "RECONNECT_DELAYS_S", (0, 0.01)),
            mock.patch.object(link, "RETRY_EVERY_S", 0.1),
            mock.patch.object(link, "RETRY_S", 0.5),
        ):
            async with Link() as net:
                net.first = setup
                b = make(f"ws://127.0.0.1:{net.port}")
                await b.connect("", [])
                self.addAsyncCleanup(b.close)
                await asyncio.sleep(0.15)
                net.refuse = True
                net.die()
                async with asyncio.timeout(5):
                    kinds = [ev.kind async for ev in b.events()]
                self.assertEqual(kinds, ["error", "closed"])
                tried = net.accepted - 1
                self.assertGreater(tried, 2)  # went on after the usual attempts
                self.assertLessEqual(tried, 8)  # one per RETRY_EVERY_S, then no more
                await asyncio.sleep(0.3)
                self.assertEqual(net.accepted - 1, tried)

    async def test_turning_live_off_ends_the_attempts(self):
        for name in ("gemini", "duplex"):
            module = {"gemini": gemini, "duplex": interactions}[name]
            usual = mock.patch.object(module, "RECONNECT_DELAYS_S", (0, 0.01))
            with self.subTest(name), fast_links(), usual, mock.patch.object(link, "RETRY_EVERY_S", 0.05):
                setup, make = BACKENDS[name]
                async with Link() as net:
                    net.first = setup
                    s = Session(Config())
                    self.addAsyncCleanup(s.close)
                    s.live = LiveAgent(s, make(f"ws://127.0.0.1:{net.port}"), mock.Mock(stats={}), None)
                    await s.live.start()
                    await asyncio.sleep(0.15)
                    net.refuse = True
                    net.die()
                    await until(lambda net=net: net.accepted > 2)
                    async with asyncio.timeout(1):
                        await s.live_stop()
                    tried = net.accepted
                    await asyncio.sleep(0.3)  # past the next attempts
                    self.assertEqual(net.accepted, tried)

    async def test_cancelling_a_connect_leaves_no_socket_or_watchdog(self):
        for name in ("gemini", "duplex"):  # the others do not wait for the setup
            with self.subTest(name), fast_links():
                async with Link() as net:  # never confirms the setup
                    before = asyncio.all_tasks()
                    b = BACKENDS[name][1](f"ws://127.0.0.1:{net.port}")
                    start = asyncio.create_task(b.connect("", []))
                    await until(lambda net=net: net.got and net.got[0])
                    start.cancel()
                    await asyncio.wait({start}, timeout=3)
                    self.assertTrue(start.cancelled())
                    await asyncio.sleep(0.1)
                    left = [t for t in asyncio.all_tasks() - before if "keepalive" in repr(t)]
                    self.assertEqual((left, net.accepted), ([], 1))

    async def test_rotation_does_not_wait_for_an_old_socket(self):
        class Stuck:
            async def __aexit__(self, *exc):
                await asyncio.sleep(60)

        s = GeminiLiveSession(model="m", api_key="x")
        s._ws_cm = Stuck()
        with mock.patch("freefall.providers.gemini_live.OLD_SOCKET_CLOSE_S", 0.05):
            with mock.patch.object(s, "connect", mock.AsyncMock()) as again:
                async with asyncio.timeout(2):
                    self.assertTrue(await s._rotate())
        again.assert_awaited_once()

    async def test_the_network_may_stay_away_for_a_while(self):
        async with Link() as net:
            net.first = [{"setupComplete": {}}, {"sessionResumptionUpdate": {"newHandle": "h", "resumable": True}}]
            b = gemini.GeminiLiveBackend(api_key="x", base_url=f"http://127.0.0.1:{net.port}")
            with (
                mock.patch.object(gemini.ResumingSession, "connection_class", Fast),
                mock.patch.object(gemini, "RECONNECT_DELAYS_S", (0, 0.01)),
                mock.patch.object(link, "RETRY_EVERY_S", 0.02),
            ):
                await b.connect("", [])
                self.addAsyncCleanup(b.close)
                await until(lambda: net.got[0])
                pending = asyncio.create_task(anext(b.events()))
                await asyncio.sleep(0.1)
                net.refuse = True
                net.die()
                await until(lambda: net.accepted > 6)
                net.refuse = False
                await until(lambda: len(net.got) > 1)
                self.assertFalse(pending.done())
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    def test_other_drops_keep_the_usual_attempts(self):
        self.assertEqual(list(link.reconnect_delays(object(), (0, 0.5))), [0, 0.5])
        with mock.patch.object(link, "RETRY_S", 0):
            self.assertEqual(list(link.reconnect_delays(mock.Mock(went_quiet=True), (0, 0.5))), [0, 0.5])


if __name__ == "__main__":
    unittest.main()
