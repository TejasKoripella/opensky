"""A reply written while a video plays: it runs when only the video moved, and
is dropped, as ever, when what it acts on may have changed."""

import asyncio
import io
import random
import unittest

from PIL import Image, ImageDraw

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.ahead import screen_of
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.elements import ElementStore, parse_table
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

W, H = 1280, 800
VIDEO = (800, 400, 400, 240)
DISPLAY = DisplayGeometry(display_id=1, x=0, y=0, width_pt=W, height_pt=H, scale=1)
NEXT = dict(n=1, role="AXButton", title="Next", x=200, y=600, w=120, h=36)
PLAY = dict(n=2, role="AXButton", title="Play", x=900, y=500, w=60, h=40)
CLOCK = dict(n=3, role="AXSlider", title="Position", value="0:01", x=800, y=620, w=400, h=16)
NAME = dict(n=4, role="AXTextField", title="Name", value="", x=200, y=300, w=300, h=30)
OK = dict(n=5, role="AXButton", title="OK", x=940, y=560, w=80, h=30, layer="dialog")


class Screen:
    """What the stand-in client shows; `apply` changes it while the model thinks."""

    def __init__(self) -> None:
        self.video, self.drawn, self.scrolled = VIDEO, [], 0
        self.controls, self.windows, self.tick = [NEXT, PLAY, CLOCK, NAME], 1, 0
        self.spinner, self.cut_off, self.behind = None, False, 0  # behind: how many pictures older the controls are

    def jpeg(self) -> bytes:
        self.tick += 1
        im = Image.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(im)
        for y in range(0, H, 40):
            d.rectangle((40, y - self.scrolled % 40, 700, y + 14 - self.scrolled % 40), fill=(90, 90, 90))
        if self.video:
            x, y, w, h = self.video
            r = random.Random(self.tick)
            for i in range(0, w, 40):
                for j in range(0, h, 40):
                    d.rectangle((x + i, y + j, x + i + 39, y + j + 39), fill=tuple(r.randrange(256) for _ in range(3)))
        if self.spinner:
            d.rectangle(self.spinner, fill=(self.tick * 90 % 256, 0, 0))
        for box in self.drawn:
            d.rectangle(box, fill=(200, 220, 255))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=70)
        return out.getvalue()


class Model:
    name, supports_images, supports_audio_in, coordinate_space = "fake:model", True, False, "pixels"

    def __init__(self, reply: str, happens, midway=None) -> None:
        self.reply, self.happens, self.midway = reply, happens, midway

    async def stream(self, messages, **_):
        await asyncio.sleep(0.05)
        self.happens()
        await asyncio.sleep(0.12)
        for i, line in enumerate(self.reply.splitlines(keepends=True)):
            if i == 1 and self.midway:
                await asyncio.sleep(0.1)  # the first line has been looked at by now
                self.midway()
                await asyncio.sleep(0.05)
            yield line
            await asyncio.sleep(0.01)


async def turn(
    reply="click 260 618\n", happens=lambda s: None, before=lambda s: None, ask=lambda s: None, tables="pushed", midway=None
):
    """What of `reply` ran. `before`: the screen before the last action;
    `ask`: what that action did; `happens`: while the model thinks;
    `midway`: between the first and the second line of its reply."""
    clock, ring, store, screen = SessionClock(), FrameRing(8), ElementStore(), Screen()
    kill, ran = KillSwitch(), []
    before(screen)

    def table():
        return parse_table(
            dict(
                table="t", frame_seq=max(0, ring.seq - screen.behind), frame=[W, H], truncated=screen.cut_off,
                elements=[dict(c) for c in screen.controls],
            )  # fmt: skip
        )

    async def look():
        return table() if tables == "read" else None

    async def capture():
        last = None
        while True:
            jpeg = screen.jpeg()
            if jpeg != last:
                ring.push(Frame(jpeg, W, H, clock.now(), display=DISPLAY, meta={"windows": screen.windows}))
                if tables == "pushed":
                    store.put(table())
            last = jpeg
            await asyncio.sleep(0.01)

    brain = Brain(
        provider=Model(reply, lambda: happens(screen), midway and (lambda: midway(screen))), decider=None, ring=ring, gate=SafetyGate(), clock=clock,
        executor=Executor(DryRunBackend(), clock=clock, killswitch=kill, live=False), telemetry=None, killswitch=kill,
        config=BrainConfig(dry_run=False, platform="macos", replan_check=False),
        printer=lambda _: None, elements=store if tables == "pushed" else None,
        look=look if tables != "pushed" else None,
    )  # fmt: skip

    async def film(shots):
        seq = ring.seq + (shots if screen.video else 1 - bool(ring.seq))
        assert await ring.wait_for(lambda f: f.seq >= seq, 5)

    async def sent(cmd, *_):
        ran.append(cmd.raw)

    brain._dispatch = brain._dispatch_late = sent
    filming = asyncio.create_task(capture())
    try:
        async with asyncio.timeout(10):
            await film(6)
            brain._shots_at_press = ring.latest(5)
            ask(screen)
            await film(6)
            brain.task, brain._look_twice = "Go on", True
            await brain._turn(2)
    finally:
        filming.cancel()
    assert bool(ran) != brain._stale_look
    return ran


