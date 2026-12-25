"""A kept plan starts without the model, also when the first read of the
controls is slow; and that wait costs nothing where no plan needs it."""

import asyncio
import io
import time
import unittest
from contextlib import nullcontext
from types import SimpleNamespace

from PIL import Image, ImageDraw

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.loop import PLAN_LOOK_S, Brain, BrainConfig
from freefall.brain.recall import Plan, PlanMemory
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.desk.engine import DeskBrain
from freefall.elements import parse_table
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

W, H = 640, 400
DISPLAY = DisplayGeometry(display_id=1, x=0, y=0, width_pt=W, height_pt=H, scale=1)
TASK = "Walk through the wizard"


def jpeg(shade: int) -> bytes:
    im = Image.new("RGB", (W, H), "white")
    ImageDraw.Draw(im).rectangle((20, 20, 300, 200), fill=(shade, shade, shade))
    out = io.BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


class Model:
    name, supports_images, supports_audio_in, coordinate_space = "fake:model", True, False, "pixels"

    def __init__(self) -> None:
        self.asked: list[tuple[float, bytes]] = []

    async def stream(self, messages, *, images=(), **_):
        self.asked.append((time.monotonic(), images[-1].jpeg))
        yield 'done "finished"\n'


class Log:
    enabled = False

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def event(self, type_, **fields):
        self.events.append((type_, fields))


class Run:
    """One request. `reads`: how long each read of the controls takes, the last
    one from then on; `name`: the button on screen; `at`: things that happen."""

    def __init__(self, reads=(0.4, 0.01), name="Next", step='tap "Next"', plan=True, at=(), **config):
        self.reads, self.label, self.at, self.x = list(reads), name, at, 100
        self.reading, self.confirms, self.clicks = 0, 0, []
        self.clock, self.ring, self.kill = SessionClock(), FrameRing(8), KillSwitch()
        self.model, self.log = Model(), Log()
        plans = PlanMemory(None)
        plans._plans = [Plan(TASK, "", [step])] if plan else []

        async def confirm(cmd, verdict):
            self.confirms += 1
            return True

        self.brain = Brain(
            provider=self.model, decider=None, ring=self.ring, gate=SafetyGate(confirm=confirm, live=True), clock=self.clock,
            executor=Executor(DryRunBackend(), clock=self.clock, killswitch=self.kill, live=False),
            telemetry=self.log, killswitch=self.kill, printer=lambda _: None, look=self.look, plans=plans,
            config=BrainConfig(**{"dry_run": False, "platform": "macos", "replan_check": False, **config}),
        )  # fmt: skip
        self.brain.acting = nullcontext  # nothing acts here: leave the lock to a real run
        dispatch = self.brain._dispatch

        async def dispatched(cmd, *a, **k):
            await dispatch(cmd, *a, **k)
            if cmd.verb != "done":
                self.clicks.append(cmd.raw)
                asyncio.get_running_loop().call_later(0.03, self.show, 200)  # the app reacts

        self.brain._dispatch = dispatched

    def show(self, shade: int) -> None:
        self.ring.push(Frame(jpeg(shade), W, H, self.clock.now(), display=DISPLAY))

    async def look(self):
        button = dict(n=1, role="AXButton", title=self.label, x=self.x, y=100, w=80, h=30)
        self.reading += 1
        try:
            await asyncio.sleep(self.reads.pop(0) if len(self.reads) > 1 else self.reads[0])
        finally:
            self.reading -= 1
        return parse_table(dict(table="look", frame_seq=self.ring.seq, frame=[W, H], elements=[button]))

    async def go(self):
        self.show(0)
        loop = asyncio.get_running_loop()
        for delay, what in self.at:
            loop.call_later(delay, what, self)
        self.t0 = time.monotonic()
        async with asyncio.timeout(10):
            self.result = await self.brain.run(TASK)
        self.took = time.monotonic() - self.t0
        return self

    @property
    def asked_after(self) -> float:
        return self.model.asked[0][0] - self.t0

    def logged(self, kind: str) -> list[dict]:
        return [f for k, f in self.log.events if k == kind]


def run(**how) -> Run:
    async def one():
        return await Run(**how).go()

    return asyncio.run(one())


