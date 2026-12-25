"""Draws what the panel shows (panel.py decides what that is).

The panel is one row with the Drop, the text box and a button, and whatever
there is to tell unfolds away from it. The row stays where it is while the rest
grows, so Stop is never pulled away from under the pointer. The Drop's round
window sits in the panel's corner with the same middle as the corner itself.

A Scene is one state, laid out and drawn once: a picture of what stands still,
the places that can be clicked, and the few parts that move. Only those are
drawn again from frame to frame.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image

from . import look
from .look import RGB, Theme, Type, mix


@lru_cache(64)
def _scale_lut(strong: float) -> tuple[int, ...]:
    return tuple(round(i * strong) for i in range(256))


@lru_cache(256)
def _scaled_ring(d: int, thick: float, strong: float) -> Image.Image:
    return look.ring(d, thick).point(_scale_lut(strong))

# Sizes at 100 %.
WIDE, ROW = 380, 52
ROUND, GAP, BADGE = 26, 9, 34  # the badge is round and GAP from the edge: 26 = 9 + 34 / 2
PAD = 20
LEFT = GAP + BADGE + 11  # where the row's words begin
STEP, MAX_STEPS = 28, 6
SMALL, TEXT, LARGE, TITLE = 12, 14, 16, 20
FRAME = 1 / 60

Box = tuple[int, int, int, int]

# What each state is called, and the colour of its Drop.
FACES: dict[str, tuple[str, str]] = {
    "starting": ("Starting", "grey"),
    "idle": ("Ask Freefall", "orange"),
    "listening": ("Listening", "orange"),
    "thinking": ("Thinking", "orange"),
    "working": ("Working", "orange"),
    "asking": ("Waiting for you", "amber"),
    "checking": ("Done", "green"),
    "done": ("Done", "green"),
    "stopped": ("Stopped", "grey"),
    "error": ("Something went wrong", "red"),
}
SIGN = {"asking": "pause", "checking": "check", "done": "check", "stopped": "stop", "error": "bang"}


@dataclass
class Hit:
    """A place that does something when it is clicked."""

    name: str
    box: Box
    label: str  # what a screen reader says
    cursor: str = "hand"


@dataclass
class Part:
    """Something that moves: drawn over a copy of what stands still there."""

    box: Box
    draw: Callable[[Image.Image, float], None]
    every: float = FRAME  # seconds from one frame to the next
    until: float = math.inf  # it stands still from then on


@dataclass
class Scene:
    picture: Image.Image
    body: int  # how tall the part next to the row is
    split: int  # left of this keeps to the left edge, the rest to the right
    hits: list[Hit]
    parts: list[Part]
    box: Box | None  # where the real text box goes
    edge: tuple[RGB, float]
    words: list[tuple[str, Box, RGB]] = field(default_factory=list)  # for the contrast test


def clock(seconds: float) -> str:
    if seconds < 9.95:
        return f"{seconds:.1f} s"
    if seconds < 59.5:
        return f"{seconds:.0f} s"
    return f"{round(seconds) // 60} min {round(seconds) % 60} s"


def ease(u: float) -> float:
    """Fast at first, then settling."""
    return 1 - (1 - min(1.0, max(0.0, u))) ** 3


class Painter:
    def __init__(self, scale: float, theme: Theme, calm: bool = False, faces: tuple[str, str] | None = None):
        self.scale, self.theme, self.calm = scale, theme, calm
        self.type = Type(scale, theme.dark, faces)
        self.page: Image.Image | None = None  # None: only measuring
        self.scene: Scene | None = None

    def p(self, v: float) -> int:
        return round(v * self.scale)

    # ------------------------------------------------------------- the pencils
    def _fill(self, box: Box, r: float, color: RGB, on: Image.Image | None = None) -> None:
        page = on or self.page
        x0, y0, x1, y1 = box
        if page is not None and x1 > x0 and y1 > y0:
            page.paste(color, (x0, y0), look.pill(x1 - x0, y1 - y0, r))

    def _line(self, box: Box, r: float, color: RGB, thick: float = 1) -> None:
        x0, y0, x1, y1 = box
        if self.page is not None:
            self.page.paste(color, (x0, y0), look.outline(x1 - x0, y1 - y0, r, max(1.0, thick * self.scale)))

    def _write(
        self,
        x: float,
        middle: float,
        text: str,
        size: float,
        color: RGB,
        bold=False,
        right=False,
        on: Image.Image | None = None,
    ) -> float:
        """One line around the height `middle`; returns how wide it is."""
        width = self.type.width(text, size, bold)
        page = on or self.page
        if page is None or not text:
            return width
        made = self.type.mask(text, size, bold)
        if made is not None:
            mask, dx, dy = made
            x0 = round(x - width if right else x) + dx
            y0 = round(middle + 0.355 * self.type.px(size)) + dy
            page.paste(color, (x0, y0), mask)
            if on is None and self.scene is not None:
                self.scene.words.append((text, (x0, y0, x0 + mask.width, y0 + mask.height), color))
        return width

    def _lines(self, x: float, y: float, lines: list[str], size: float, color: RGB, pitch: float, bold=False) -> float:
        """Lines under each other from the height `y`; returns where they end."""
        for line in lines:
            self._write(x, y + self.p(pitch) / 2, line, size, color, bold)
            y += self.p(pitch)
        return y

    def _sign(self, cx: float, cy: float, name: str, size: float, color: RGB, width: float = 2.0, on=None) -> None:
        page = on or self.page
        if page is not None:
            mask = look.sign(name, self.p(size), width)
            page.paste(color, (round(cx - mask.width / 2), round(cy - mask.height / 2)), mask)

    def _part(self, box: Box, draw, every: float = FRAME, until: float = math.inf) -> None:
        if self.scene is not None:
            self.scene.parts.append(Part(box, draw, every, until))

    def _hit(self, name: str, box: Box, label: str, cursor: str = "hand") -> None:
        if self.scene is not None:
            self.scene.hits.append(Hit(name, box, label, cursor))

    # ---------------------------------------------------------------- controls
    def _hot(self, name: str) -> bool:
        return self.m.hover == name or self.m.down == name

    def _ring(self, name: str, box: Box, r: float) -> None:
        """Where the keyboard is."""
        if self.m.focus == name:
            off = self.p(3)
            wide = (box[0] - off, box[1] - off, box[2] + off, box[3] + off)
            self._line(wide, r + off, self.theme.ink, 2)

    def _button(
        self, right: float, middle: float, name: str, label: str, main=False, sign="", tall: float = BADGE
    ) -> float:
        """A round-ended button whose right end is at `right`; returns its left end."""
        t, p = self.theme, self.p
        words = self.type.width(label, TEXT, True)
        wide = words + p(30) + (p(18) if sign else 0)
        x1, h = round(right), p(tall)
        x0, y0 = round(x1 - wide), round(middle - h / 2)
        hot = self._hot(name)
        color = (t.button_hot if hot else t.button) if main else (t.raised_hot if hot else t.raised)
        self._fill((x0, y0, x1, y0 + h), h / 2, color)
        x = x0 + p(15)
        if sign:
            self._sign(x + p(5), middle, sign, 14, t.red if sign == "stop" else t.ink)
            x += p(18)
        self._write(x, middle, label, TEXT, t.on_button if main else t.ink, True)
        self._ring(name, (x0, y0, x1, y0 + h), h / 2)
        self._hit(name, (x0, y0, x1, y0 + h), label)
        return x0

    def _round(
        self,
        right: float,
        middle: float,
        name: str,
        label: str,
        sign: str,
        main=False,
        quiet=False,
        size: float = BADGE,
    ) -> float:
        """A round button with a sign in it."""
        t, d = self.theme, self.p(size)
        x1 = round(right)
        x0, y0 = x1 - d, round(middle - d / 2)
        hot = self._hot(name)
        if main:
            self._fill((x0, y0, x1, y0 + d), d / 2, t.button_hot if hot else t.button)
        elif hot or not quiet:
            self._fill((x0, y0, x1, y0 + d), d / 2, t.raised_hot if hot else t.raised)
        color = t.on_button if main else t.red if sign == "stop" else t.ink if hot else t.ink2
        self._sign(
            x0 + d / 2, y0 + d / 2, sign, size * 0.53 if sign != "stop" else size * 0.4, color, 2.3 if main else 1.8
        )
        self._ring(name, (x0, y0, x1, y0 + d), d / 2)
        self._hit(name, (x0, y0, x1, y0 + d), label)
        return x0

    def _keys(self, right: float, middle: float, names: tuple[str, ...]) -> float:
        t, p, x1, h = self.theme, self.p, round(right), self.p(22)
        for name in reversed(names):
            x0, y0 = round(x1 - self.type.width(name, SMALL) - p(14)), round(middle - h / 2)
            self._fill((x0, y0, x1, y0 + h), p(6), mix(t.raised, (0, 0, 0), 0.35 if t.dark else 0.12))
            self._fill((x0, y0, x1, y0 + h - max(1, p(1))), p(6), t.raised)
            self._write(x0 + p(7), middle - p(0.5), name, SMALL, t.ink2)
            x1 = x0 - p(4)
        return x1

    # ------------------------------------------------------------------ a scene
    def paint(self, m, now: float) -> Scene:
        """`m` is the Panel: what it says is drawn, nothing is decided here."""
        self.m, self.now, self.page, self.scene = m, now, None, None
        t, p = self.theme, self.p
        wide = self._rest() if m.resting else p(WIDE)
        body = round(self._body(0, wide))
        row = 0 if m.consent is not None else p(ROW)
        edge = (t.amber, 0.55) if m.face == "asking" else t.edge
        self.page = Image.new("RGB", (wide, body + row), t.surface)
        self.scene = Scene(self.page, body, wide, [], [], None, edge)
        if row:
            self._aura(p(GAP + BADGE / 2), (body if m.up else 0) + p(ROW / 2))
        self._body(0 if m.up else row, wide)
        if row:
            self._row(body if m.up else 0, wide)
        scene, self.scene, self.page = self.scene, None, None
        return scene

    def _aura(self, x: int, y: int) -> None:
        """A little of the state's colour around the Drop."""
        shade = FACES[self.m.face][1]
        if self.page is None or shade == "grey" or self.m.view != "main":
            return
        d = self.p(250)
        strong = 0.13 if self.theme.dark else 0.10
        mask = look.glow(d).point(_scale_lut(strong))
        self.page.paste(look.SHADES[shade][1], (x - d // 2, y - d // 2), mask)

    def _rest(self) -> int:
        """How wide the panel is with nothing to tell."""
        keys = sum(self.type.width(k, SMALL) + self.p(18) for k in self.m.shortcut) + self.p(12) if self.m.can_talk else self.p(8)
        name = FACES[self.m.face][0]
        return round(self.p(LEFT) + self.type.width(name, TEXT, self.m.face != "idle") + self.p(16) + keys)

    # ------------------------------------------------------------------ the row
    def _row(self, y: int, wide: int) -> None:
        m, t, p, now = self.m, self.theme, self.p, self.now
        middle, right = y + p(ROW) / 2, wide - p(GAP)
        self._badge(y)
        if m.view == "settings":
            right = self._button(right, middle, "close", "Close")
            if m.running:
                self._round(right - p(6), middle, "stop", "Stop", "stop")
            self._write(p(LEFT), middle, "Settings", TEXT, t.ink, True)
        elif m.face == "listening":
            words = "Let go to send"
            right = self._round(right, middle, "stop", "Stop", "stop") - p(8) if m.running else right - p(8)
            right -= self._write(right, middle, words, SMALL, t.ink2, right=True) + p(14)
            self._wave((p(LEFT + 2), y, round(right), y + p(ROW)))
        elif m.can_type and (m.typing or m.text):
            if m.running:
                right = self._round(right, middle, "stop", "Stop", "stop") - p(5)
            if m.text:
                right = self._round(right, middle, "send", "Send", "send", main=True)
            elif not m.running:
                right = self._round(right, middle, "settings", "Settings", "gear", quiet=True)
            self._field(
                (p(GAP + BADGE + 5), round(middle - p(BADGE) / 2), round(right - p(6)), round(middle + p(BADGE) / 2))
            )
        else:
            if m.resting and m.can_talk:
                right = self._keys(wide - p(14), middle, m.shortcut)
            elif m.running and m.face == "checking":
                right = self._round(right, middle, "stop", "Stop", "stop")
            elif m.running:
                right = self._button(right, middle, "stop", "Stop", sign="stop")
            elif m.face != "starting":
                right = self._round(right, middle, "settings", "Settings", "gear", quiet=True)
            self._status(middle, right - p(8), now)
        if self.scene is not None:
            self.scene.split = round(right) - p(4)

    def _status(self, middle: float, right: float, now: float) -> None:
        """What the Drop shows, in words; also the way into the text box."""
        m, t, p = self.m, self.theme, self.p
        x = p(LEFT)
        if m.can_type:
            self._hit(
                "box",
                (p(GAP + BADGE + 2), round(middle - p(BADGE) / 2), round(right), round(middle + p(BADGE) / 2)),
                "Ask Freefall",
                "text",
            )
        hint = m.row_hint
        if hint:
            self._write(x, middle, self.type.cut(hint, TEXT, right - x), TEXT, t.ink2)
            return
        words = FACES[m.face][0]
        if m.face == "idle":
            self._write(x, middle, words, TEXT, t.ink2)
            return
        end = x + self._write(x, middle, words, TEXT, t.ink, True)
        if m.face == "thinking" and not self.calm:
            self._shimmer(x, middle, words)
        elif m.face == "checking":
            self._write(end + p(9), middle, self.type.cut("Taking a last look", TEXT, right - end - p(9)), TEXT, t.ink2)
        if m.face in ("thinking", "working", "done", "stopped", "error") and m.task:
            self._clock(end + p(9), middle, SMALL if m.running else TEXT, lambda at: m.clock(at), m.running)

    def _clock(
        self, x: float, middle: float, size: float, seconds: Callable[[float], float], runs: bool, right: bool = False
    ) -> None:
        """A time that may still be running."""
        t, p = self.theme, self.p
        room = math.ceil(self.type.width("88 min 88 s", size))
        x0 = round(x - room if right else x)
        box = (x0, round(middle - p(9)), x0 + room, round(middle + p(9)))
        color = t.ink2 if size > SMALL else t.ink3

        def draw(on: Image.Image, at: float) -> None:
            self._write(room if right else 0, on.height / 2, clock(seconds(at)), size, color, right=right, on=on)

        if self.scene is not None:
            self.scene.words.append((clock(seconds(self.now)), box, color))
        self._part(box, draw, 0.1 if runs and seconds(self.now) < 10 else 1.0, math.inf if runs else self.now)

    def _shimmer(self, x: float, middle: float, words: str) -> None:
        """Light that runs through the word."""
        made = self.type.mask(words, TEXT, True)
        if made is None:
            return
        mask, dx, dy = made
        x0, y0 = round(x) + dx, round(middle + 0.355 * self.type.px(TEXT)) + dy
        band = look.glow(self.p(56))
        color = self.theme.accent_ink
        zero = Image.new("L", mask.size)
        light = Image.new("L", mask.size)
        clear = (0, 0, mask.width, mask.height)
        band_y = (mask.height - band.height) // 2
        span = mask.width + band.width

        def draw(on: Image.Image, at: float) -> None:
            u = (at - self.m.since) % 1.4 / 1.4
            light.paste(0, clear)
            light.paste(band, (round(span * u - band.width), band_y))
            on.paste(color, (0, 0), Image.composite(light, zero, mask))

        self._part((x0, y0, x0 + mask.width, y0 + mask.height), draw, 1 / 30)

    def _field(self, box: Box) -> None:
        """The text box: Windows' own lies on this while the user types."""
        m, t, p = self.m, self.theme, self.p
        r = (box[3] - box[1]) / 2
        self._fill(box, r, t.sunken)
        self._line(box, r, mix(t.accent, t.sunken, 0.15) if m.typing else t.line, 1.5 if m.typing else 1)
        inner = (box[0] + p(13), box[1] + p(3), box[2] - p(13), box[3] - p(3))
        middle = (box[1] + box[3]) / 2
        if m.text:
            self._write(inner[0], middle, self.type.cut(m.text, TEXT, inner[2] - inner[0]), TEXT, t.ink)
        else:
            self._write(inner[0], middle, self.type.cut(m.placeholder, TEXT, inner[2] - inner[0]), TEXT, t.ink3)
        if self.scene is not None:
            self.scene.box = inner
        self._hit("box", box, "Ask Freefall", "text")

    # ----------------------------------------------------------------- the Drop
    def _badge(self, y: int) -> None:
        """The Drop in its round window: the state at a glance, by colour,
        sign and movement. Press it to talk."""
        m, t, p, now = self.m, self.theme, self.p, self.now
        size, d = p(ROW), p(BADGE)
        inset = (size - d) // 2
        face, since = m.face, m.since
        shade = FACES[face][1]
        lit = look.SHADES[shade][1]
        base = (
            t.accent
            if face == "listening"
            else mix(
                t.surface, lit, (0.24 if self._hot("talk") else 0.17) if t.dark else 0.18 if self._hot("talk") else 0.13
            )
        )
        spin = look.SHADES[shade][1 if t.dark else 2]
        full = p(30)
        badge_pill = look.pill(d, d, d / 2)
        sky = mix(t.surface, lit, 0.30 if t.dark else 0.24)
        wake_color = look.SHADES[shade][0] if t.dark else (255, 255, 255)
        halo_base = p(BADGE + 3)
        halo_thick = max(1.2, 1.6 * self.scale)
        halos = tuple((p(reach), strong) for reach, strong in (((5.2, 0.62), (2.6, 0.34)) if not self.calm else ((4.0, 0.6),)))
        white_drop = look.drop_shape(p(25)) if face == "listening" else None
        white_drop_at = ((size - p(25)) // 2,) * 2

        def stamp(on: Image.Image, picture: Image.Image, dx: float = 0, dy: float = 0) -> None:
            on.paste(
                picture, (round((size - picture.width) / 2 + dx), round((size - picture.height) / 2 + dy)), picture
            )

        def draw(on: Image.Image, at: float) -> None:
            age = at - since
            on.paste(base, (inset, inset), badge_pill)
            if face == "listening":
                level = m.level(at)
                for reach_px, strong in halos:
                    r = halo_base + 2 * round(reach_px * level)
                    halo = _scaled_ring(min(size, r), halo_thick, strong)
                    on.paste(t.accent, ((size - halo.width) // 2,) * 2, halo)
                on.paste((255, 255, 255), white_drop_at, white_drop)
                return
            if face == "thinking" and not self.calm:
                turn = look.ring(p(BADGE + 6), 2.2 * self.scale, 6 * round(age / 1.1 * 60 % 60), 130, fade=True)
                on.paste(spin, ((size - turn.width) // 2,) * 2, turn)
                stamp(on, look.drop(full, shade, shine=int(age / 1.1 * 24) % 24))
                return
            if face == "working":  # it falls, and the wind goes by
                on.paste(sky, (inset, inset), badge_pill)
                sway = 0.0 if self.calm else math.sin(age * 2 * math.pi / 1.7)
                on.paste(wake_color, (inset, inset), look.wake(d, 12 if self.calm else int(age * 40) % 40))
                off = (2.6 + 0.7 * sway) * self.scale
                return stamp(on, look.drop(p(25), shade, tilt=2 * round(2.5 * sway)), off, off)
            if face == "checking" and not self.calm:
                turn = look.ring(p(BADGE + 6), 1.8 * self.scale, 4 * round(age / 2.6 * 90 % 90), 80, fade=True)
                on.paste(spin, ((size - turn.width) // 2,) * 2, turn)
            if face == "asking" and m.question:
                left = m.question["left"](at) / max(1.0, m.question["seconds"])
                halo = look.ring(p(BADGE + 6), 2.2 * self.scale, 0, max(1, round(left * 180) * 2))
                on.paste(t.amber, ((size - halo.width) // 2,) * 2, halo)
            if face == "starting" and not self.calm:
                dim = 0.5 + 0.35 * math.cos(age * 2 * math.pi / 1.8)
                picture = look.drop(full, shade).copy()
                picture.putalpha(picture.getchannel("A").point([round(i * (1 - 0.6 * dim)) for i in range(256)]))
                return stamp(on, picture)
            shake = grown = 0.0
            if not self.calm and age < 0.5:
                if face == "error":
                    shake = 3.4 * self.scale * math.sin(age / 0.4 * 6 * math.pi) * max(0.0, 1 - age / 0.4)
                elif face in ("done", "checking"):
                    grown = 0.22 * (1 - ease(age / 0.32))
                    burst = look.ring(
                        p(BADGE) + 2 * round(p(8) * ease(age / 0.5)), max(1.0, 2 * self.scale * (1 - age / 0.5))
                    )
                    on.paste(
                        spin,
                        ((size - burst.width) // 2,) * 2,
                        burst.point([round(i * 0.7 * (1 - age / 0.5)) for i in range(256)]),
                    )
            stamp(on, look.drop(2 * round(full * (1 + grown) / 2), shade, SIGN.get(face, "")), shake)

        moves = {"listening", "thinking", "working", "checking", "starting"}
        until = math.inf if face in moves and not (self.calm and face != "listening") else since + 0.5
        every = FRAME
        if face == "asking":
            until, every = math.inf, 1 / 12
        elif face == "checking" and now > since + 0.5:
            every = 1 / 30
        elif face == "listening" and self.calm:
            every = 1 / 15
        self._part((0, y, size, y + size), draw, every, until)
        if m.can_talk:
            self._hit("talk", (inset, y + inset, inset + d, y + inset + d), "Hold to talk")
        self._ring("talk", (inset, y + inset, inset + d, y + inset + d), d / 2)

    def _wave(self, box: Box) -> None:
        """The voice, going out from the Drop."""
        m, t, p = self.m, self.theme, self.p
        bar, gap = max(2, p(3)), max(2, p(3))
        count = max(1, (box[2] - box[0]) // (bar + gap))
        tall = p(30)
        low = max(bar, p(3))
        radius = bar / 2
        span = tall - low
        end_color = t.ink3 if t.dark else mix(t.ink3, t.surface, 0.45)
        bars = [
            (
                i * (bar + gap),
                i * 0.028,
                1 - 0.55 * (i / count),
                i * 0.55,
                mix(t.accent, end_color, max(0.0, (i / count) * 1.25 - 0.25)),
            )
            for i in range(count)
        ]

        def draw(on: Image.Image, at: float) -> None:
            height = on.height
            phase = at * 5.2
            calm = self.calm
            for x, delay, weight, offset, color in bars:
                level = m.level(at - delay) * weight
                if not calm:  # never quite still: it is listening
                    level = max(level, 0.05 + 0.045 * math.sin(phase - offset))
                h = low + 2 * round(span * min(1.0, level) / 2)
                on.paste(color, (x, (height - h) // 2), look.pill(bar, h, radius))

        self._part(box, draw, 1 / 15 if self.calm else FRAME)

    # ----------------------------------------------------------- what unfolds
    def _body(self, y: float, wide: int) -> float:
        """Everything but the row, from the height `y`; returns where it ends."""
        m, p = self.m, self.p
        if m.consent is not None:
            return self._consent(y, wide)
        if m.view == "settings":
            return self._settings(y, wide)
        if m.resting:
            return y
        start = y
        if m.face == "listening":
            if m.heard:
                lines = self.type.wrap(m.heard, LARGE, wide - 2 * p(PAD), 99)
                if len(lines) > 4:  # the newest words matter
                    lines = ["…" + lines[-4], *lines[-3:]]
                y = self._lines(p(PAD), y + p(16), lines, LARGE, self.theme.ink, 23)
        elif m.setup_open:
            y = self._setup(y, wide)
        elif m.task:
            y = self._task(y, wide)
            if m.question:
                y = self._question(y + p(10), wide)
        if m.note and m.face != "listening":
            y = self._note(y if y > start else y + p(4), wide)
        if y > start:
            y += p(3) if m.question else p(8)
        return y

    def _task(self, y: float, wide: int) -> float:
        m, t, p = self.m, self.theme, self.p
        x0, x1 = p(PAD), wide - p(PAD)
        y += p(16)
        closes = m.can_close
        if closes:
            self._round(wide - p(12), y + p(10), "dismiss", "Close", "cross", quiet=True, size=26)
        y = self._lines(
            x0, y, self.type.wrap(m.task, TEXT, x1 - x0 - (p(22) if closes else 0), 2, True), TEXT, t.ink, 20, True
        )
        steps = m.steps_shown
        if not steps:
            return y
        y += p(8)
        hidden = len(m.steps) - len(steps)
        if hidden:
            self._write(x0 + p(28), y + p(10), f"{hidden} earlier step{'s' if hidden > 1 else ''}", SMALL, t.ink3)
            y += p(22)
        for i, step in enumerate(steps):
            self._step(x0, x1, y + p(STEP) / 2, step, last=i + 1 == len(steps))
            y += p(STEP)
        return y - p(2)

    def _step(self, x0: int, x1: int, middle: float, step: dict, last: bool) -> None:
        t, p = self.theme, self.p
        d = 2 * round(p(18) / 2)
        cx, state = x0 + d // 2, step["state"]
        top = round(middle) - d // 2
        if not last and self.page is not None:
            self.page.paste(
                t.line,
                (cx - max(1, p(1)) // 2, top + d + p(2), cx - max(1, p(1)) // 2 + max(1, p(1)), top + p(STEP) - p(2)),
            )
        took = clock(step["took"]) if step["took"] is not None else ""
        room = self.type.width("88.8 s", SMALL) + p(10)
        if state == "now":
            spin = t.accent

            def draw(on: Image.Image, at: float) -> None:
                turn = look.ring(
                    d,
                    2.2 * self.scale,
                    0 if self.calm else 6 * round((at - step["at"]) / 0.9 * 60 % 60),
                    270,
                    fade=True,
                )
                on.paste(spin, (0, 0), turn)

            self._part((x0, top, x0 + d, top + d), draw, FRAME, self.now if self.calm else math.inf)
            self._clock(x1, middle, SMALL, lambda at: at - step["at"], True, right=True)
        else:
            bad = state == "failed"
            tint = mix(t.surface, t.red if bad else t.accent, 0.20 if t.dark else 0.13)
            color, name = (t.red_ink, "cross") if bad else (t.accent_ink, "check")
            fresh = not self.calm and self.now - step["ended"] < 0.3

            def pop(on: Image.Image, at: float) -> None:
                u = ease((at - step["ended"]) / 0.28) if not self.calm else 1.0
                size = 2 * round(d * (0.55 + 0.45 * u) / 2)
                on.paste(tint, ((d - size) // 2,) * 2, look.pill(size, size, size / 2))
                mark = look.sign(name, max(4, 2 * round(p(13) * u / 2)), 2.7)
                on.paste(color, ((d - mark.width) // 2,) * 2, mark)

            self._part((x0, top, x0 + d, top + d), pop, FRAME, step["ended"] + 0.3 if fresh else self.now)
            self._write(x1, middle, took, SMALL, t.ink3, right=True)
        words = self.type.cut(step["text"], TEXT, x1 - x0 - p(28) - room, state == "now")
        self._write(x0 + p(28), middle, words, TEXT, t.ink2 if state == "failed" else t.ink, state == "now")

    def _question(self, y: float, wide: int) -> float:
        t, p, q = self.theme, self.p, self.m.question
        x0, x1 = p(GAP), wide - p(GAP)
        inside = x1 - x0 - 2 * p(15)
        what = self.type.wrap(q["text"], LARGE, inside, 2, True)
        why = self.type.wrap(q["reason"], TEXT, inside, 3) if q["reason"] else []
        tall = p(13) + p(22) * len(what) + (p(3) + p(20) * len(why) if why else 0) + p(12) + p(BADGE) + p(12)
        r = p(ROUND - GAP)
        back = mix(t.surface, t.amber, 0.13 if t.dark else 0.15)
        self._fill((x0, round(y), x1, round(y) + tall), r, back)
        at = self._lines(x0 + p(15), y + p(13), what, LARGE, t.ink, 22, True)
        if why:
            at = self._lines(x0 + p(15), at + p(3), why, TEXT, mix(t.ink2, t.ink, 0.35), 20)
        middle = round(y) + tall - p(12) - p(BADGE) / 2
        left = self._button(x1 - p(12), middle, "yes", "Do it", main=True)
        self._button(left - p(7), middle, "no", "Cancel")
        size = p(20)
        room = math.ceil(self.type.width("No in 88 s", SMALL)) + size + p(8)
        box = (x0 + p(15), round(middle - size / 2), x0 + p(15) + room, round(middle - size / 2) + size)

        def draw(on: Image.Image, now: float) -> None:
            left = q["left"](now)
            on.paste(mix(back, t.amber, 0.28), (0, 0), look.ring(size, 2.4 * self.scale))
            on.paste(
                t.amber,
                (0, 0),
                look.ring(size, 2.4 * self.scale, 0, max(1, round(180 * left / max(1.0, q["seconds"])) * 2)),
            )
            self._write(size + p(8), size / 2, f"No in {math.ceil(left)} s", SMALL, t.amber_ink, on=on)

        if self.scene is not None:
            self.scene.words.append(("No in 88 s", (box[0] + size, *box[1:]), t.amber_ink))
        self._part(box, draw, 1 / 12)
        return round(y) + tall + p(6)

    def _note(self, y: float, wide: int) -> float:
        """What Freefall has to say: an answer, what went wrong, a notice."""
        m, t, p = self.m, self.theme, self.p
        x0, x1 = p(PAD), wide - p(PAD)
        alone = not m.task
        y += p(10) if alone else p(7)
        if alone:
            self._sign(x0 + p(9), y + p(10), "info", 18, t.ink2, 2.2)
            self._round(wide - p(12), y + p(10), "dismiss", "Close", "cross", quiet=True, size=26)
            x0, x1 = x0 + p(26), x1 - p(22)
        color = t.ink if m.face in ("done", "error") else mix(t.ink2, t.ink, 0.3)
        return self._lines(x0, y, self.type.wrap(m.note, TEXT, x1 - x0, 7), TEXT, color, 20)

    # ----------------------------------------------------- settings, first start
    def _settings(self, y: float, wide: int) -> float:
        m, t, p = self.m, self.theme, self.p
        x0, x1 = p(PAD), wide - p(PAD)
        y += p(18)
        self._write(x0, y + p(8), "Model", SMALL, t.ink2, True)
        y += p(24)
        rows = m.models
        top, tall = round(y), p(52)
        self._fill((p(GAP + 3), top, wide - p(GAP + 3), top + tall * len(rows)), p(ROUND - GAP - 3), t.sunken)
        for i, (name, detail, on) in enumerate(rows):
            middle = top + tall * i + tall / 2
            box = (p(GAP + 3), round(middle - tall / 2), wide - p(GAP + 3), round(middle + tall / 2))
            if self._hot(f"model:{i}"):
                self._fill(box, p(ROUND - GAP - 3), mix(t.sunken, t.raised, 0.7))
            d = p(18)
            left = x0 + p(2)
            if self.page is not None:
                if on:
                    self._fill((left, round(middle - d / 2), left + d, round(middle - d / 2) + d), d / 2, t.button)
                    e = p(7)
                    self._fill(
                        (
                            left + (d - e) // 2,
                            round(middle - e / 2),
                            left + (d - e) // 2 + e,
                            round(middle - e / 2) + e,
                        ),
                        e / 2,
                        t.on_button,
                    )
                else:
                    self._line((left, round(middle - d / 2), left + d, round(middle - d / 2) + d), d / 2, t.ink3, 1.5)
            room = x1 - left - p(32)
            self._write(left + p(32), middle - p(9), self.type.cut(name, TEXT, room, True), TEXT, t.ink, True)
            self._write(left + p(32), middle + p(10), self.type.cut(detail, SMALL, room), SMALL, t.ink2)
            self._ring(f"model:{i}", (box[0] + p(4), box[1] + p(4), box[2] - p(4), box[3] - p(4)), p(ROUND - GAP - 7))
            self._hit(f"model:{i}", box, f"{name}, {detail}{', chosen' if on else ''}")
        y = top + tall * len(rows) + p(12)
        y = self._switch(y, wide, "fast", "Fast mode", m.fast_words, m.settings["fast"])
        y = self._switch(
            y, wide, "early", "Start thinking while I ask",
            "Your words so far and a picture of the screen are sent before you finish.", m.settings["early"],
        )  # fmt: skip
        y += p(4)
        words = "Quit Freefall"
        room = round(self.type.width(words, TEXT, True))
        box = (x0 - p(8), round(y), x0 + room + p(8), round(y) + p(30))
        if self._hot("quit"):
            self._fill(box, p(15), t.raised)
        self._write(x0, y + p(15), words, TEXT, t.ink if self._hot("quit") else t.ink2, True)
        self._ring("quit", box, p(15))
        self._hit("quit", box, words)
        return y + p(34)

    def _switch(self, y: float, wide: int, name: str, words: str, detail: str, on: bool | None) -> float:
        t, p = self.theme, self.p
        x0, x1 = p(PAD), wide - p(PAD)
        room = x1 - x0 - p(58)
        lines = self.type.wrap(detail, SMALL, room, 3)
        tall = p(24) + p(17) * len(lines) + p(12)
        self._write(x0, y + p(13), words, TEXT, t.ink if on is not None else t.ink2, True)
        self._lines(x0, y + p(24), lines, SMALL, t.ink2, 17)
        w, h = p(38), p(22)
        box = (x1 - w, round(y + p(5)), x1, round(y + p(5)) + h)
        track = t.button if on else (t.raised_hot if self._hot(name) else t.raised)
        self._fill(box, h / 2, t.button_hot if on and self._hot(name) else track)
        if not on:
            self._line(box, h / 2, t.ink3 if on is not None else t.line, 1.2)
        k = h - 2 * p(4)
        x = box[2] - p(4) - k if on else box[0] + p(4)
        self._fill(
            (x, box[1] + p(4), x + k, box[1] + p(4) + k),
            k / 2,
            t.on_button if on else t.ink2 if on is not None else t.line,
        )
        if on is not None:
            self._ring(name, box, h / 2)
            self._hit(name, (x0, round(y), x1, round(y) + tall - p(8)), f"{words}, {'on' if on else 'off'}")
        return y + tall

    def _setup(self, y: float, wide: int) -> float:
        m, t, p = self.m, self.theme, self.p
        x0, x1 = p(PAD), wide - p(PAD)
        missing = sum(not item["ok"] for item in m.setup)
        title = (
            "Everything is ready"
            if not missing
            else "One thing to do first"
            if missing == 1
            else f"{missing} things to do first"
        )
        y += p(16)
        self._write(x0, y + p(12), title, LARGE, t.ink, True)
        self._round(wide - p(12), y + p(12), "dismiss", "Close", "cross", quiet=True, size=26)
        y += p(32)
        for item in m.setup:
            ok, d = item["ok"], p(20)
            top = round(y + p(2))
            self._fill(
                (x0, top, x0 + d, top + d), d / 2, mix(t.surface, t.green if ok else t.amber, 0.22 if t.dark else 0.2)
            )
            self._sign(x0 + d / 2, top + d / 2, "check" if ok else "bang", 13, t.green_ink if ok else t.amber_ink, 2.8)
            x = x0 + p(32)
            if ok:
                end = x + self._write(x, y + p(12), item["name"], TEXT, t.ink)
                if item["text"]:
                    self._write(
                        end + p(8), y + p(12), self.type.cut(item["text"], SMALL, x1 - end - p(8)), SMALL, t.ink2
                    )
                y += p(28)
                continue
            self._write(x, y + p(12), self.type.cut(item["name"], TEXT, x1 - x, True), TEXT, t.ink, True)
            y = self._lines(x, y + p(23), self.type.wrap(item["text"], TEXT, x1 - x, 5), TEXT, t.ink2, 19) + p(9)
        return y

    def _consent(self, y: float, wide: int) -> float:
        m, t, p = self.m, self.theme, self.p
        x0, x1 = p(PAD + 4), wide - p(PAD + 4)
        band = p(104)
        if self.page is not None:
            self.page.paste(look.sky(wide, band, t.dark), (0, round(y)))
            self._falling(wide, round(y), band)
        y += band + p(20)
        self._write(x0, y + p(12), "Before you start", TITLE, t.ink, True)
        y += p(36)
        for name, words in m.consent:
            self._sign(x0 + p(9), y + p(10), name, 18, t.accent_ink, 1.9)
            y = self._lines(
                x0 + p(32), y, self.type.wrap(words, TEXT, x1 - x0 - p(32), 99), TEXT, mix(t.ink2, t.ink, 0.45), 20
            ) + p(10)
        y += p(8) + p(18)
        left = self._button(x1 + p(4), y, "agree", "Allow and start", main=True, tall=36)
        self._button(left - p(8), y, "quit", "Not now", tall=36)
        return y + p(18) + p(20)

    def _falling(self, wide: int, y: int, band: int) -> None:
        """The Drop on its way down through the sky."""
        assert self.page is not None
        p = self.p
        size = p(58)
        x, top = round(wide / 2 - size / 2), y + round(band * 0.5 - size / 2) + p(3)
        for along, off, long, strong in (
            (34, -15, 26, 0.55),
            (44, 3, 40, 0.75),
            (30, 19, 22, 0.5),
            (74, -6, 18, 0.35),
            (62, 13, 26, 0.4),
        ):
            streak = look.streak(p(long), max(2.0, 2.2 * self.scale))
            cx = x + size * 0.5 - p(along) * 0.707 + p(off) * 0.707
            cy = top + size * 0.5 - p(along) * 0.707 - p(off) * 0.707
            at = (round(cx - streak.width / 2), round(cy - streak.height / 2))
            self.page.paste((255, 255, 255), at, streak.point([round(i * strong) for i in range(256)]))
        shade = look.soft(size, size, size * 0.4, 9 * self.scale, p(24)).point([round(i * 0.30) for i in range(256)])
        self.page.paste(look.rgb("#5A2412"), (x - p(24) + p(3), top - p(24) + p(9)), shade)
        big = look.drop(size)
        self.page.paste(big, (x, top), big)


AIM_S = 0.7  # how long the marker is seen


def aim_picture(scale: float, age: float, calm: bool = False) -> tuple[Image.Image, int, int]:
    """Where the next click goes: the Drop points at the place while a ring
    closes in on it. Also where that place is in the picture."""
    size, middle = round(84 * scale), round(36 * scale)
    u, gone = 1.0 if calm else ease(age / 0.28), min(1.0, max(0.0, (AIM_S - age) / 0.25))
    out = Image.new("RGBA", (size, size), (*look.SHADES["orange"][1], 0))
    d = 2 * round((62 - 40 * u) * scale / 2)
    for color, thick in (((255, 255, 255), 4.6), (look.SHADES["orange"][2], 2.4)):
        halo, grown = look.ring(d + round((thick - 2.4) * scale), thick * scale), Image.new("L", (size, size))
        grown.paste(halo, (middle - halo.width // 2, middle - halo.height // 2))
        out.alpha_composite(_tinted(color, grown))
    big = look.drop(round(34 * scale))
    tip = round(3 * big.width / 28)  # its point is not in the corner of its box
    out.alpha_composite(big, (middle - tip, middle - tip))
    strong = gone * (1.0 if calm else min(1.0, 0.25 + age / 0.12))
    out.putalpha(out.getchannel("A").point([round(i * strong) for i in range(256)]))
    return out, middle, middle


def _tinted(color: RGB, mask: Image.Image) -> Image.Image:
    out = Image.new("RGBA", mask.size, (*color, 0))
    out.putalpha(mask)
    return out


class Stage:
    """Scenes in motion: the panel grows and shrinks from one to the next, and
    the parts that move are drawn again when their time has come."""

    SPAN = 0.19  # seconds from one size to the next

    def __init__(self, painter: Painter):
        self.painter = painter
        self.scene: Scene | None = None
        self.size = self.target = (0, 0)
        self.picture = Image.new("RGB", (1, 1))  # what is seen now, still without round corners
        self._live = self.picture
        self._due: list[float] = []
        self._bases: list[Image.Image] = []
        self._from, self._began = (0, 0), -math.inf
        self._fade_in = self._up = False
        self._old: tuple[Image.Image, int] | None = None  # what is folding away
        self._masks: tuple[Image.Image, Image.Image] | None = None
        self._masks_for: tuple = ()

    def show(self, scene: Scene, now: float, up: bool) -> None:
        last, self.scene, self._up = self.scene, scene, up
        size = scene.picture.size
        if last is not None and last.body and not scene.body:
            self._old = (self._live, last.body)
        elif scene.body:
            self._old = None
        if last is None or self.painter.calm:
            self.size, self._began = size, -math.inf
        elif size != self.target:
            self._from, self._began = self.size, now
            self._fade_in = not last.body and bool(scene.body)
        self.target = size
        self._live = scene.picture.copy()
        self._due = [-math.inf] * len(scene.parts)
        self._bases = [scene.picture.crop(part.box) for part in scene.parts]
        self._all = True

    def frame(self, now: float) -> tuple[list[Box] | None, float | None]:
        """Draw what has moved. Returns the places that changed (None: all of
        it, maybe with a new size) and when the next frame is due (None: it
        stands still)."""
        scene, changed, again = self.scene, [], math.inf
        assert scene is not None
        for i, part in enumerate(scene.parts):
            if now >= self._due[i] - 0.002:
                tile = self._bases[i].copy()
                part.draw(tile, now)
                self._live.paste(tile, part.box[:2])
                changed.append(part.box)
                self._due[i] = now + part.every if now < part.until else math.inf
            again = min(again, self._due[i])
        u = (now - self._began) / self.SPAN
        whole, self._all = self._all or self.size != self.target, False
        if u < 1:
            self.size = tuple(round(a + (b - a) * ease(u)) for a, b in zip(self._from, self.target))  # type: ignore[assignment]
            self.picture = self._between(u)
            return None, now + FRAME
        self.size, self.picture, self._old = self.target, self._live, None
        return (None if whole else changed), (None if again == math.inf else again)

    @property
    def wide(self) -> bool:
        """The row has its full width; it no longer moves while the rest grows."""
        return self.size[0] == self.target[0]

    def inside(self, x: int, y: int) -> tuple[int, int]:
        """A place in the panel as it is now, in the scene it is on its way to."""
        assert self.scene is not None
        if self._up and y >= self.size[1] - (self.target[1] - self.scene.body):
            y += self.target[1] - self.size[1]
        return (x + self.target[0] - self.size[0] if x >= self.scene.split else x), y

    def _between(self, u: float) -> Image.Image:
        """On the way from one size to the next: the row keeps to its edge, the
        rest appears where room is made for it."""
        scene = self.scene
        assert scene is not None
        (w, h), (wide, tall), live = self.size, self.target, self._live
        row, body = tall - scene.body, scene.body
        out = Image.new("RGB", (w, h), self.painter.theme.surface)
        room, at = h - row, 0 if self._up else row
        if room > 0 and (body or self._old):
            seen, strong = (
                (live, min(1.0, u * 1.7 - 0.25) if self._fade_in else 1.0) if body else (self._old[0], 1 - u * 2.6)
            )  # type: ignore[index]
            tall_part = min(room, body or self._old[1])  # type: ignore[index]
            if strong > 0:
                part = seen.crop((0, at, min(w, seen.width), at + tall_part))
                out.paste(part, (0, at), Image.new("L", part.size, round(255 * strong)) if strong < 1 else None)
        if row:
            inside, outside = (body, h - row) if self._up else (0, 0)
            left = min(scene.split, w)
            right = min(wide - scene.split, w - left)
            out.paste(live.crop((0, inside, left, inside + row)), (0, outside))
            if right > 0:
                out.paste(live.crop((wide - right, inside, wide, inside + row)), (w - right, outside))
        return out

    def cut(self, box: Box | None = None) -> Image.Image:
        """The picture, or a part of it, with its round corners and its edge."""
        assert self.scene is not None
        (w, h), r, t = self.size, self.painter.p(ROUND), max(1, round(self.painter.scale))
        if box is not None:
            x0, y0, x1, y1 = box
            # Strictly inside the border and outside all four rounded corners:
            # rim is zero and shape is opaque everywhere in this box.
            if (x0 >= r and x1 <= w - r and y0 >= t and y1 <= h - t) or (
                x0 >= t and x1 <= w - t and y0 >= r and y1 <= h - r
            ):
                return self.picture.crop(box).convert("RGBA")
        color, strength = self.scene.edge
        if self._masks_for != (self.size, strength):
            shape, hole = look.sheet(w, h, r), Image.new("L", (w, h))
            if w > 2 * t and h > 2 * t:
                hole.paste(look.sheet(w - 2 * t, h - 2 * t, r - t), (t, t))
            rim = Image.composite(Image.new("L", (w, h)), Image.new("L", (w, h), round(255 * strength)), hole)
            self._masks, self._masks_for = (shape, rim), (self.size, strength)
        shape, rim = self._masks  # type: ignore[misc]
        out = self.picture.crop(box) if box else self.picture.copy()
        out.paste(color, (0, 0), rim.crop(box) if box else rim)
        out.putalpha(shape.crop(box) if box else shape)
        return out
