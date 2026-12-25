"""The Windows panel: ask by typing or by holding Ctrl+Win, watch each step,
answer a question, stop.

This file decides what is shown and what a click or a key does. paint.py draws
it, glass.py shows it in windows of its own (plain.py when that fails).

The window never takes the keyboard from the app being worked in (except
while you type into it), and it is left out of screenshots.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from bisect import bisect_right
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ..app_notes import _while_shared
from ..config import Config
from . import look, win
from .paint import MAX_STEPS, ROW, STEP, WIDE, Painter, Stage
from .ready import missing

POLL_MS = 25
TYPING_S = 0.08  # the engine hears of what is typed this often at most
# "Do it" does not count this soon after the question appeared: a click that
# was already on its way to something else must not answer it.
SETTLE_S = 0.5
SHORT_PRESS_S = 0.35
MARGIN = 16  # from the edges of the screen
MODELS = (  # what the settings offer: spec, name, plan
    ("chatgpt:gpt-6.1-terra", "Terra", "With your ChatGPT plan"),
    ("antigravity:", "Hydrogen", "With your Google plan"),
)


def sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def reading_s(text: str) -> float:
    """Long enough to read it twice."""
    return 6 + 0.6 * len(text.split())


@dataclass(frozen=True)
class Place:
    """Where the panel stands: the corner that stays put while it grows.
    `right`: it is the right one; `up`: the lower one."""

    x: int
    y: int
    right: bool = True
    up: bool = True

    def box(self, w: int, h: int) -> tuple[int, int, int, int]:
        x, y = self.x - w if self.right else self.x, self.y - h if self.up else self.y
        return x, y, x + w, y + h


class Panel:
    """Shows the state it is given. `send(kind, **data)` tells the engine what
    the user did: ask, typing, talk, answer, stop, choose, agree, quit.

    With a Tk `root` it opens its window and draws by itself; without one the
    caller opens it and asks for each frame (tests, pictures)."""

    def __init__(
        self,
        root: Any,
        send: Callable[..., None],
        *,
        shortcut: str | Sequence[str] = "Ctrl+Win",
        now: Callable[[], float] = time.monotonic,
        place: Place | None = None,
        moved: Callable[[Place], None] = lambda place: None,
    ):
        self.root, self.send, self.now, self.moved = root, send, now, moved
        self.shortcut = tuple(shortcut.split("+") if isinstance(shortcut, str) else shortcut)
        # What the engine says.
        self.state, self.since = "starting", now()
        self.task, self.started, self.took = "", 0.0, None
        self.steps: list[dict] = []
        self.question: dict | None = None
        self.note, self.heard = "", ""
        self.levels: deque[tuple[float, float]] = deque(maxlen=64)
        self.consent: list[tuple[str, str]] | None = None
        self.setup: list[dict] = []
        self.setup_open = False
        self.settings: dict[str, Any] = {"provider": "", "fast": False, "early": True}
        # What the user does.
        self.view = "main"
        self.text = ""  # in the box
        self.has_keys = False  # the panel has the keyboard
        self.focus: str | None = None  # ... and it is on this control
        self.hover: str | None = None
        self.down: str | None = None
        self.talking = False
        self.waiting = ""  # asked for while Freefall was still starting
        self._pressed_at = 0.0
        self._grip: tuple[int, int, Place] | None = None
        self._dragging = False
        self._told, self._told_at, self._tell_at = "", float("-inf"), None
        self._replacing = False  # the running task ends because of a new request
        self._stopping = False
        self._back: dict | None = None  # what "Not now" goes back to
        self._tip, self._tip_until = "", 0.0
        self._fold_at: float | None = None
        self._stopped_at: float | None = None
        # Where it stands.
        self.window: Any = None
        self.painter: Painter | None = None
        self.stage: Stage | None = None
        self.home = place
        self.away: Place | None = None  # moved aside from where Freefall must click
        self.rect = (0, 0, 0, 0)  # on the desktop, read from other threads too
        self._reserved = (0, 0, 0, 0)
        self._dirty = True
        self._timer: Any = None  # Tk's next call of _tick, and when it comes
        self._timer_at = 0.0
        if root is not None:
            from .glass import open_window

            self.open(open_window(root, self))

    # ---------------------------------------------------------- what is shown
    @property
    def face(self) -> str:
        return "listening" if self.talking else self.state

    @property
    def running(self) -> bool:
        return bool(self.task) and self.took is None

    @property
    def resting(self) -> bool:
        """Nothing to tell: only a small pill."""
        quiet = self.face in ("idle", "starting") and not (self.task or self.note or self.text or self.setup_open)
        return quiet and self.view == "main" and self.consent is None and not self.has_keys and not self.row_hint

    @property
    def can_type(self) -> bool:
        return self.face not in ("asking", "listening") and self.consent is None and self.view == "main"

    @property
    def can_talk(self) -> bool:
        return self.state not in ("starting", "asking") and self.consent is None

    @property
    def can_close(self) -> bool:
        return not self.running and self.state in ("done", "stopped", "error")

    @property
    def typing(self) -> bool:
        return self.has_keys and self.can_type

    @property
    def up(self) -> bool:
        place = self.away or self.home
        return place is None or place.up

    @property
    def placeholder(self) -> str:
        if self.state == "starting":
            return "Almost ready, you can type already"
        return "Ask for something else" if self.running else "Ask Freefall to do something"

    @property
    def row_hint(self) -> str:
        """Said in the row instead of the state, for a moment."""
        if self._tip and self.now() < self._tip_until:
            return self._tip
        if self.hover == "talk" and self.can_talk and not self.running:
            return "Hold to talk"
        if self.hover == "box" and self.can_type and self.state not in ("idle", "starting"):
            return "Ask for something else"
        return ""

    @property
    def steps_shown(self) -> list[dict]:
        if self.state == "asking":
            return self.steps[-2:]
        if self.took is not None and self.note:  # what it says matters more now
            return self.steps[-3:] if self.state != "done" else []
        return self.steps[-MAX_STEPS:]

    @property
    def models(self) -> list[tuple[str, str, bool]]:
        now = self.settings["provider"]
        rows = [(name, plan, self._is_model(spec)) for spec, name, plan in MODELS]
        if now and not any(on for *_, on in rows):
            rows.append((now.partition(":")[2] or now, f"{now.partition(':')[0]}, from your settings file", True))
        return rows

    def _is_model(self, spec: str) -> bool:
        now = self.settings["provider"]
        return now == spec or (spec.endswith(":") and now.partition(":")[0] == spec[:-1])

    @property
    def fast_words(self) -> str:
        return "Only with your ChatGPT plan." if self.settings["fast"] is None else "Answers sooner, uses your plan faster."

    def clock(self, at: float) -> float:
        return self.took if self.took is not None else max(0.0, at - self.started)

    def level(self, at: float) -> float:
        """How loud the voice was at that time, 0 to 1, without jumps."""
        at -= 0.05  # between the last two values, not ahead of them
        i = bisect_right(self.levels, at, key=lambda pair: pair[0])
        if i == 0:
            return 0.0
        t0, v0 = self.levels[i - 1]
        if i == len(self.levels):
            return v0 * max(0.0, 1 - (at - t0) / 0.25)
        t1, v1 = self.levels[i]
        return v0 + (v1 - v0) * (at - t0) / max(0.001, t1 - t0)

    # --------------------------------------------------------- what is happening
    def handle(self, kind: str, data: dict) -> None:
        now, before = self.now(), self.face
        match kind:
            case "level":  # the wave moves by itself
                v = min(1.0, max(0.0, float(data["v"])))
                last = self.levels[-1][1] if self.levels else 0.0
                self.levels.append((now, v if v > last else last + (v - last) * 0.45))
                return
            case "aim":
                if self.window is not None:
                    self.window.aim(data["x"], data["y"])
                return
            case "state":
                self._state(data["state"], now)
            case "heard":
                if data["text"] == self.heard:
                    return
                self.heard = data["text"]
            case "task":
                self._begin(data["text"], now)
            case "step":
                self._step(data, now)
            case "ask":
                if data["text"]:
                    until = now + data["seconds"]
                    self.question = {**data, "text": data["text"].rstrip("?") + "?", "reason": sentence(data.get("reason") or "")}
                    self.question |= {"asked": now, "left": lambda at: max(0.0, until - at)}
                    self.state, self.focus, self.view = "asking", None, "main"
                else:
                    self.question = None
                    if self.state == "asking":
                        self.state = "working"
            case "ended":
                self._ended(data, now)
            case "notice":
                self.note = sentence(data["text"])
                if not self.running and self.state != "error":
                    self._fold_at = now + 6 + reading_s(self.note)
            case "consent":
                self.consent = data.get("points") or [("info", data["text"])]
                self._back, self.view = data.get("back"), "main"
            case "setup":
                self.setup = data["items"]
                missing = any(not item["ok"] for item in self.setup)
                self.setup_open = missing or self.setup_open
                if self.setup_open and not missing:
                    self._fold_at = now + 6
            case "settings":
                self.settings |= data
        if self.face != before:
            self.since = now
        self.changed()

    def _state(self, state: str, now: float) -> None:
        before, self.state = self.state, state
        if state == "listening":
            self.note = "" if not self.running else self.note
        elif state == "idle":
            if before == "starting" and self.waiting:
                self.text, self.waiting = self.waiting, ""
                self.ask()
            elif before in ("listening", "thinking") and not self.running:
                self.fold()
                self._say("I did not catch that", now)

    def _begin(self, text: str, now: float) -> None:
        self.task, self.steps, self.note, self.took, self.started = text, [], "", None, now
        self.state, self.heard = "thinking", ""
        self.question = self._fold_at = self._stopped_at = None
        self.setup_open = self._replacing = self._stopping = False

    def _step(self, data: dict, now: float) -> None:
        known = next((s for s in self.steps if s["id"] == data["id"]), None)
        if known is None:
            self.steps.append({"at": now, "took": None, "ended": now, **data})
        elif known["state"] == "now":
            known |= {"state": data["state"], "took": now - known["at"], "ended": now}
        if self.state != "asking" and (known is None or self.state != "checking"):
            self.state = "working"

    def _ended(self, data: dict, now: float) -> None:
        self.question = None
        if self._replacing:  # the next request is on its way already
            return
        good, text = data["status"] in ("done", "asked"), data["text"].strip()
        for step in self.steps:
            if step["state"] == "now":
                step |= {"state": "done" if good else "failed", "took": now - step["at"], "ended": now}
        self.took = data["seconds"]
        self.note = "" if text.casefold().rstrip(".") in ("stopped", "done", "error") else sentence(text)
        self.state = "done" if good else "stopped" if data["status"] == "stopped" else "error"
        self._fold_at = None if self.state == "error" else now + (10 + reading_s(self.note) if self.note else 5)
        if self.state == "stopped" and not self._stopping:
            # A spoken request may have replaced it: then the next one is told
            # in a moment, and "Stopped" would only flash up.
            self._stopped_at, self.state, self.took = now + 0.15, "thinking", None
            self._stopped = (data["seconds"], self.since)
        self._stopping = False

    def fold(self) -> None:
        """Back to the small pill."""
        self.task, self.steps, self.note, self.took, self.heard = "", [], "", None, ""
        self.setup_open, self._fold_at = False, None
        if self.state not in ("starting", "listening"):
            self.state = "idle"
        self.away = None
        self.changed()

    def _say(self, tip: str, now: float, seconds: float = 2.6) -> None:
        self._tip, self._tip_until = tip, now + seconds

    # ------------------------------------------------------------- what was done
    def do(self, name: str) -> None:
        """A control was used, with the mouse or the keyboard."""
        kind, _, which = name.partition(":")
        match kind:
            case "box":
                self.take_keyboard()
            case "talk":
                self.talk(True)
            case "send":
                self.ask()
            case "stop":
                self._stopping = True
                self.send("stop")
            case "yes" | "no" if self.question is not None:
                if kind == "yes" and self.now() - self.question["asked"] < SETTLE_S:
                    return
                self.question, self.state, self.since = None, "working", self.now()
                self.send("answer", yes=kind == "yes")
            case "settings" if self.consent is None and self.question is None:
                self.view = "settings"
            case "close":
                self.view = "main"
            case "dismiss":
                self.fold()
            case "model":
                if int(which) < len(MODELS):
                    self.choose(provider=MODELS[int(which)][0])
            case "fast" | "early":
                self.choose(**{kind: not self.settings[kind]})
            case "agree":
                self.consent = self._back = None
                self.send("agree")
            case "quit" if self._back is not None:
                back, self.consent, self._back = self._back, None, None
                self.choose(**back)
            case "quit":
                self.send("quit")
        self.changed()

    def choose(self, **new: Any) -> None:
        if any(self.settings[k] != v for k, v in new.items()):
            self.settings |= new
            self.send("choose", **new)

    def talk(self, on: bool) -> None:
        if on == self.talking or (on and not self.can_talk):
            return
        now = self.now()
        self.talking, self.since = on, now
        if on:
            self._pressed_at, self.heard, self.view, self._tip = now, "", "main", ""
            self.levels.clear()
            if not self.running:  # the words take the place of the last answer
                self.task, self.steps, self.note, self.setup_open, self._fold_at = "", [], "", False, None
        elif now - self._pressed_at < SHORT_PRESS_S:
            self._say("Hold it while you talk", now)
        self.send("talk", on=on)
        self.changed()

    def ask(self) -> None:
        text = self.text.strip()
        if not text or not self.can_type:
            return
        if self.state == "starting":
            self.waiting = text
            self._say("It starts as soon as Freefall is ready", self.now(), 30)
            self.leave()
            return
        # No "typing" of nothing after this: the request was sent off, not given up.
        self._told, self._tell_at = "", None
        replacing = self.running
        self.leave(forget=False)
        self._begin(text, self.now())
        self._replacing, self.since = replacing, self.now()
        self.send("ask", text=text)
        self.changed()

    def typed(self, text: str) -> None:
        """What is in the box now."""
        if text == self.text:
            return
        shows = bool(text) != bool(self.text)
        self.text = text
        self._tell_typing()
        if shows or not self.typing:
            self.changed()

    def _tell_typing(self) -> None:
        now = self.now()
        if self.text == self._told:
            self._tell_at = None
        elif not self.text or now - self._told_at >= TYPING_S:
            self._told, self._told_at, self._tell_at = self.text, now, None
            self.send("typing", text=self.text)
        else:
            self._tell_at = self._told_at + TYPING_S
            self._wake(self._tell_at)

    # -------------------------------------------------------------- the keyboard
    def take_keyboard(self) -> None:
        if self.can_type:
            self.has_keys, self.focus = True, "box"
            self.changed()
            if self.window is not None:
                self.window.take_keyboard()

    def leave(self, forget: bool = True) -> None:
        """Give the keyboard back to the app it came from: what is asked for
        happens there."""
        had, self.has_keys, self.focus = self.has_keys, False, None
        self.text = ""
        if forget:
            self._tell_typing()
        if self.window is not None:
            self.window.empty_box()
            if had:
                self.window.give_keyboard_back()
        self.changed()

    def lost_keyboard(self) -> None:
        """The user went to another window; what they typed stays."""
        self.has_keys, self.focus = False, None
        self.changed()

    def stops(self) -> list[str]:
        """The controls the Tab key goes through."""
        hits = self.stage.scene.hits if self.stage and self.stage.scene else []
        return [h.name for h in sorted(hits, key=lambda h: (h.name != "box", h.box[1] // 8, h.box[0]))]

    def key(self, name: str, shift: bool = False) -> bool:
        """A key while the panel has the keyboard; True when it was used."""
        stops = self.stops()
        if name in ("tab", "down", "up") and stops:
            if name != "tab" and (self.focus == "box" or self.view != "settings"):
                return False
            back = shift or name == "up"
            at = stops.index(self.focus) if self.focus in stops else (0 if back else -1)
            self.focus = stops[(at + (-1 if back else 1)) % len(stops)]
        elif name == "escape":
            if self.question is not None:
                self.do("no")
            elif self.view == "settings":
                self.do("close")
            elif self.consent is None:
                self.leave()
        elif name == "return" and self.focus == "box":
            self.ask()
        elif name in ("return", "space") and self.focus not in (None, "box"):
            if self.focus == "talk":  # held like the mouse button
                self.talk(True)
            else:
                self.do(self.focus)  # type: ignore[arg-type]
        else:
            return False
        self.changed()
        return True

    def key_up(self, name: str) -> None:
        if name in ("return", "space") and self.focus == "talk":
            self.talk(False)

    # ----------------------------------------------------------------- the mouse
    def _at(self, x: int, y: int) -> str | None:
        """The control at this place of the desktop."""
        if self.stage is None or self.stage.scene is None:
            return None
        px, py = self.stage.inside(x - self.rect[0], y - self.rect[1])
        for hit in reversed(self.stage.scene.hits):
            if hit.box[0] <= px < hit.box[2] and hit.box[1] <= py < hit.box[3]:
                return hit.name
        return None

    def cursor(self) -> str:
        hits = self.stage.scene.hits if self.stage and self.stage.scene else []
        return next((h.cursor for h in hits if h.name == self.hover), "arrow")

    def point(self, x: int, y: int) -> None:
        """The pointer is here now."""
        if self._grip is not None:
            gx, gy, place = self._grip
            if self._dragging or max(abs(x - gx), abs(y - gy)) > round(4 * self.scale):
                if self.down not in (None, "box"):
                    return  # a button is not a handle
                self._dragging = True
                self.home, self.away = replace(place, x=place.x + x - gx, y=place.y + y - gy), None
                self._place([])
            return
        name = self._at(x, y)
        if name != self.hover:
            self.hover = name
            self.changed()
        if self._fold_at is not None:  # not while it is being looked at
            self._fold_at = max(self._fold_at, self.now() + 3)

    def left(self) -> None:
        if self.hover is not None:
            self.hover = None
            self.changed()

    def press(self, x: int, y: int) -> None:
        self.down = self._at(x, y)
        self._grip = (x, y, self.away or self.home or Place(self.rect[2], self.rect[3]))
        if self.down in ("talk", "stop"):  # these must not wait for the button to go up
            self.do(self.down)
        self.changed()

    def release(self, x: int, y: int) -> None:
        down, self.down, self._grip = self.down, None, None
        if self._dragging:
            self._dragging = False
            self._settle()
        elif down == "talk":
            self.talk(False)
        elif down not in (None, "stop") and self._at(x, y) == down:
            self.do(down)
        self.changed()

    # ----------------------------------------------------------- where it stands
    @property
    def scale(self) -> float:
        return self.painter.scale if self.painter else 1.0

    def open(self, window: Any) -> None:
        """Show it in this window; again when the scaling or Windows' colours change."""
        self.window = window
        self.painter = Painter(window.scale, look.DARK if window.dark else look.LIGHT, window.calm)
        self.stage = Stage(self.painter)
        work, gap = window.work(self.home and (self.home.x, self.home.y)), round(MARGIN * window.scale)
        if self.home is None:
            self.home = Place(work[2] - gap, work[3] - gap)
        else:
            self._keep_inside(work)
        window.opened()
        self.changed()

    def _keep_inside(self, work: tuple[int, int, int, int]) -> None:
        assert self.home is not None
        gap = round(8 * self.scale)
        wide, tall = round(WIDE * self.scale), round(ROW * self.scale)
        x0, y0 = work[0] + gap + (wide if self.home.right else 0), work[1] + gap + (tall if self.home.up else 0)
        x1, y1 = work[2] - gap - (0 if self.home.right else wide), work[3] - gap - (0 if self.home.up else tall)
        self.home = replace(self.home, x=max(x0, min(self.home.x, x1)), y=max(y0, min(self.home.y, y1)))

    def _settle(self) -> None:
        """Let go after dragging: it grows towards the middle of the screen
        from where it is now, and it stays there from now on."""
        x0, y0, x1, y1 = self.rect
        work = self.window.work(((x0 + x1) // 2, (y0 + y1) // 2))
        row = round(ROW * self.scale)
        middle = y1 - row / 2 if self.up else y0 + row / 2
        right, up = x0 + x1 > work[0] + work[2], middle > (work[1] + work[3]) / 2
        base = (y1 if up else y1 - row) if self.up else (y0 + row if up else y0)
        self.home = Place(x1 if right else x0, base, right, up)
        self._keep_inside(work)
        self.moved(self.home)

    def covers(self, x: float, y: float, margin: int = 6) -> bool:
        """Whether this point of the desktop is under the panel. Safe to call
        from any thread. With a margin, the room it may need next counts too:
        it must not grow over a point that is about to be clicked."""
        x0, y0, x1, y1 = self._reserved if margin else self.rect
        return x0 - margin <= x < x1 + margin and y0 - margin <= y < y1 + margin

    def make_room(self, x: float, y: float) -> None:
        """Move aside at once, to the other side of the screen."""
        if not self.covers(x, y) or self.window is None:
            return
        here = self.away or self.home
        assert here is not None
        work, gap = self.window.work((here.x, here.y)), round(MARGIN * self.scale)
        sides = {True: work[2] - gap, False: work[0] + gap}
        ends = {True: work[3] - gap, False: work[1] + gap}
        for right, up in ((not here.right, here.up), (here.right, not here.up), (not here.right, not here.up)):
            self.away = Place(sides[right], here.y if up == here.up else ends[up], right, up)
            self._reserve()
            if not self.covers(x, y):
                break
        self._place([])
        self.changed()

    def _reserve(self) -> None:
        place = self.away or self.home
        if place is None or self.stage is None:
            return
        w, h = self.stage.size
        if self.running:
            w, h = max(w, round(WIDE * self.scale)), max(h, self.stage.target[1]) + round(2 * STEP * self.scale)
        self._reserved = place.box(w, h)

    def _place(self, changed: list | None) -> None:
        """Bring the window in line with what is drawn."""
        place = self.away or self.home
        if self.window is None or self.stage is None or place is None:
            return
        box = place.box(*self.stage.size)
        if box != self.rect or changed is None:
            self.rect = box
            self.window.show(self.stage, box[0], box[1], redraw=changed is None)
        if changed:
            self.window.patch(self.stage, changed)
        self._reserve()

    # ----------------------------------------------------------------- the frames
    def changed(self) -> None:
        self._dirty = True
        self._wake(self.now())

    def _wake(self, at: float) -> None:
        """Come back at this time to draw. While nothing changes, nobody asks."""
        if self.root is None or self.stage is None:
            return
        if self._timer is not None:
            if self._timer_at <= at:
                return
            self.root.after_cancel(self._timer)
        self._timer_at = at
        self._timer = self.root.after(max(1, round((at - self.now()) * 1000)), self._tick)

    def _tick(self) -> None:
        self._timer = None
        due = self.frame()
        if due is not None:
            self._wake(due)

    def frame(self, now: float | None = None) -> float | None:
        """Draw what changed. Returns when to come again; None: when something
        happens, not before."""
        now = self.now() if now is None else now
        assert self.painter is not None and self.stage is not None
        again = self._timers(now)
        if self._dirty:
            self._dirty = False
            scene = self.painter.paint(self, now)
            self.stage.show(scene, now, self.up)
            names = {hit.name for hit in scene.hits}
            if self.has_keys and self.focus not in names:
                self.focus = "box" if "box" in names else None
        changed, due = self.stage.frame(now)
        if changed is None or changed:
            self._place(changed)
        self._follow_box()
        times = [t for t in (again, due) if t is not None]
        return min(times) if times else None

    def _follow_box(self) -> None:
        """Windows' own text box lies on the drawn one while it is used."""
        if self.window is None or self.stage is None or self.stage.scene is None:
            return
        box = self.stage.scene.box if self.typing else None
        if box is None:
            return self.window.place_box(None, False)
        place = self.away or self.home
        assert place is not None
        x, y, *_ = place.box(*self.stage.target)
        self.window.place_box((x + box[0], y + box[1], x + box[2], y + box[3]), self.stage.wide)

    def _timers(self, now: float) -> float | None:
        if self._tell_at is not None and now >= self._tell_at:
            self._tell_typing()
        if self._tip and now >= self._tip_until:
            self._tip = ""
            self.changed()
        if self._stopped_at is not None and now >= self._stopped_at:
            self._stopped_at, self.state = None, "stopped"
            self.took, self.since = self._stopped[0], now
            self.changed()
        if self._fold_at is not None and now >= self._fold_at and self._stopped_at is None:
            if self.has_keys or self.hover is not None or self.text or self.talking:
                self._fold_at = now + 2
            else:
                self.fold()
        times = [self._tell_at, self._tip_until if self._tip else None, self._stopped_at, self._fold_at]
        return min((t for t in times if t is not None), default=None)


# --------------------------------------------------------------------- the app
def consent_points(cfg: Config) -> list[tuple[str, str]]:
    """Who gets what, in plain words, each with its sign; asked again when the
    answer changes."""
    from ..audio.stt import voice_stays_local
    from ..config import split_spec

    vendor = split_spec(cfg.provider)[0]
    who = {
        "chatgpt": "OpenAI, on your ChatGPT plan",
        "codex": "OpenAI, on your ChatGPT plan",
        "antigravity": "Google, through your own Antigravity",
    }.get(vendor, vendor)
    points = [("screen", f"While a task runs, pictures of your whole screen and the names of the buttons on it go to {who}.")]
    try:
        local = voice_stays_local(cfg)
        points.append(("mic", "Your voice stays on this computer." if local else f"Your voice goes to {split_spec(cfg.stt)[0]}."))
    except Exception:
        pass
    if cfg.guess_first:
        points.append(("bolt", "Your words so far and a picture of the screen go too, before you finish, so it can start sooner."))
    return [
        *points,
        ("hand", "Freefall moves your mouse and types for you, and asks before it sends, deletes, buys or signs in."),
        ("shield", "Press Esc twice to stop it at any time. Moving your mouse or typing pauses it."),
    ]


def consent_text(cfg: Config) -> str:
    return " ".join(words for _, words in consent_points(cfg))


def settings_of(cfg: Config) -> dict[str, Any]:
    """What the panel's settings show. Fast mode: None where the plan has none."""
    chatgpt = cfg.provider.partition(":")[0] in ("chatgpt", "codex")
    return {"provider": cfg.provider, "fast": cfg.codex_speed == "fast" if chatgpt else None, "early": cfg.guess_first}


def with_settings(cfg: Config, new: dict[str, Any]) -> Config:
    names = {
        "provider": lambda v: {"provider": v},
        "fast": lambda v: {"codex_speed": "fast" if v else "standard"},
        "early": lambda v: {"guess_first": bool(v)},
    }
    return replace(cfg, **{field: v for k, value in new.items() for field, v in names[k](value).items()})


def kept(cfg: Config, **new: Any) -> dict[str, Any]:
    """What the panel remembers between starts; `new` is added to it."""
    path = Path(cfg.data_dir).expanduser() / "panel.json"
    try:
        have = json.loads(path.read_text(encoding="utf-8"))
        have = have if isinstance(have, dict) else {}
    except (OSError, ValueError):
        have = {}
    if new:
        have |= new
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(have), encoding="utf-8")
            _while_shared(lambda: tmp.replace(path))
        except OSError:
            pass  # asked again next time
    return have


def agreed(cfg: Config, text: str, now: bool = False) -> bool:
    return (kept(cfg, agreed_to=text) if now else kept(cfg)).get("agreed_to") == text


def as_chosen(cfg: Config) -> Config:
    """The settings file, with what was chosen in the panel since. A file that
    was changed after that counts again."""
    have = kept(cfg)
    chosen, over = have.get("settings"), have.get("over")
    if not isinstance(chosen, dict) or over != settings_of(cfg):
        return cfg
    try:
        return with_settings(cfg, {k: v for k, v in chosen.items() if k in ("provider", "fast", "early") and v is not None})
    except (TypeError, ValueError):
        return cfg


class App:
    """The panel on the main thread, the engine on its own."""

    file_cfg: Config | None = None  # the settings file, before what was chosen here

    def __init__(self, cfg: Config, *, live: bool = True, parts=None):
        import tkinter as tk

        from .._win32 import ensure_dpi_aware

        ensure_dpi_aware()
        self.file_cfg, cfg = cfg, as_chosen(cfg)
        self.cfg, self.live, self.parts = cfg, live, parts
        self.inbox: queue.SimpleQueue = queue.SimpleQueue()
        self.engine = self.talk = None
        self.loop = asyncio.new_event_loop()
        self.closed = threading.Event()
        self.root = tk.Tk()
        self.root.withdraw()  # the panel has windows of its own
        self.root.title("Freefall")
        self.panel = Panel(self.root, self.user)
        self.panel.handle("settings", settings_of(cfg))
        self.keys = False
        self.wanted: Config | None = None  # chosen, but waits for the user to agree
        if agreed(cfg, consent_text(cfg)) or not live:
            self.begin()
        else:
            self.ask_consent(cfg)
        self.root.after(POLL_MS, self.poll)

    def tell(self, kind: str, **data) -> None:
        self.inbox.put((kind, data))

    def ask_consent(self, cfg: Config, back: dict | None = None) -> None:
        points = consent_points(cfg)
        self.panel.handle("consent", {"text": consent_text(cfg), "points": points, "back": back})

    def begin(self) -> None:
        threading.Thread(target=self._work, name="freefall-engine", daemon=True).start()

    def _work(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(self._start())
        self.loop.run_forever()

    async def _start(self) -> None:
        from ..redact import error_text
        from .engine import Engine, windows_parts
        from .talk import Talk

        try:
            parts = self.parts or await asyncio.to_thread(windows_parts, self.cfg, live=self.live)
            engine = Engine(self.cfg, parts, self.tell, live=self.live)
            engine.make_room = self._make_room
            engine.on_panel = self._pointer_on_panel
            await engine.start()
            self.engine, self.talk = engine, Talk(engine, self.cfg)
            items = await asyncio.to_thread(missing, self.cfg)
            if not all(item["ok"] for item in items):
                self.tell("setup", items=items)
            await self.talk.warm()
        except Exception as exc:
            self.tell("state", state="error")
            self.tell("notice", text=error_text(exc, limit=300))

    def _make_room(self, x: float, y: float) -> None:
        """From a worker thread: wait until the panel has moved."""
        if not self.panel.covers(x, y):
            return
        moved = threading.Event()
        self.inbox.put(("make_room", {"x": x, "y": y, "moved": moved}))
        moved.wait(0.5)

    def _pointer_on_panel(self) -> bool:
        try:
            return self.parts is None and win.WIN and self.panel.covers(*self.engine.parts.pointer(), margin=0)
        except Exception:
            return False

    def user(self, kind: str, **data) -> None:
        """What the user did in the panel."""
        if kind == "agree":
            cfg, self.wanted = self.wanted or self.cfg, None
            agreed(cfg, consent_text(cfg), now=True)
            return self.use(cfg) if cfg is not self.cfg else self.begin()
        if kind == "quit":
            return self.quit()
        if kind == "choose":
            return self.choose(**data)
        if self.engine is None:
            if kind == "ask":
                self.tell("ended", status="error", text="Freefall did not start. Quit it and open it again.", seconds=0.0)
            return None
        call = self.loop.call_soon_threadsafe
        if kind == "ask":
            asyncio.run_coroutine_threadsafe(self.engine.ask(data["text"]), self.loop)
        elif kind == "typing":
            if data["text"]:
                call(self.engine.hear, data["text"])
            else:
                call(self.engine.forget_guess)
        elif kind == "stop":
            call(self.engine.stop, "stopped")
        elif kind == "answer":
            call(self.engine.answer, data["yes"])
        elif kind == "talk" and self.talk is not None:
            if data["on"]:
                call(self.talk.press)
            else:
                asyncio.run_coroutine_threadsafe(self.talk.release(), self.loop)
        return None

    def choose(self, **new: Any) -> None:
        """A setting was changed in the panel."""
        cfg = with_settings(self.cfg, new)
        if consent_text(cfg) == consent_text(self.cfg) or agreed(cfg, consent_text(cfg)):
            self.wanted = None
            return self.use(cfg)
        if new.keys() == {"early"}:  # the switch itself says what is sent
            agreed(cfg, consent_text(cfg), now=True)
            return self.use(cfg)
        # Somebody else gets the pictures now: nothing changes before the user agrees.
        self.wanted = cfg
        return self.ask_consent(cfg, back={k: settings_of(self.cfg)[k] for k in new})

    def use(self, cfg: Config) -> None:
        """Work with these settings from now on. An engine that can change
        them while it runs has a method `use(cfg)`, called on its own thread."""
        use = getattr(self.engine, "use", None)
        if self.engine is not None and use is None:
            self.panel.handle("settings", settings_of(self.cfg))  # the switch goes back: nothing changed
            return self.tell("notice", text="This can only be changed in the settings file for now.")
        self.cfg = cfg
        kept(cfg, settings=settings_of(cfg), over=settings_of(self.file_cfg or cfg))
        self.panel.handle("settings", settings_of(cfg))
        if use is not None:
            self.loop.call_soon_threadsafe(use, cfg)

    def poll(self) -> None:
        # First: an event that fails must not end the loop.
        self.root.after(POLL_MS, self.poll)
        held = win.talk_keys_held()
        if held != self.keys:
            self.keys = held
            self.panel.talk(held)
        try:
            while True:
                kind, data = self.inbox.get_nowait()
                if kind == "make_room":
                    self.panel.make_room(data["x"], data["y"])
                    data["moved"].set()
                else:
                    self.panel.handle(kind, data)
        except queue.Empty:
            pass

    def quit(self) -> None:
        if self.engine is not None:
            done = asyncio.run_coroutine_threadsafe(self.engine.close(), self.loop)
            try:
                done.result(timeout=4)
            except Exception:
                pass
        self.panel.window.close()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()