class ReplyBesideVideo(unittest.TestCase):
    def runs(self, *hows, **how):
        for case in hows or [how]:
            with self.subTest(case):
                self.assertTrue(asyncio.run(turn(**case)))

    def dropped(self, *hows, **how):
        async def together():
            return await asyncio.gather(*(turn(**case) for case in hows or [how]))

        for case, ran in zip(hows or [how], asyncio.run(together())):
            with self.subTest(case):
                self.assertEqual(ran, [])

    # ---- the reply has nothing to do with the video
    def test_target_beside_the_video(self):
        long = 'fill "Name" "Ann"\ntap "Next"\ndone "ok"\n'
        self.runs(*(dict(reply=r) for r in ("click 260 618\n", "press #1\n", 'tap "Next"\n', long)))

    def test_tables_that_are_read_and_not_pushed(self):
        self.runs(tables="read")

    def test_the_clock_of_the_video_may_run(self):
        def later(s):
            s.controls = [NEXT, PLAY, {**CLOCK, "value": "0:02"}, NAME]

        self.runs(happens=later)

    def test_still_page(self):
        self.runs(before=lambda s: setattr(s, "video", None))

    # ---- it may have
    def test_target_in_the_video(self):
        self.dropped(*(dict(reply=r) for r in (
            "click 1000 500\n", "press #2\n", 'tap "Play"\n', "click 795 500\n",
            'tap "Next"\ntap "Play"\n', "click 260 618\nclick 1000 500\n",
        )))  # fmt: skip

    def test_control_that_reaches_under_the_video(self):
        wide = dict(n=6, role="AXButton", title="Card", x=180, y=560, w=700, h=90)
        self.dropped(before=lambda s: s.controls.append(wide))

    def test_lines_that_do_not_say_where_they_land(self):
        self.dropped(*(dict(reply="click 260 618\n" + line) for line in (
            "press space\n", 'type "x"\n', "scroll 260 618 0 300\n", "drag 260 618 300 300\n", 'open "Mail"\n',
            'tap "Not there yet"\n', 'tap "Next" x3\n', 'tap "Next" until "Finish"\n', 'tap "Next" if shown\n',
        )))  # fmt: skip

    def test_dialog_with_controls_over_the_video(self):
        def dialog(s):
            s.controls = [*s.controls, OK]
            s.drawn = [(850, 450, 1100, 600)]

        self.dropped(happens=dialog)

    def test_controls_changed_and_nothing_else(self):
        def to(change):
            return dict(happens=lambda s: setattr(s, "controls", [{**NEXT, **change}, *s.controls[1:]]))

        self.dropped(*map(to, ({"enabled": False}, {"title": "Delete"}, {"value": "1"}, {"y": 604}, {"w": 90})))

    def test_dialog_only_in_pixels_beside_the_video(self):
        self.dropped(happens=lambda s: s.drawn.append((300, 200, 420, 290)))

    def test_dialog_only_in_pixels_inside_the_video(self):
        self.dropped(happens=lambda s: s.drawn.append((900, 460, 1020, 540)))

    def test_video_that_ended(self):
        self.dropped(happens=lambda s: setattr(s, "video", None))

    def test_window_that_opened(self):
        self.dropped(happens=lambda s: setattr(s, "windows", 2))

    def test_page_that_scrolls(self):
        self.dropped(happens=lambda s: setattr(s, "scrolled", 20))

    def test_video_that_moved(self):
        self.dropped(happens=lambda s: setattr(s, "video", (760, 200, 400, 240)))

    def test_new_page_while_the_video_plays(self):
        def navigate(s):
            s.controls = [{**NEXT, "title": "Pay"}, PLAY]
            s.drawn = [(40, 40, 700, 300)]

        self.dropped(happens=navigate)

    def test_motion_that_the_last_action_began(self):
        # A slide that comes in after Next: pressing Next again would skip one.
        self.dropped(before=lambda s: setattr(s, "video", None), ask=lambda s: setattr(s, "video", VIDEO))

    def test_motion_over_most_of_the_screen(self):
        self.dropped(before=lambda s: setattr(s, "video", (0, 0, W, 560)))

    def test_no_controls_to_compare(self):
        self.dropped(before=lambda s: setattr(s, "controls", []))
        self.dropped(tables="read", before=lambda s: setattr(s, "controls", []))

    def test_word_elements_are_not_counted_as_controls(self):
        word = {**NEXT, "role": "word"}
        # OCR words alone leave _controls() empty, so nothing was compared.
        self.dropped(before=lambda s: setattr(s, "controls", [word]))
        # Even alongside real controls, a word target is not tracked by _controls().
        self.dropped(reply='tap "Next"\n', before=lambda s: setattr(s, "controls", [word, PLAY]))

    def test_something_else_that_starts_to_move(self):
        self.dropped(happens=lambda s: setattr(s, "spinner", (300, 200, 420, 290)))

    def test_change_while_the_reply_is_still_being_written(self):
        two = 'click 260 618\ntap "Next"\n'
        self.runs(reply=two, midway=lambda s: None)
        self.dropped(
            dict(reply=two, midway=lambda s: setattr(s, "controls", [{**NEXT, "enabled": False}, *s.controls[1:]])),
            dict(reply=two, midway=lambda s: setattr(s, "windows", 2)),
        )

    def test_list_of_controls_that_is_cut_off(self):
        self.dropped(before=lambda s: setattr(s, "cut_off", True), happens=lambda s: setattr(s, "cut_off", False))

    def test_controls_read_before_the_picture(self):
        self.dropped(before=lambda s: setattr(s, "behind", 1000), happens=lambda s: setattr(s, "behind", 0))

    def test_whole_screen_without_tables(self):
        self.dropped(tables="none")


