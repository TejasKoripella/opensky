"""Words read off the screen, for windows that do not say what is in them.

Some apps (games, drawings on a canvas, some chat apps) give Windows no names
for their buttons, so `tap "Play"` finds nothing. Then the words in the
picture stand in: each becomes an element like the ones uia.py makes, with a
role of its own, "word". A real control always comes first (brain/ahead.py).

All of it happens on this computer, and what was read is never logged. A read
runs on a thread of its own, at most three a second; `look` never waits for
one. It answers with what is known and still on the screen.
"""

from __future__ import annotations

import io
import sys
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from PIL import Image, ImageChops

from ..brain.ahead import WORD_ROLE
from ..elements import SECURE_ROLES, element_name

FEW = 8  # a window with fewer names than this is read
EVERY_S = 1 / 3
MAX_WORDS = 120
CHANGED = 48  # of 255: more than JPEG makes of the same picture
# A control this many times as tall as the word is what the word is in (a page,
# a list, a drawing), not what it is written on.
AROUND = 4.0

Label = tuple[str, float, float, float, float]  # text, left, top, right, bottom
Engine = Callable[[Image.Image], list[Label]]
Rect = tuple[int, int, int, int]


def few_names(controls: Iterable[dict] | None) -> bool:
    """Whether a window says too little about itself to work by name."""
    return sum(1 for e in controls or () if element_name(e)) < FEW


def with_words(controls: list[dict] | None, words: Iterable[dict]) -> list[dict]:
    """The controls, then the words that are on none of them. What stands in a
    text or password field is somebody's text, not a name."""
    controls = list(controls or ())
    out = []
    for w in words:
        cx, cy = w["x"] + w["w"] / 2, w["y"] + w["h"] / 2
        for e in controls:
            if not (e["x"] <= cx < e["x"] + e["w"] and e["y"] <= cy < e["y"] + e["h"]):
                continue
            if e.get("role") in SECURE_ROLES or element_name(e) and e["h"] <= AROUND * w["h"]:
                break
            if e.get("role") in ("AXTextField", "AXComboBox"):
                break
        else:
            out.append(w)
    return controls + out[:MAX_WORDS]


def labels(words: Iterable[Label]) -> list[Label]:
    """Words on one line into names: "Save as" is one, "File   Edit" is two."""
    out: list[Label] = []
    for text, x0, y0, x1, y1 in words:
        if out:
            t, a, b, c, d = out[-1]
            tall = max(y1 - y0, d - b)
            if min(y1, d) - max(y0, b) > 0.4 * min(y1 - y0, d - b) and -0.3 * tall <= x0 - c <= 0.75 * tall:
                out[-1] = (f"{t} {text}", a, min(b, y0), x1, max(d, y1))
                continue
        out.append((text, x0, y0, x1, y1))
    return out


