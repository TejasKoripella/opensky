"""Notice a Live socket whose link died without a word (Wi-Fi change, sleep,
a dropped VPN), and give the network time to come back.

The ping timeout built into websockets cannot do this. A pong waits behind the
audio and frames already queued, so a short timeout also drops links that are
only slow. And its timeout starts once the ping has been handed to the
network: with the send buffers full, as they soon are on a dead link, never.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Iterable, Iterator

from websockets.asyncio.client import ClientConnection
from websockets.protocol import State

RETRY_S = 30.0  # after a silent drop the network may be gone for a while
RETRY_EVERY_S = 3.0


class LiveConnection(ClientConnection):
    """Drops the link when nothing, not even a pong, has arrived for
    `quiet_limit_s`.

    Every ping is answered in turn, so on a slow link pongs are late but keep
    coming. Measure before lowering the limit: over simulated links that can
    carry Live's audio (400 kbit/s up), a 5 s stall with 1 s of latency kept
    pongs away for up to 25 s.

    A server that talks but has never answered a ping may just be quiet: its
    silence does not count while the connection is open."""

    quiet_limit_s = 30.0
    check_s = 2.0
    went_quiet = False
    _heard = False
    _spoke = False
    _answers_pings = False

    def data_received(self, data: bytes) -> None:
        self._heard = True
        super().data_received(data)

    def process_event(self, event: Any) -> None:
        self._spoke = self.response is not None  # the first event is the handshake's reply
        super().process_event(event)

    def acknowledge_pings(self, data: bytes) -> None:
        self._answers_pings = True
        super().acknowledge_pings(data)

    async def keepalive(self) -> None:
        # Counted in checks, not by the clock: time the computer slept or this
        # process hung is not the link's.
        quiet = 0.0
        while quiet < self.quiet_limit_s:
            if self.protocol.state is State.OPEN:
                self.protocol.send_ping(b"")
                self.send_data()  # no drain: that waits for the link
            await asyncio.sleep(self.check_s)
            # While paused, we are the ones not reading.
            heard = self._heard or self.recv_messages.paused
            no_pongs = self._spoke and not self._answers_pings and self.protocol.state is State.OPEN
            quiet = 0.0 if heard or no_pongs else quiet + self.check_s
            self._heard = False
        self.went_quiet = True
        self.transport.abort()  # recv() and send() raise ConnectionClosed


def reconnect_delays(ws: Any, usual: Iterable[float]) -> Iterator[float]:
    """Seconds to wait before each reconnect attempt. When the link went quiet
    the network itself may be down and every attempt fail at once: go on for
    RETRY_S, so that noticing sooner does not mean giving up sooner."""
    end = time.monotonic() + RETRY_S
    yield from usual
    while getattr(ws, "went_quiet", False) and time.monotonic() < end:
        yield RETRY_EVERY_S
