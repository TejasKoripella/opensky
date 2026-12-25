"""The wait after a scroll or plain typing ends at the picture that shows it,
once the first such step in the app showed that nothing more comes after it."""

import asyncio
import io
import unittest

from PIL import Image, ImageDraw

from freefall.act.executor import Executor, ExecResult
from freefall.act.quartz import DryRunBackend
from freefall.brain.loop import MOTION_SHOTS, Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.elements import parse_table
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

W, H = 1280, 800
DISPLAY = DisplayGeometry(display_id=1, x=0, y=0, width_pt=W, height_pt=H, scale=1)
FIELD = dict(n=1, role="AXTextField", title="Name", x=200, y=300, w=300, h=30)
SCROLL, TYPE = "scroll 640 400 0 400", 'type "hello there"'
FULL, EARLY = 1.1, 0.8  # seconds: at least this is the whole wait, less than this is not


def picture(page=0, text="", caret=False, clock=0, items=False) -> bytes:
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    for y in range(0, 280, 40):
        d.rectangle((40, y + page * 13 % 40, 700, y + 14 + page * 13 % 40), fill=(90, 90, 90))
    d.rectangle((200, 300, 500, 330), outline="black")
    d.text((206, 308), text, fill="black")
    if caret:
        d.rectangle((300, 304, 301, 326), fill="black")
    d.rectangle((800 + clock * 60, 40, 1000 + clock * 60, 140), fill=(200, 30, 30))  # large: small ones never count
    if items:
        d.rectangle((40, 500, 700, 700), fill=(30, 30, 200))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=70)
    return out.getvalue()


class Bench:
    def __init__(self) -> None:
        self.clock, self.ring, self.app = SessionClock(), FrameRing(8), "Notes"
        self.controls = [FIELD]

        async def look():
            return parse_table(dict(table="t", frame_seq=self.ring.seq, frame=[W, H], elements=self.controls))

        self.brain = Brain(
            provider=None, decider=None, ring=self.ring, gate=SafetyGate(), clock=self.clock, telemetry=None,
            executor=Executor(DryRunBackend(), clock=self.clock, live=False), killswitch=KillSwitch(),
            config=BrainConfig(dry_run=False, platform="macos"), printer=lambda _: None, look=look,
        )  # fmt: skip
        self.brain.frontmost_app = lambda: self.app

    def show(self, captured=None, meta=True, **what) -> None:
        now = self.clock.now()
        f = Frame(picture(**what), W, H, now, display=DISPLAY)
        if meta:
            f.meta["captured"] = now if captured is None else captured
        self.ring.push(f)

    async def step(self, line=SCROLL, then=(), client=True, before=None) -> float:
        """Send `line`, show `then` ((seconds after it, what), ...), and wait
        for it to land. Seconds that took."""
        from freefall.brain.ahead import screen_of

        b, cmd = self.brain, parse_line(line)
        b._shots_at_press, b._landing_shots = b._last_shots(), self.ring.latest(MOTION_SHOTS)
        b._screen_at_press = screen_of(await b._read_controls())
        t = self.clock.now()
        b._last_dispatch_t, b._last_posted_client_t = t, t if client else None
        b._note_landing(cmd, ExecResult(cmd, posted_t=t, posted_client_t=t if client else None))

        async def film():
            for at, what in then:
                await asyncio.sleep(max(0, t + at - self.clock.now()))
                what = dict(what)
                if "ago" in what:
                    what["captured"] = t - what.pop("ago")
                if "controls" in what:
                    self.controls = what.pop("controls")
                self.show(**what)

        filming = asyncio.create_task(film())
        await b._let_it_land()
        took = self.clock.now() - t
        await filming
        return took

    async def learned(self, line=SCROLL, **shown) -> None:
        """One such step before, after which nothing more came."""
        self.show(page=8, **shown)
        assert await self.step(line, [(0.05, dict(page=9, text="old", **shown))]) > FULL
        assert list(self.brain._rests.values()) == [True]


