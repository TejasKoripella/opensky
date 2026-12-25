"""Fast repeated clicking on one kind of thing: the next target, and the next.

The first press goes the normal way: found by its name, through the safety
gate. From then on the same thing is followed by how it looks. Grab the
window, find it, press it, see that something came of it, again. No model and
no reading of the controls in between, so a press costs milliseconds.

It never guesses. What does not look like the first target is not pressed, and
whenever in doubt it stops and says why, so the slow and careful way goes on.
Plain and blocking: run it in a thread of its own. Pictures stay in memory.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

GONE_S = 1.5  # not to be seen for this long: it is over
ANSWER_S = 1.0  # how long a press may take to show on the screen
PAUSE_S = 0.001  # between two looks that showed nothing new
MOST = 5_000  # presses in one go, whatever was asked for
MOST_S = 120.0
GROWS = 0.2  # the same thing may be this much larger or smaller
CANDIDATES = 32  # shapes of the right colour looked at in one picture
MARGIN = (64, 200)  # px around a control where the answer to its press may show: a number beside it

Box = tuple[int, int, int, int]  # x, y, width, height


@dataclass
class Chased:
    """How it went. `why`:

    done       everything asked for landed
    stopped    stop() said so
    front      another window came to the front, or this one moved
    gone       nothing that looks like the target for GONE_S
    unchanged  a press changed nothing there
    limit      MOST or MOST_S reached
    refused    not allowed: the first press needed the user's yes
    plain      the target looks like nothing in particular, so it cannot be followed
    failed     the screen could not be read or the press not made (`error`)
    """

    landed: int = 0
    why: str = "done"
    sent: int = 0  # one more than landed when the last press got no answer
    times: list[float] = field(default_factory=list)  # when each press was made, seconds from the start

    @property
    def ms_per_press(self) -> float | None:
        """From one press to the next, on average."""
        n = len(self.times) - 1
        return (self.times[-1] - self.times[0]) * 1000 / n if n > 0 else None


def pixels(image, into: np.ndarray | None = None) -> np.ndarray:
    """One number per pixel (its colour) from what a grab returns: an mss
    screenshot, a Pillow image or an array with 3 or 4 bytes per pixel. `into`
    is used again when it fits: new memory for each picture costs time."""
    if hasattr(image, "raw") and hasattr(image, "size"):
        w, h = image.size
        a = np.frombuffer(image.raw, np.uint8).reshape(h, w, 4)
    else:
        a = np.asarray(image)
        if a.ndim != 3 or a.dtype != np.uint8 or a.shape[2] not in (3, 4):
            raise ValueError("a picture needs 3 or 4 bytes per pixel")
        if a.shape[2] == 3:
            a = np.dstack([a, np.zeros(a.shape[:2], np.uint8)])
        a = np.ascontiguousarray(a)
    # The fourth byte says nothing, and is not always the same.
    a = a.view("<u4")[..., 0]
    return np.bitwise_and(a, 0xFFFFFF, out=into if into is not None and into.shape == a.shape else None)


def _stretch(line: np.ndarray, at: int) -> tuple[int, int]:
    """The unbroken run of True around `at`."""
    before, after = np.flatnonzero(~line[:at]), np.flatnonzero(~line[at:])
    return int(before[-1]) + 1 if len(before) else 0, at + int(after[0]) if len(after) else len(line)


def _runs(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every unbroken run of True in the rows: row, start, end."""
    mask[:, 0] = mask[:, -1] = False  # each run then starts and ends within its row
    at = np.flatnonzero(mask[:, 1:] != mask[:, :-1])
    y, x = np.divmod(at, mask.shape[1] - 1)
    return y[0::2], x[0::2] + 1, x[1::2] + 1


@dataclass
class _Shape:
    """One filled shape: how far its fill reaches in each row, and what is
    drawn on it (a label, an icon)."""

    left: np.ndarray
    right: np.ndarray
    ink: np.ndarray | None