def to_word(label: Label, at: tuple[float, float], scale: float, frame: tuple[int, int]) -> dict | None:
    """One label in the screenshot's pixels. `at` is the picture's corner in
    screen pixels from the display's, `scale` screenshot pixels per one."""
    text, left, top, right, bottom = label
    text = " ".join(text.split())[:200]
    x0, y0 = max(0, round((left + at[0]) * scale)), max(0, round((top + at[1]) * scale))
    x1, y1 = min(frame[0], round((right + at[0]) * scale)), min(frame[1], round((bottom + at[1]) * scale))
    if not any(c.isalnum() for c in text) or x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return {"role": WORD_ROLE, "title": text, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


# ------------------------------------------------------------------ recognizers
def windows_engine() -> Engine | None:
    """Windows' own recognizer (Windows.Media.Ocr, the `words` extra). None:
    not Windows, not installed, or no language here that it can read."""
    if sys.platform != "win32":
        return None
    from winrt.runtime import ApartmentType, init_apartment

    try:
        init_apartment(ApartmentType.MULTI_THREADED)
    except (OSError, RuntimeError):
        pass  # this thread has joined already
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        return None
    largest = int(OcrEngine.max_image_dimension)

    def read(image: Image.Image) -> list[Label]:
        # It is made for print: the small letters of a window at 100 % need to be larger.
        k = min(2.0 if max(image.size) <= 2000 else 1.0, largest / max(image.size))
        if k != 1:
            image = image.resize((round(image.width * k), round(image.height * k)), Image.Resampling.BICUBIC)
        data = image.convert("RGBA").tobytes("raw", "BGRA")
        bitmap = SoftwareBitmap.create_copy_from_buffer(data, BitmapPixelFormat.BGRA8, image.width, image.height)
        out: list[Label] = []
        for line in engine.recognize_async(bitmap).get().lines:
            boxes = [(w.text, w.bounding_rect) for w in line.words]
            out += labels((t, r.x / k, r.y / k, (r.x + r.width) / k, (r.y + r.height) / k) for t, r in boxes)
        return out

    return read


def open_engine() -> Engine | None:
    """The first recognizer that works here."""
    from . import words_onnx

    for make in (windows_engine, words_onnx.engine):
        try:
            if (engine := make()) is not None:
                return engine
        except Exception:
            continue
    return None


def grab(rect: Rect) -> Image.Image | None:
    """This part of the desktop in the screen's own pixels: a screenshot for
    the model is smaller, and small letters are lost in it."""
    if sys.platform != "win32":
        return None
    from PIL import ImageGrab

    return ImageGrab.grab(rect, include_layered_windows=True, all_screens=True).convert("RGB")


class Words:
    def __init__(
        self,
        open_engine: Callable[[], Engine | None] = open_engine,
        grab: Callable[[Rect], Image.Image | None] = grab,
    ) -> None:
        self._open, self._grab = open_engine, grab
        self._engine: Engine | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        self._reading: Future | None = None
        self._started = float("-inf")
        self._gray: tuple[int, Image.Image] | None = None  # the newest frame, seq and picture
        # What was read: the frame's seq, its picture, the window's place, the words.
        self._known: tuple[int, Image.Image, Rect | None, list[dict]] | None = None
        self.unavailable = False  # nothing here can read; not tried again

    def look(self, frame: Any, window: Rect | None = None) -> list[dict]:
        """The words on this frame as far as they are known, at once. `window`
        is the part of the desktop to read (screen pixels, left, top, right,
        bottom); without it, the whole frame. Ask again for the rest."""
        with self._lock:
            if self.unavailable:
                return []
            if self._gray is None or self._gray[0] != frame.seq:
                self._gray = (frame.seq, Image.open(io.BytesIO(frame.jpeg)).convert("L"))
            gray, known = self._gray[1], self._known
            same = known is not None and known[0] == frame.seq and known[2] == window
            idle = self._reading is None or self._reading.done()
            if not same and idle and time.monotonic() - self._started >= EVERY_S:
                self._started = time.monotonic()
                if self._pool is None:
                    self._pool = ThreadPoolExecutor(1, thread_name_prefix="freefall-words")
                self._reading = self._pool.submit(self._read, frame, gray, window)
        if known is None or known[2] != window or known[1].size != gray.size:
            return []
        if known[0] == frame.seq:
            return list(known[3])
        # Words that look the same as when they were read are still there.
        diff = ImageChops.difference(known[1], gray)
        return [
            w
            for w in known[3]
            if diff.crop((w["x"], w["y"], w["x"] + w["w"], w["y"] + w["h"])).getextrema()[1] < CHANGED
        ]

    def _read(self, frame: Any, gray: Image.Image, window: Rect | None) -> None:
        try:
            if self._engine is None and (engine := self._open()) is None:
                self.unavailable = True
                return
            self._engine = self._engine or engine
            size, d = (frame.width, frame.height), frame.display
            image = self._grab(window) if window is not None and d is not None else None
            if image is not None:
                at, scale = (window[0] - d.x, window[1] - d.y), frame.width / d.width_pt
            else:
                image, at, scale = Image.open(io.BytesIO(frame.jpeg)).convert("RGB"), (0, 0), 1.0
            found = [w for label in self._engine(image) if (w := to_word(label, at, scale, size)) is not None]
            self._known = (frame.seq, gray, window, found)
        except Exception:
            pass  # the window went away; the next look starts another read