class LandOnPicture(unittest.TestCase):
    """Each `case_` is a test. The waits are real, so all run side by side."""

    @classmethod
    def setUpClass(cls) -> None:
        async def case(name):
            test = cls("test_" + name)
            test.s = Bench()
            await getattr(test, "case_" + name)()

        async def together():
            names = [n[5:] for n in dir(cls) if n.startswith("case_")]
            return dict(zip(names, await asyncio.gather(*map(case, names), return_exceptions=True)))

        cls.results = asyncio.run(together())

    async def case_scroll_and_typing_land_at_their_picture(self):
        for line, new in (SCROLL, dict(page=1)), (TYPE, dict(items=True)):
            with self.subTest(line):
                s = Bench()
                await s.learned(line)
                took = await s.step(line, [(0.1, new)])
                self.assertTrue(0.39 < took < EARLY, took)  # 0.3 s of stillness after it

    async def case_typing_in_a_known_field_needs_its_text(self):
        s = self.s
        s.brain._focus = FIELD
        await s.learned(TYPE)
        self.assertLess(await s.step(TYPE, [(0.1, dict(page=9, text="hello there"))]), EARLY)
        # a caret, or anything beside the field, is not the text
        self.assertGreater(await s.step(TYPE, [(0.1, dict(page=9, text="hello there", caret=True, items=True))]), FULL)

    async def case_the_first_step_waits_and_so_does_another_app_or_kind(self):
        s = self.s
        await s.learned()
        s.app = "Mail"
        self.assertGreater(await s.step(then=[(0.05, dict(page=1))]), FULL)
        s.app = "Notes"
        self.assertGreater(await s.step(TYPE, [(0.05, dict(page=2))]), FULL)

    async def case_other_actions_wait_as_ever(self):
        async def took(line):
            s = Bench()
            await s.learned()
            s.brain._rests = {(k, "Notes"): True for k in (True, False)}
            return await s.step(line, [(0.05, dict(page=1))])

        lines = "press return", "press tab", "press down", "press cmd+a", "click 640 400", 'type "a\\n"', 'type "a\\t"'
        for line, seconds in zip(lines, await asyncio.gather(*map(took, lines))):
            self.assertGreater(seconds, FULL, line)

    async def case_nothing_changes(self):
        await self.s.learned()
        self.assertGreater(await self.s.step(), FULL)
        self.assertGreater(await self.s.step(then=[(0.1, dict(page=9, text="old"))]), FULL)

    async def case_keeps_waiting_while_the_screen_changes(self):
        await self.s.learned()
        took = await self.s.step(then=[(0.1, dict(page=1)), (0.3, dict(page=2)), (0.5, dict(page=3))])
        self.assertTrue(0.79 < took < FULL, took)

    # ---- not the effect of the step
    async def case_what_moved_before_does_not_count(self):
        s = self.s
        await s.learned()
        for tick in range(3):  # a large clock, or a slow spinner, while the model thinks
            s.show(page=9, text="old", clock=tick % 2)
        await asyncio.sleep(0.8)  # longer ago than _shots_at_press goes back
        self.assertGreater(await s.step(then=[(0.1, dict(page=9, text="old", clock=1))]), FULL)
        # and the scroll still does
        for tick in range(3):
            s.show(page=9, text="old", clock=tick % 2)
        self.assertLess(await s.step(then=[(0.1, dict(page=1, text="old", clock=1))]), EARLY)

    async def case_caret_and_small_clock_do_not_count(self):
        await self.s.learned()
        self.assertGreater(await self.s.step(then=[(0.1, dict(page=9, text="old", caret=True))]), FULL)

    async def case_clock_that_ticks_on_after_the_first_step(self):
        s = self.s
        s.show()
        await s.step(then=[(0.1, dict(clock=1)), (0.7, dict(clock=2))])
        self.assertEqual(list(s.brain._rests.values()), [False])

    async def case_picture_from_before_the_input(self):
        s = self.s
        await s.learned()
        self.assertGreater(await s.step(then=[(0.1, dict(page=1, ago=0.01))]), FULL)

    async def case_picture_from_before_that_comes_last(self):
        s = self.s
        await s.learned()
        # The page had moved already before the input; the picture after it shows the same page.
        self.assertGreater(await s.step(then=[(0.1, dict(page=1)), (0.12, dict(page=1, ago=0.01))]), FULL)
        # A real effect counts, though an older picture comes after it.
        self.assertLess(await s.step(then=[(0.1, dict(page=2)), (0.12, dict(page=1, ago=0.01))]), EARLY)

    async def case_no_capture_times(self):
        await self.s.learned()
        self.assertGreater(await self.s.step(then=[(0.1, dict(page=1, meta=False))]), FULL)
        self.assertGreater(await self.s.step(then=[(0.1, dict(page=2))], client=False), FULL)

    async def case_an_action_before_it_in_the_same_reply(self):
        s = self.s
        await s.learned()
        first = parse_line("click 640 400")
        s.brain._note_landing(first, ExecResult(first, posted_client_t=s.clock.now()))
        self.assertGreater(await s.step(then=[(0.1, dict(page=1))]), FULL)
        self.assertLess(await s.step(then=[(0.1, dict(page=2))]), EARLY)  # alone again

    # ---- content that comes in two parts
    async def case_second_part_after_the_first_step(self):
        for late in 0.5, 0.8, 1.0:
            with self.subTest(late):
                s = Bench()
                s.show()
                self.assertGreater(await s.step(then=[(0.05, dict(page=1)), (late, dict(page=1, items=True))]), FULL)
                self.assertEqual(list(s.brain._rests.values()), [False])
                self.assertGreater(await s.step(then=[(0.05, dict(page=2))]), FULL)

    async def case_second_part_in_new_controls(self):
        s = self.s
        s.show()
        more = dict(page=1, controls=[FIELD, dict(FIELD, n=2, title="More", y=500)])
        await s.step(then=[(0.05, dict(page=1)), (0.6, more)])
        self.assertEqual(list(s.brain._rests.values()), [False])

    async def case_reply_dropped_after_an_early_look(self):
        s = self.s
        await s.learned()
        self.assertLess(await s.step(then=[(0.05, dict(page=1))]), EARLY)
        s.show(page=1, items=True)
        s.brain._stale_look = True  # what the check before a reply's first action found
        await s.brain._let_it_land()
        s.brain._stale_look = False
        self.assertGreater(await s.step(then=[(0.05, dict(page=2))]), FULL)

    async def case_done_or_an_answer_from_an_early_look(self):
        class Model:
            name, supports_images, supports_audio_in, coordinate_space = "fake:model", True, False, "pixels"

            async def stream(self, messages, **_):
                yield reply

        async def turn(early, more):
            """Whether `reply` was dropped; `more`: seconds until the second part."""
            s = Bench()
            await s.learned()
            took = await s.step(then=[(0.05, dict(page=1))])
            b, b.provider, b.task, b._look_twice, ran = s.brain, Model(), "Go on", True, []
            assert took < EARLY and b._landed_early is not None
            b._landed_early = b._landed_early if early else None

            async def sent(cmd, *_):
                ran.append(cmd.raw)

            async def later():
                await asyncio.sleep(more)
                s.show(page=1, items=True)

            b._dispatch = b._dispatch_late = sent
            tasks = [asyncio.create_task(later())] if more else []
            await b._turn(2)
            await asyncio.gather(*tasks)
            self.assertEqual(bool(ran), not b._stale_look)
            return b._stale_look

        for reply in 'done "ok"\n', 'answer "ok"\n':
            with self.subTest(reply):
                dropped = await asyncio.gather(turn(True, 0.3), turn(True, 0), turn(False, 0.3))
                self.assertEqual(dropped, [True, False, False])


def _test(name):
    def test(self):
        if (error := self.results[name]) is not None:
            raise error

    return test


for _name in [n[5:] for n in dir(LandOnPicture) if n.startswith("case_")]:
    setattr(LandOnPicture, "test_" + _name, _test(_name))


if __name__ == "__main__":
    unittest.main()