def _shape(pic: np.ndarray, filled: np.ndarray, box: Box) -> _Shape:
    x, y, w, h = box
    inside = filled[y : y + h, x : x + w]
    left, right = inside.argmax(1), w - inside[:, ::-1].argmax(1)
    cols = np.arange(w)
    drawn = ~inside & (cols >= left[:, None]) & (cols < right[:, None])
    if not drawn.any():
        return _Shape(left, right, None)
    rows, cols = np.flatnonzero(drawn.any(1)), np.flatnonzero(drawn.any(0))
    ink = pic[y + rows[0] : y + rows[-1] + 1, x + cols[0] : x + cols[-1] + 1]
    return _Shape(left, right, ink.copy())


class Look:
    """What the first target looks like, and where that is in a picture.

    Most buttons are a shape filled with a colour of their own: found by that
    colour, then the outline and every pixel of the label must agree. The rest
    (a bare label, an icon) must be the very same picture, with the same empty
    space around it, so "Save" is not found in "Save as"."""

    def __init__(self, pic: np.ndarray, box: Box):
        height, width = pic.shape
        x, y, w, h = box
        x0, y0, x1, y1 = max(0, x), max(0, y), min(width, x + w), min(height, y + h)
        if x1 - x0 < 4 or y1 - y0 < 4:
            raise ValueError("no such box in the picture")
        self.box: Box = (x0, y0, x1 - x0, y1 - y0)
        colours, counts = np.unique(pic[y0:y1, x0:x1], return_counts=True)
        self.fill = int(colours[counts.argmax()])
        self.shape: _Shape | None = None
        solid = self._own_fill(pic)
        if solid:
            self.box = solid
            self.shape = _shape(pic, pic == self.fill, solid)
        elif len(colours) < 2:
            raise ValueError("nothing to tell it by")
        else:
            self._as_picture(pic, colours)

    def _own_fill(self, pic: np.ndarray) -> Box | None:
        """The filled shape this box is about; None when its colour runs on
        beyond it (a label on the page) or fills only a part of it."""
        x, y, w, h = self.box
        slack = 8  # the box a program reports is not always the shape it draws
        x0, y0 = max(0, x - slack), max(0, y - slack)
        around = pic[y0 : y + h + slack, x0 : x + w + slack] == self.fill
        reach = around.copy()
        rows, starts, ends = _runs(reach)
        if not len(rows):
            return None
        longest = int((ends - starts).argmax())
        found = _extent(around, int(rows[longest]), int(starts[longest]), int(ends[longest]))
        fx, fy, fw, fh = found
        runs_on = (
            (fx == 0 and x0 > 0)
            or (fy == 0 and y0 > 0)
            or (fx + fw == around.shape[1] and x0 + fx + fw < pic.shape[1])
            or (fy + fh == around.shape[0] and y0 + fy + fh < pic.shape[0])
        )
        if runs_on or fw < 0.6 * w or fh < 0.6 * h or fw < 6 or fh < 6:
            return None
        return x0 + fx, y0 + fy, fw, fh

    def _as_picture(self, pic: np.ndarray, colours: np.ndarray) -> None:
        x, y, w, h = self.box
        # As much of the empty space around it as there is, up to a letter's width.
        ground = int(pic[y, x])
        for _ in range(max(4, min(12, h // 2))):
            if x > 0 and (pic[y : y + h, x - 1] == ground).all():
                x, w = x - 1, w + 1
            if x + w < pic.shape[1] and (pic[y : y + h, x + w] == ground).all():
                w += 1
        self.inner: Box = (self.box[0] - x, self.box[1] - y, self.box[2], self.box[3])
        self.cut = pic[y : y + h, x : x + w].copy()
        # Look first for the colour that is rarest in the whole window, then at
        # a few other places that are not plain ground. All of them are inside
        # the box: the space around it may be cut off by the window's edge.
        few = [c for c in colours if c != ground][:: max(1, len(colours) // 24)]
        rarest = min(few, key=lambda c: np.count_nonzero(pic == c))
        ix, iy, iw, ih = self.inner
        ys, xs = np.nonzero(self.cut[iy : iy + ih, ix : ix + iw] == rarest)
        self.key, self.key_at = int(rarest), (int(ys[0]), int(xs[0]))
        ys, xs = np.nonzero(self.cut[iy : iy + ih, ix : ix + iw] != ground)
        pick = np.linspace(0, len(ys) - 1, 12).astype(int)
        self.checks = [(int(ys[i]), int(xs[i]), int(self.cut[iy + ys[i], ix + xs[i]])) for i in pick]

    def find(self, pic: np.ndarray) -> list[Box]:
        """Everything in the picture that looks like it."""
        return self._find_solid(pic) if self.shape else self._find_picture(pic)

    def _find_picture(self, pic: np.ndarray) -> list[Box]:
        height, width = pic.shape
        ix, iy, w, h = self.inner
        ys, xs = np.divmod(np.flatnonzero(pic == self.key), width)
        ys, xs = ys - self.key_at[0], xs - self.key_at[1]
        fits = (ys >= 0) & (xs >= 0) & (ys + h <= height) & (xs + w <= width)
        ys, xs = ys[fits], xs[fits]
        for dy, dx, colour in self.checks:
            same = pic[ys + dy, xs + dx] == colour
            ys, xs = ys[same], xs[same]
        return [
            (x, y, w, h) for y, x in zip(ys[:CANDIDATES].tolist(), xs[:CANDIDATES].tolist()) if self._same(pic, x, y)
        ]

    def _same(self, pic: np.ndarray, x: int, y: int) -> bool:
        """The very same picture at x, y, as far as the window goes."""
        x, y = x - self.inner[0], y - self.inner[1]
        cut = self.cut[max(0, -y) : pic.shape[0] - y, max(0, -x) : pic.shape[1] - x]
        return np.array_equal(pic[max(0, y) : max(0, y) + cut.shape[0], max(0, x) : max(0, x) + cut.shape[1]], cut)

    def _find_solid(self, pic: np.ndarray) -> list[Box]:
        _, _, w, h = self.box
        filled = pic == self.fill
        runs = _runs(filled)
        # Nearly always it is as large as it was, and that is quick to tell on
        # a page full of its colour. Another size only when there is no such.
        same = self._solids(pic, filled, runs, 1, 1)
        return same or self._solids(pic, filled, runs, max(2, int(w * GROWS)), max(2, int(h * GROWS)))

    def _solids(self, pic: np.ndarray, filled: np.ndarray, runs: tuple, slack_w: int, slack_h: int) -> list[Box]:
        _, _, w, h = self.box
        rows, starts, ends = runs
        size = ends - starts
        keep = (size >= w - slack_w) & (size <= w + slack_w)
        rows, starts, ends = rows[keep], starts[keep], ends[keep]
        out: list[Box] = []
        for _ in range(CANDIDATES):
            if not len(rows):
                break
            y, x0, x1 = int(rows[0]), int(starts[0]), int(ends[0])
            top, side = max(0, y - h - slack_h - 1), max(0, x0 - slack_w - 2)
            part = filled[top : y + h + slack_h + 2, side : x1 + slack_w + 2]
            fx, fy, fw, fh = _extent(part, y - top, x0 - side, x1 - side)
            box = (side + fx, top + fy, fw, fh)
            if abs(fw - w) <= slack_w and abs(fh - h) <= slack_h and self._same_shape(pic, filled, box):
                out.append(box)
            rest = (rows >= box[1] + fh) | (rows < box[1]) | (starts >= box[0] + fw) | (ends <= box[0])
            rest[0] = False
            rows, starts, ends = rows[rest], starts[rest], ends[rest]
        return out

    def _same_shape(self, pic: np.ndarray, filled: np.ndarray, box: Box) -> bool:
        assert self.shape
        _, _, w, h = box
        _, _, w0, h0 = self.box
        # What is drawn on it must be the same to the pixel: a label that
        # differs in one letter is another button.
        there, first = _shape(pic, filled, box), self.shape
        if (there.ink is None) != (first.ink is None):
            return False
        if first.ink is not None and not np.array_equal(there.ink, first.ink):
            return False
        row = np.arange(h) * h0 // h
        slack = 1 if (w, h) == (w0, h0) else max(1.5, 0.08 * w)
        off = np.maximum(abs(there.left - first.left[row] * w / w0), abs(there.right - first.right[row] * w / w0))
        return bool(off.max() <= slack)


def _extent(filled: np.ndarray, y: int, x0: int, x1: int) -> Box:
    """The box of the shape that the run x0..x1 in row y belongs to."""
    top, bottom = _stretch(filled[:, x0:x1].any(1), y)
    left, right = _stretch(filled[top:bottom].any(0), (x0 + x1) // 2)
    return left, top, right - left, bottom - top


def aim(box: Box, last: tuple[float, float], apart: tuple[int, int]) -> tuple[int, int] | None:
    """Where to press: near the middle, but further from the last press than
    two clicks may be apart to count as a double click. None when the control
    is too small for that."""
    x, y, w, h = box
    cx, cy = x + w // 2, y + h // 2
    dx, dy = apart[0] + 1, apart[1] + 1
    for px, py in ((cx, cy), (cx + dx, cy), (cx - dx, cy), (cx, cy + dy), (cx, cy - dy)):
        inside = x + 2 <= px < x + w - 2 and y + 2 <= py < y + h - 2
        if inside and (abs(px - last[0]) > apart[0] or abs(py - last[1]) > apart[1]):
            return px, py
    return None


def _around(box: Box, area: Box, scale: int) -> Box:
    """The part of the screen where the answer to a press on `box` may show."""
    x, y, w, h = (v // scale for v in box)
    m = min(MARGIN[1], max(MARGIN[0], 3 * h) // scale)
    x0, y0 = max(0, x - m), max(0, y - m)
    return area[0] + x0, area[1] + y0, min(area[2], x + w + m) - x0, min(area[3], y + h + m) - y0


def _part(pic: np.ndarray, part: Box, area: Box, scale: int) -> np.ndarray:
    x, y, w, h = (part[0] - area[0]) * scale, (part[1] - area[1]) * scale, part[2] * scale, part[3] * scale
    return pic[y : y + h, x : x + w].copy()


def chase(
    picture,
    box: Box,
    area: Box,
    window: int,
    left: int,
    grab: Callable[[int, int, int, int], object],
    press: Callable[[int, int], object],
    front: Callable[[], int],
    stop: Callable[[], bool],
    *,
    allowed: bool,
    pressed_at: tuple[float, float],
    apart: tuple[int, int] = (4, 4),
    double_s: float = 0.5,
    most: int = MOST,
    most_s: float = MOST_S,
    clock: Callable[[], float] = time.perf_counter,
    sleep: Callable[[float], None] = time.sleep,
) -> Chased:
    """Press the thing in `box` `left` more times, wherever it goes.

    `picture` shows `area`, the inside of `window`, and must come from `grab`
    (or be as exact: no JPEG, not scaled). `box`, `area` and `pressed_at`,
    where the first press went, are in the units `grab` and `press` take.

    `press` may return False for "something else lies there": then nothing was
    pressed. `apart` and `double_s` are the system's double click."""
    out = Chased()
    start = clock()

    def end(why: str) -> Chased:
        out.why = why
        return out

    if not allowed:
        return end("refused")
    if left <= 0:
        return end("done")
    if stop():
        return end("stopped")
    try:
        pic = pixels(picture)
        scale = pic.shape[1] // max(1, area[2])  # pixels per unit: 2 on most Mac screens
        if not scale or pic.shape != (area[3] * scale, area[2] * scale):
            raise ValueError("the picture does not show the area")
        look = Look(pic, ((box[0] - area[0]) * scale, (box[1] - area[1]) * scale, box[2] * scale, box[3] * scale))
    except ValueError:
        return end("plain")
    reach = (apart[0] * scale, apart[1] * scale)
    last = ((pressed_at[0] - area[0]) * scale, (pressed_at[1] - area[1]) * scale)
    # The press whose answer is awaited: where, what was there, and since when.
    where = _around(look.box, area, scale)
    before = _part(pic, where, area, scale)
    whole = np.empty_like(pic)
    asked_at = seen = start
    ours = False  # it was made here, not the first one

    while True:
        if stop():
            return end("stopped")
        if front() != window:
            return end("front")
        now = clock()
        if now - start > most_s:
            return end("limit")
        try:
            if before is not None:
                # Until the press shows, only the place it went to: a small
                # picture takes a fraction of the time of the whole window.
                if np.array_equal(pixels(grab(*where)), before):
                    if now - asked_at > ANSWER_S:
                        return end("unchanged")
                    sleep(PAUSE_S)
                    continue
                before, seen = None, now
                out.landed += ours
                if out.landed >= left:
                    return end("done")
            pic = pixels(grab(*area), whole)
        except Exception:
            return end("failed")
        if pic.shape != whole.shape:
            return end("failed")
        if out.sent >= most:
            return end("limit")
        found = look.find(pic)
        spot = next((p for p in (aim(b, last, reach) for b in found) if p), None)
        if found and spot is None and clock() - asked_at > double_s:
            x, y, w, h = found[0]  # too small to vary the point, but late enough for a click of its own
            spot = x + w // 2, y + h // 2
        if spot is None:
            if found:
                seen = now
            elif now - seen > GONE_S:
                return end("gone")
            sleep(PAUSE_S)
            continue
        target = next(b for b in found if b[0] <= spot[0] < b[0] + b[2] and b[1] <= spot[1] < b[1] + b[3])
        # The last look before the press: finding took a moment.
        if stop():
            return end("stopped")
        if front() != window:
            return end("front")
        at = clock()
        try:
            hit = press(area[0] + spot[0] // scale, area[1] + spot[1] // scale)
        except Exception:
            return end("failed")
        if hit is False:
            if now - seen > GONE_S:
                return end("gone")
            sleep(PAUSE_S)
            continue
        out.sent += 1
        out.times.append(at - start)
        where = _around(target, area, scale)
        before, last, asked_at, seen, ours = _part(pic, where, area, scale), spot, at, now, True


class WindowHands:
    """The grab, press and front of `chase` for one window on Windows. Make it
    and use it in the same thread. `area` is the inside of the window."""

    def __init__(self, hwnd: int, button: str = "left"):
        import ctypes
        from ctypes import wintypes

        import mss

        from ..act import windows as act

        self.hwnd, self._act, self._backend, self._mss = hwnd, act, act.WindowsBackend(), mss.MSS()
        self._buttons = [act._mouse_input(act.BUTTON_DOWN[button]), act._mouse_input(act.BUTTON_UP[button])]
        self._u = u = ctypes.WinDLL("user32", use_last_error=True)
        self._rect, self._point, self._ref = wintypes.RECT, wintypes.POINT, ctypes.byref
        u.GetForegroundWindow.restype = u.WindowFromPoint.restype = u.GetAncestor.restype = wintypes.HWND
        u.WindowFromPoint.argtypes = [wintypes.POINT]
        u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        self.apart = (u.GetSystemMetrics(36), u.GetSystemMetrics(37))  # SM_CXDOUBLECLK, SM_CYDOUBLECLK
        self.double_s = u.GetDoubleClickTime() / 1000
        self.area = self._inside()

    def _inside(self) -> Box:
        r, p = self._rect(), self._point(0, 0)
        self._u.GetClientRect(self.hwnd, self._ref(r))
        self._u.ClientToScreen(self.hwnd, self._ref(p))
        return p.x, p.y, r.right, r.bottom

    def front(self) -> int:
        """The window in front; 0 when it is this one but it moved or changed size."""
        front = int(self._u.GetForegroundWindow() or 0)
        return 0 if front == self.hwnd and self._inside() != self.area else front

    def grab(self, x: int, y: int, w: int, h: int):
        return self._mss.grab({"left": x, "top": y, "width": w, "height": h})

    def press(self, x: int, y: int) -> bool:
        """Move, down and up in one go, so nothing of the user's comes between.
        False when another window lies over this one there."""
        if int(self._u.GetAncestor(self._u.WindowFromPoint(self._point(x, y)), 2) or 0) != self.hwnd:  # GA_ROOT
            return False
        self._backend._dispatch([*self._backend._move_inputs(x, y), *self._buttons])
        return True

    def close(self) -> None:
        self._mss.close()