class PlanWaitsForControls(unittest.TestCase):
    def test_slow_read_still_starts_the_plan(self):
        r = run()
        self.assertEqual(r.model.asked, [])
        self.assertEqual(r.clicks, ["click 140 115"])

    def test_the_wait_ends_with_the_read_and_is_logged(self):
        r = run(name="Other")  # the plan's control is gone: the model, right after the read
        self.assertEqual((len(r.model.asked), r.clicks), (1, []))
        self.assertTrue(0.35 < r.asked_after < PLAN_LOOK_S - 0.2, r.asked_after)
        (read,) = r.logged("first_look")
        self.assertEqual(set(read), {"ms"})
        self.assertGreaterEqual(read["ms"], 380)

    def test_a_read_that_never_comes(self):
        r = run(reads=(30,))
        self.assertEqual((len(r.model.asked), r.clicks), (1, []))
        self.assertTrue(PLAN_LOOK_S - 0.05 < r.asked_after < PLAN_LOOK_S + 0.4, r.asked_after)

    def test_a_read_that_fails(self):
        async def broken():
            await asyncio.sleep(0.4)
            raise OSError("gone")

        async def one():
            r = Run()
            r.brain.look = broken
            return await r.go()

        r = asyncio.run(one())
        self.assertEqual((len(r.model.asked), r.clicks), (1, []))
        self.assertLess(r.asked_after, PLAN_LOOK_S - 0.2)

    def test_nobody_else_waits(self):
        for how in (dict(plan=False), dict(dry_run=True), dict(step='press "cmd+n"')):
            with self.subTest(how):
                r = Run(**how)
                r.brain.task = TASK
                self.assertIsNone(r.brain._plan_start())
        for how in (dict(plan=False), dict(dry_run=True), dict(guide=True)):
            with self.subTest(how):
                self.assertLess(run(reads=(30,), **how).asked_after, 0.4)

    def test_the_desk_does_not_wait_when_it_knows_what_to_do(self):
        for lines, begun in ((['tap "Next"'], []), (None, ['tap "Next"'])):
            desk = SimpleNamespace(engine=SimpleNamespace(instant_lines=lines), begun=begun)
            self.assertIsNone(DeskBrain._plan_start(desk))

    def test_moved_while_it_was_read(self):
        # The read says x=100. The click goes where the button is now.
        def move(r):
            r.x = 300
            r.show(120)

        r = run(at=[(0.3, move)])
        self.assertEqual((r.model.asked, r.clicks), ([], ["click 340 115"]))

    def test_the_model_never_gets_the_picture_from_before_the_wait(self):
        for reads in ((0.4, 0.01), (30, 0.01)):
            with self.subTest(reads):
                r = run(reads=reads, name="Other", at=[(0.3, lambda r: r.show(120))])
                self.assertEqual([p for _, p in r.model.asked], [jpeg(120)])

    def test_a_risky_step_asks_once(self):
        r = run(name="Place order", step='tap "Place order"')
        self.assertEqual((r.model.asked, r.confirms, r.clicks), ([], 1, ["click 140 115"]))

    def test_a_stop_ends_the_wait_and_the_read(self):
        async def one():
            r = await Run(reads=(30,), at=[(0.4, lambda r: r.kill.trigger("Esc pressed twice"))]).go()
            left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            return r, left

        r, left = asyncio.run(one())
        self.assertEqual((r.result.status, r.model.asked, r.clicks, left, r.reading), ("stopped", [], [], [], 0))
        self.assertLess(r.took, 0.55)

    def test_a_cancel_ends_the_wait_and_the_read(self):
        async def one():
            r = Run(reads=(30,))
            task = asyncio.create_task(r.go())
            await asyncio.sleep(0.4)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0.02)
            return r, [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

        r, left = asyncio.run(one())
        self.assertEqual((r.model.asked, r.clicks, left, r.reading), ([], [], [], 0))

    def test_a_takeover_ends_the_wait(self):
        r = run(reads=(30,), at=[(0.4, lambda r: r.brain.interrupt("user input"))])
        self.assertEqual(r.clicks, [])
        self.assertLess(r.asked_after, 0.6)


if __name__ == "__main__":
    unittest.main()
