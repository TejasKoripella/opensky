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
from contextlib import suppress
from unittest import mock

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from freefall.live import gemini, interactions, link, openai
from freefall.providers.gemini_live import GeminiLiveSession

PCM = b"\x01\x02" * 16_000


class Fast(link.LiveConnection):
    quiet_limit_s = 0.4
    check_s = 0.05


class Link:
    """A server that answers setup, behind a proxy with small buffers.
    `silent`: connections through it stop passing bytes, without a reset."""

    def __init__(self):
        self.got: list[list[dict]] = []  # messages per connection
        self.first: list[dict] = []
        self.silent: asyncio.Event = asyncio.Event()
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

        self.server = await serve(handler, "127.0.0.1", 0, compression=None, max_size=None, close_timeout=0.1)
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
                if dead.is_set():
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
            b = openai.OpenAIRealtimeBackend(api_key="x", base_url=f"ws://127.0.0.1:{net.port}")
            plain = mock.patch.object(openai, "connect", lambda url, ssl=None, **kw: connect(url, **kw))
            with plain, mock.patch.object(openai, "LiveConnection", Fast):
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
            await ws.send("{}")
            await until(lambda: ws.recv_messages.paused)
            await asyncio.sleep(1.0)
            self.assertEqual([json.loads(await ws.recv())["n"] for _ in range(60)], list(range(60)))
            await ws.close()

    async def test_closing_a_dead_link_ends(self):
        async with Link() as net:
            ws = await net.connection(Fast)
            net.die()
            blocked = asyncio.create_task(ws.send("x" * 4_000_000))
            await asyncio.sleep(0.05)
            async with asyncio.timeout(3):
                await ws.close()
            await asyncio.gather(blocked, return_exceptions=True)


class Reconnecting(unittest.IsolatedAsyncioTestCase):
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