class LandingBesideVideo(unittest.TestCase):
    """The wait after an action, on a page whose video never stands still."""

    def left(self, pictures, controls):
        """Seconds until it ends; `pictures`, `controls`: when the new ones come."""

        async def go():
            clock, ring, screen = SessionClock(), FrameRing(64), Screen()
            new = [{**NEXT, "title": "Pay"}, PLAY]
            start = None

            def since():
                return clock.now() - start if start is not None else -1

            async def look():
                up = new if since() >= controls else [NEXT, PLAY]
                return parse_table(dict(table="t", frame_seq=ring.seq, frame=[W, H], elements=[dict(c) for c in up]))

            async def capture():
                while True:
                    if since() >= pictures:
                        screen.drawn = [(40, 40, 700, 300)]
                    ring.push(Frame(screen.jpeg(), W, H, clock.now(), display=DISPLAY))
                    await asyncio.sleep(0.03)

            brain = Brain(
                provider=Model("", None), decider=None, ring=ring, gate=SafetyGate(), clock=clock, telemetry=None,
                executor=Executor(DryRunBackend(), clock=clock, live=False), killswitch=KillSwitch(),
                config=BrainConfig(dry_run=False, platform="macos"), printer=lambda _: None, look=look,
            )  # fmt: skip
            filming = asyncio.create_task(capture())
            try:
                async with asyncio.timeout(10):
                    await ring.wait_for(lambda f: f.seq >= 14, 5)
                    brain._screen_at_press = screen_of(await look())
                    brain._shots_at_press = ring.latest(5)
                    start = brain._last_dispatch_t = clock.now()
                    await brain._let_it_land()
                    return since()
            finally:
                filming.cancel()

        return asyncio.run(go())

    def test_the_new_page_is_enough(self):
        self.assertLess(self.left(pictures=0.1, controls=0.1), 1.0)

    def test_never_before_a_picture_shows_the_new_page(self):
        self.assertGreater(self.left(pictures=0.4, controls=0.0), 0.65)

    def test_waits_as_long_as_ever_when_the_controls_stay(self):
        self.assertGreater(self.left(pictures=0.1, controls=99), 1.15)


if __name__ == "__main__":
    unittest.main()
