"""A Codex or Antigravity program that stops reading is ended and replaced; one
that is only slow is left alone. The programs here are stand-ins."""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from freefall.agents.antigravity import Agy
from freefall.providers import chatgpt
from freefall.providers.base import ProviderError
from freefall.providers.chatgpt import ChatGPTProvider, FrozenError, ProcessTransport
from freefall.types import Message

STALL = 0.3
BIG = "x" * 400_000  # about a screenshot

# argv: folder. It does what the file "do" in there says, once: "hang METHOD"
# stops reading before METHOD is answered, "hangafter METHOD" just after.
STAND_IN = r"""
import json, os, sys, time
from pathlib import Path
D = Path(sys.argv[1]); DO = D / "do"
def log(x):
    with open(D / "log", "a") as f: f.write(x + "\n")
def out(m): sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
def now(what, method):
    if DO.exists() and DO.read_text() == f"{what} {method}":
        DO.unlink(); return True
def lines():
    buf = b""
    while True:
        slow = DO.exists() and DO.read_text() == "slowread"
        got = os.read(0, 8192 if slow else 1 << 20)
        if not got: return
        if slow: time.sleep(0.03)
        buf += got
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield json.loads(line)
log(f"start {os.getpid()}")
n = 0
for m in lines():
    me, i = m.get("method"), m.get("id")
    log(f"got {me}")
    if i is None: continue
    if now("hang", me): time.sleep(600)
    if now("slowreply", me): time.sleep(0.9)
    n += 1
    out({"id": i, "result": {"account": {"type": "chatgpt"}, "data": [], "thread": {"id": f"t{n}"},
        "turn": {"id": f"u{n}"}, "protocolVersion": 1, "sessionId": f"s{n}", "stopReason": "end_turn"}})
    if now("hangafter", me): time.sleep(600)
    if me == "turn/start":
        t = m["params"]["threadId"]
        out({"method": "item/agentMessage/delta", "params": {"threadId": t, "itemId": "i", "delta": "done \"ok\"\n"}})
        out({"method": "turn/completed", "params": {"threadId": t, "turn": {"id": f"u{n}", "status": "completed"}}})
"""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "cli.py").write_text(STAND_IN)
        self.argv = [sys.executable, str(self.dir / "cli.py"), str(self.dir)]
        patch = mock.patch.object(ProcessTransport, "stall_s", STALL, create=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.tasks = asyncio.all_tasks()

    def do(self, what: str) -> None:
        (self.dir / "do").write_text(what)

    def log(self) -> list[str]:
        return (self.dir / "log").read_text().splitlines()

    def pids(self) -> list[int]:
        return [int(x.split()[1]) for x in self.log() if x.startswith("start")]

    async def nothing_left(self) -> None:
        for _ in range(100):
            left = asyncio.all_tasks() - self.tasks - {asyncio.current_task()}
            if not left and (os.name == "nt" or not any(map(alive, self.pids()))):
                break
            await asyncio.sleep(0.02)
        self.assertEqual(left, set())
        if os.name != "nt":
            self.assertEqual([p for p in self.pids() if alive(p)], [])
        self.assertEqual(chatgpt._LIVE_PIDS & set(self.pids()), set())


class WindowsPipe:
    """How a Windows pipe looks from here: what one write held counts as
    waiting until the program has read all of it."""

    def __init__(self, seconds: float):
        self.transport, self.seconds, self.left, self.got = self, seconds, 0, b""
        self.free = asyncio.Event()

    def is_closing(self) -> bool:
        return False

    def get_write_buffer_size(self) -> int:
        return self.left

    def write(self, data: bytes) -> None:
        self.left += len(data)
        self.got += data
        self.free.clear()
        asyncio.get_running_loop().call_later(self.seconds * len(data) / 16384, self._read)

    def _read(self) -> None:
        self.left = 0
        self.free.set()

    async def drain(self) -> None:
        await self.free.wait()


class WindowsTests(Base):
    async def test_slow_reader_is_left_alone(self):
        t = ProcessTransport(self.argv, env={})
        t.proc = mock.Mock(stdin=WindowsPipe(STALL / 5))
        start = time.monotonic()
        await t.send({"x": BIG[:160_000]})
        self.assertGreater(time.monotonic() - start, STALL * 1.5)
        self.assertEqual(t.proc.stdin.got, b'{"x":"%s"}\n' % BIG[:160_000].encode())


class CodexTests(Base):
    async def asyncTearDown(self):
        await chatgpt.close_all()
        await self.nothing_left()

    def codex(self, **k) -> ChatGPTProvider:
        return ChatGPTProvider(argv=self.argv, **k)

    async def task(self, p: ChatGPTProvider, text: str = BIG, limit: float = 8) -> str:
        async with asyncio.timeout(limit):
            return "".join([x async for x in p.stream([Message("system", "s"), Message("user", text)])])

    async def test_frozen_while_idle(self):
        """Also with short messages, which a pipe holds without anyone reading."""
        for lines in ("text", "tool"):
            for text in (BIG, "short"):
                with self.subTest(lines=lines, text=len(text)):
                    before = len(self.pids()) if (self.dir / "log").exists() else 0
                    self.do("hangafter mcpServerStatus/list")
                    await chatgpt.close_all()
                    p = self.codex(lines=lines)
                    await p.warm()
                    t = time.monotonic()
                    self.assertEqual((await self.task(p, text)).strip(), 'done "ok"')
                    self.assertGreaterEqual(time.monotonic() - t, STALL * 0.9)
                    self.assertEqual(len(self.pids()) - before, 2)
                    self.assertEqual((await self.task(self.codex(lines=lines), text)).strip(), 'done "ok"')
                    self.assertEqual(len(self.pids()) - before, 2)

    async def test_frozen_before_the_screenshot(self):
        self.do("hangafter thread/start")
        self.assertEqual(await self.task(self.codex()), 'done "ok"\n')
        self.assertEqual(self.log().count("got turn/start"), 1)

    async def test_frozen_after_it_accepted(self):
        """That task ends at the turn's own limit, as before; the next one works."""
        self.do("hangafter turn/start")
        with self.assertRaisesRegex(ProviderError, "longer than"):
            await self.task(self.codex(turn_timeout_s=0.3))
        self.assertEqual(await self.task(self.codex()), 'done "ok"\n')

    async def test_frozen_twice_is_reported(self):
        real = chatgpt.shared_client

        async def again(*a):
            self.do("hangafter thread/start")
            return await real(*a)

        with mock.patch.object(chatgpt, "shared_client", again), self.assertRaises(FrozenError):
            await self.task(self.codex())
        self.assertEqual(len(self.pids()), 2)

    async def test_others_waiting_on_it_are_told(self):
        self.do("hang thread/start")
        p = self.codex()
        client = await p._client()
        accepted = asyncio.create_task(client.request("thread/start", {}))
        turn = client.subscribe("t")
        async with asyncio.timeout(3):
            while "got thread/start" not in self.log():
                await asyncio.sleep(0.01)
        first, second = await asyncio.wait_for(
            asyncio.gather(
                client.request("turn/start", {"x": BIG}), client.request("turn/start", {}), return_exceptions=True
            ),
            5,
        )
        self.assertIsInstance(first, FrozenError)
        self.assertIsInstance(second, FrozenError)
        with self.assertRaises(ProviderError) as caught:
            await asyncio.wait_for(accepted, 2)
        self.assertNotIsInstance(caught.exception, FrozenError)  # it may have run: never sent again
        self.assertIsNone(await asyncio.wait_for(turn.get(), 2))
        self.assertEqual(client._pending, {})

    async def test_thread_opened_ahead_froze(self):
        self.do("hangafter mcpServerStatus/list")
        p = self.codex()
        ahead = asyncio.create_task(p.prepare("s"))
        await asyncio.sleep(0.3)
        self.assertEqual(await self.task(p), 'done "ok"\n')
        await ahead

    async def test_slow_reader_is_left_alone(self):
        p = self.codex()
        await self.task(p)
        self.do("slowread")
        t = time.monotonic()
        self.assertEqual(await self.task(p), 'done "ok"\n')
        self.assertGreater(time.monotonic() - t, STALL * 2)
        self.assertEqual(len(self.pids()), 1)

    async def test_slow_reply_is_left_alone(self):
        for method in ("thread/start", "turn/start"):
            self.do(f"slowreply {method}")
            t = time.monotonic()
            self.assertEqual(await self.task(self.codex()), 'done "ok"\n')
            self.assertGreater(time.monotonic() - t, STALL * 2)
        self.assertEqual(len(self.pids()), 1)

    async def test_killed_program_recovers(self):
        await self.task(self.codex())
        os.kill(self.pids()[0], getattr(signal, "SIGKILL", signal.SIGTERM))
        await asyncio.sleep(0.2)
        self.assertEqual(await self.task(self.codex()), 'done "ok"\n')
        self.assertEqual(len(self.pids()), 2)
        chatgpt._LIVE_PIDS.discard(self.pids()[0])  # an exit by itself is not noted there, as before

    async def test_cancelled_message_is_still_whole(self):
        client = await self.codex()._client()
        self.do("slowread")
        cut = asyncio.create_task(client.request("turn/start", {"threadId": "t", "x": BIG}))
        await asyncio.sleep(0.1)
        cut.cancel()
        await asyncio.gather(cut, return_exceptions=True)
        self.assertEqual(client._pending, {})
        await asyncio.wait_for(client.request("account/read", {}), 5)
        self.assertEqual(self.log()[-2:], ["got turn/start", "got account/read"])

    @unittest.skipIf(os.name == "nt", "stopping a process is Unix only")
    async def test_stopped_child_of_a_script_is_ended(self):
        """npm's `codex` is a script that starts the real program."""
        wrapper = "import subprocess, sys; subprocess.run([sys.executable, *sys.argv[1:]])"
        self.argv = [sys.executable, "-c", wrapper, *self.argv[1:]]
        p = self.codex()
        await p.warm()
        child = self.pids()[0]
        os.kill(child, signal.SIGSTOP)
        self.addCleanup(lambda: alive(child) and os.kill(child, signal.SIGKILL))
        self.assertEqual(await self.task(p), 'done "ok"\n')
        for _ in range(100):
            if not alive(child):
                break
            await asyncio.sleep(0.02)
        self.assertFalse(alive(child))


class AntigravityTests(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.agy = Agy(self.argv, str(self.dir / "work"), {})

    async def asyncTearDown(self):
        await self.agy.close()
        await self.nothing_left()

    async def test_frozen_before_the_request(self):
        for text in (BIG, "short"):
            with self.subTest(text=len(text)):
                self.do("hangafter session/new")
                await self.agy.renew() if self.agy.t else await self.agy.ready()
                before = self.log().count("got session/prompt")
                self.assertEqual(await asyncio.wait_for(self.agy.prompt(text), 8), "end_turn")
                self.assertEqual(self.log().count("got session/prompt") - before, 1)
                self.assertEqual(await asyncio.wait_for(self.agy.prompt(text), 8), "end_turn")

    async def test_stopped_meanwhile_is_not_sent_again(self):
        self.do("hangafter session/new")
        await self.agy.ready()
        asking = asyncio.create_task(self.agy.prompt(BIG))
        await asyncio.sleep(0.1)
        await asyncio.wait_for(self.agy.cancel(), 5)
        with self.assertRaisesRegex(FrozenError, "Antigravity"):
            await asyncio.wait_for(asking, 5)
        self.assertEqual(len(self.pids()), 1)
        self.assertNotIn("got session/prompt", self.log())

    async def test_stopped_while_the_new_one_starts(self):
        self.do("hangafter session/new")
        await self.agy.ready()
        asking = asyncio.create_task(self.agy.prompt(BIG))
        async with asyncio.timeout(3):
            while len(self.pids()) < 2:
                await asyncio.sleep(0.001)
        self.do("slowreply session/new")
        await self.agy.cancel()
        self.assertEqual(await asyncio.wait_for(asking, 5), "cancelled")
        self.assertNotIn("got session/prompt", self.log())

    async def test_slow_answer_is_left_alone(self):
        self.do("slowreply session/prompt")
        self.assertEqual(await asyncio.wait_for(self.agy.prompt(BIG), 8), "end_turn")
        self.assertEqual(len(self.pids()), 1)


if __name__ == "__main__":
    unittest.main()
