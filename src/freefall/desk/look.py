"""How the Windows panel looks: colours, letters, the Drop and the small signs.

Pillow draws everything, so the panel is the same at any scaling and can be
looked at without Windows (scripts/panel_shots.py). Shapes and letters are
drawn a few times larger and averaged down, which leaves no jagged edges.

Colours, the Drop and its states come from the Mac app (UI/Theme.swift).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

RGB = tuple[int, int, int]
OVER = 8  # shapes are drawn this much larger
TYPE_OVER = 4  # letters need less: the font engine smooths them too


def rgb(value: str) -> RGB:
    return int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16)


def mix(a: RGB, b: RGB, t: float) -> RGB:
    """`a` with a share `t` of `b`."""
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))  # type: ignore[return-value]


def contrast(a: RGB, b: RGB) -> float:
    """WCAG's contrast ratio, 1 to 21."""

    def light(c: RGB) -> float:
        v = [x / 255 / 12.92 if x <= 10 else ((x / 255 + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]

    hi, lo = sorted((light(a), light(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# --------------------------------------------------------------------- colours
@dataclass(frozen=True)
class Theme:
    """Every text colour has at least 4.5:1 on the surfaces it is used on."""

    dark: bool
    surface: RGB
    sunken: RGB  # the text box, the list of models
    raised: RGB  # buttons and keycaps
    raised_hot: RGB  # ... under the pointer
    line: RGB
    edge: tuple[RGB, float]  # the hairline around the panel, and how strong
    ink: RGB
    ink2: RGB
    ink3: RGB
    accent: RGB
    accent_ink: RGB  # the accent as text
    button: RGB
    button_hot: RGB
    on_button: RGB
    amber: RGB
    amber_ink: RGB
    red: RGB
    red_ink: RGB
    green: RGB
    green_ink: RGB
    shadow: float


DARK = Theme(
    dark=True,
    surface=rgb("#1D1F26"),
    sunken=rgb("#14161B"),
    raised=rgb("#2B2E38"),
    raised_hot=rgb("#373B47"),
    line=rgb("#30333D"),
    edge=(rgb("#FFFFFF"), 0.12),
    ink=rgb("#F3F4F7"),
    ink2=rgb("#A9AEBA"),
    ink3=rgb("#9095A2"),
    accent=rgb("#FF7246"),
    accent_ink=rgb("#FF8A63"),
    button=rgb("#FF7246"),
    button_hot=rgb("#FF8A63"),
    on_button=rgb("#1B0C05"),
    amber=rgb("#FFBB2E"),
    amber_ink=rgb("#FFC957"),
    red=rgb("#FF5577"),
    red_ink=rgb("#FF7A95"),
    green=rgb("#38C98B"),
    green_ink=rgb("#5AD8A2"),
    shadow=0.50,
)
LIGHT = Theme(
    dark=False,
    surface=rgb("#FFFFFF"),
    sunken=rgb("#F3F4F6"),
    raised=rgb("#EFF0F3"),
    raised_hot=rgb("#E3E5EA"),
    line=rgb("#E4E6EA"),
    edge=(rgb("#15171C"), 0.13),
    ink=rgb("#15171C"),
    ink2=rgb("#565C68"),
    ink3=rgb("#636975"),
    accent=rgb("#FF6233"),
    accent_ink=rgb("#BF3A10"),
    button=rgb("#C93C12"),
    button_hot=rgb("#B23309"),
    on_button=rgb("#FFFFFF"),
    amber=rgb("#F2A600"),
    amber_ink=rgb("#7D5200"),
    red=rgb("#E3365A"),
    red_ink=rgb("#B81D41"),
    green=rgb("#1FA971"),
    green_ink=rgb("#0F7049"),
    shadow=0.24,
)
# The Drop from its tip to its belly.
SHADES: dict[str, tuple[RGB, RGB, RGB]] = {
    "orange": (rgb("#FF9C73"), rgb("#FF7246"), rgb("#F0582B")),
    "amber": (rgb("#FFCE66"), rgb("#FFB72B"), rgb("#E59A0C")),
    "red": (rgb("#FF7F98"), rgb("#F2496C"), rgb("#D9335A")),
    "green": (rgb("#62DDA8"), rgb("#2FBE82"), rgb("#17986A")),
    "grey": (rgb("#A9AEBA"), rgb("#868C99"), rgb("#6B717E")),
}
SKY = {  # from high up (cool) to the horizon (warm), as in the Mac app's first start
    False: ("#8DB3EC", "#C9D3EA", "#F6C9A8", "#F4A27C"),
    True: ("#22335C", "#4A4F78", "#A7685F", "#D9764F"),
}


# --------------------------------------------------------------------- letters
FACES = (  # regular and semibold; the first pair that is on this computer
    ("SegUIVar.ttf", "SegUIVar.ttf"),  # Windows 11
    ("segoeui.ttf", "seguisb.ttf"),
    ("OpenSans[wdth,wght].ttf", "OpenSans[wdth,wght].ttf"),  # a stand-in, a little wider
    ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
)
# For letters the first font does not have.
MORE_FACES = (
    "Nirmala.ttc", "Nirmala.ttf", "YuGothM.ttc", "msyh.ttc", "malgun.ttf", "LeelawUI.ttf", "seguisym.ttf", "seguiemj.ttf",
    "NotoSansCJK-Regular.ttc", "FreeSans.ttf", "DejaVuSans.ttf",
)  # fmt: skip
SURE = "–—‘’“”•…€™×"  # in every one of FACES


class Type:
    """Lines of text as smooth masks.

    Pillow puts letters on whole pixels, which looks uneven at 100 %. Here a
    line is drawn larger and averaged down, so letters stand where the font
    wants them. Sizes are even numbers of pixels: Segoe's small letters are
    half its size tall, so their tops land on a pixel and stay sharp.
    """

    def __init__(self, scale: float, dark: bool, faces: tuple[str, str] | None = None):
        self.scale, self.faces = scale, faces or first_faces()
        # Averaged-down letters are a little thin; more so when light on dark.
        lift = 0.80 if dark else 0.86
        self._lift = [round(255 * (i / 255) ** lift) for i in range(256)]
        self.width = lru_cache(4096)(self._width)
        self.mask = lru_cache(1024)(self._mask)
        self._face = lru_cache(64)(self._load)
        self._has = lru_cache(4096)(self._can_draw)

    def px(self, size: float) -> int:
        return 2 * max(4, math.floor(size * self.scale / 2 + 0.5))

    def _load(self, name: str, px: int, bold: bool) -> ImageFont.FreeTypeFont:
        try:
            face = ImageFont.truetype(name, px * TYPE_OVER, layout_engine=ImageFont.Layout.BASIC)
        except OSError:
            return ImageFont.load_default(px * TYPE_OVER)  # type: ignore[return-value]
        if name in ("SegUIVar.ttf", "OpenSans[wdth,wght].ttf"):
            # The optical size is in points at 100 %: small text gets sturdier letters.
            points = px / self.scale * 0.75
            want = {b"Weight": 600 if bold else 400, b"Optical Size": points, b"Optical size": points}
            axes = face.get_variation_axes()
            face.set_variation_by_axes([want.get(a["name"], a["default"]) for a in axes])
        return face

    def _can_draw(self, name: str, letter: str) -> bool:
        face = self._face(name, 12, False)
        return bytes(face.getmask(letter)) != bytes(face.getmask("\U0010ffff"))

    def _runs(self, text: str, px: int, bold: bool) -> list[tuple[str, ImageFont.FreeTypeFont]]:
        """The text cut where another font must take over."""
        first = self.faces[bold]
        runs: list[list[str]] = []
        for letter in text:
            name = first
            if letter > "ɏ" and letter not in SURE and not self._has(first, letter):
                name = next((f for f in more_faces() if self._has(f, letter)), first)
            if runs and (runs[-1][1] == name or letter == " "):
                runs[-1][0] += letter
            else:
                runs.append([letter, name])
        return [(part, self._face(name, px, bold)) for part, name in runs]

    def _width(self, text: str, size: float, bold: bool = False) -> float:
        """In pixels of the screen."""
        return sum(face.getlength(part) for part, face in self._runs(text, self.px(size), bold)) / TYPE_OVER

    def _mask(self, text: str, size: float, bold: bool = False) -> tuple[Image.Image, int, int] | None:
        """The line, and where its top left corner is seen from the start of the baseline."""
        runs, at, boxes = self._runs(text, self.px(size), bold), 0.0, []
        for part, face in runs:
            x0, y0, x1, y1 = face.getbbox(part, anchor="ls")
            boxes.append((at + x0, y0, at + x1, y1))
            at += face.getlength(part)
        if not boxes:
            return None
        left, top = (math.floor(min(b[i] for b in boxes) / TYPE_OVER) for i in (0, 1))
        right, bottom = (math.ceil(max(b[i] for b in boxes) / TYPE_OVER) for i in (2, 3))
        if right <= left or bottom <= top:
            return None
        big = Image.new("L", ((right - left) * TYPE_OVER, (bottom - top) * TYPE_OVER))
        pen, at = ImageDraw.Draw(big), 0.0
        for part, face in runs:
            pen.text((at - left * TYPE_OVER, -top * TYPE_OVER), part, fill=255, font=face, anchor="ls")
            at += face.getlength(part)
        return big.reduce(TYPE_OVER).point(self._lift), left, top

    def cut(self, text: str, size: float, room: float, bold: bool = False) -> str:
        """The text, or its start and an ellipsis when it does not fit."""
        if self.width(text, size, bold) <= room:
            return text
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            low, high = (middle, high) if self.width(text[:middle] + "…", size, bold) <= room else (low, middle - 1)
        kept = text[:low]
        head, space, tail = kept.rpartition(" ")
        if space and len(tail) < 3 and low < len(text) and text[low] != " ":
            kept = head  # one or two letters of a word say nothing
        return kept.rstrip(" ,.;:–-“\"'(") + "…"

    def _fits(self, word: str, size: float, room: float, bold: bool) -> int:
        """How many letters of `word` fit in `room`. Looks at little more than
        a line of it, however long it is: this runs while the panel waits."""
        low, high = 0, min(64, len(word))
        while self.width(word[:high], size, bold) <= room:
            if high == len(word):
                return high
            low, high = high, min(2 * high, len(word))
        high -= 1
        while low < high:
            middle = (low + high + 1) // 2
            low, high = (middle, high) if self.width(word[:middle], size, bold) <= room else (low, middle - 1)
        return low

    def _broken(self, text: str, size: float, room: float, bold: bool) -> Iterator[str]:
        """The text in as many lines as it takes."""
        for paragraph in text.splitlines():
            line = ""
            for word in paragraph.split():
                while (fits := self._fits(word, size, room, bold)) < len(word):  # a long address
                    if line:
                        yield line
                    fits = max(1, fits)
                    yield word[:fits]
                    line, word = "", word[fits:]
                if line and self.width(f"{line} {word}", size, bold) > room:
                    yield line
                    line = word
                else:
                    line = f"{line} {word}".strip()
            if line:
                yield line

    def wrap(self, text: str, size: float, room: float, most: int, bold: bool = False) -> list[str]:
        """At most `most` lines; what does not fit ends in an ellipsis."""
        lines: list[str] = []
        for line in self._broken(text, size, room, bold):
            lines.append(line)
            if len(lines) > most and self.width(" ".join(lines[most - 1 :]), size, bold) > room:
                break  # the last line is full: nothing after this is seen
        if len(lines) > most:
            lines = [*lines[: most - 1], self.cut(" ".join(lines[most - 1 :]), size, room, bold)]
        return lines


@lru_cache(1)
def first_faces() -> tuple[str, str]:
    for pair in FACES:
        try:
            for name in pair:
                ImageFont.truetype(name, 12)
        except OSError:
            continue
        return pair
    return ("", "")  # Pillow brings one of its own


@lru_cache(1)
def more_faces() -> tuple[str, ...]:
    found = []
    for name in MORE_FACES:
        try:
            ImageFont.truetype(name, 12)
        except OSError:
            continue
        found.append(name)
    return tuple(found)


# ---------------------------------------------------------------------- shapes
def _large(w: float, h: float) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    big = Image.new("L", (math.ceil(w) * OVER, math.ceil(h) * OVER))
    return big, ImageDraw.Draw(big)


@lru_cache(256)
def _corner(size: int, r: float) -> Image.Image:
    big, pen = _large(size, size)
    pen.ellipse((0, 0, 2 * r * OVER - 1, 2 * r * OVER - 1), fill=255)
    return big.reduce(OVER)


def sheet(w: int, h: int, r: float) -> Image.Image:
    """A filled box with round corners; for the panel itself, whose size
    changes too often to keep each one."""
    out = Image.new("L", (w, h), 255)
    r = min(r, w / 2, h / 2)
    corner = min(math.ceil(r), w // 2, h // 2)
    if corner <= 0:
        return out
    tile = _corner(corner, r)
    out.paste(tile, (0, 0))
    out.paste(tile.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (w - corner, 0))
    out.paste(tile.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (0, h - corner))
    out.paste(tile.transpose(Image.Transpose.ROTATE_180), (w - corner, h - corner))
    return out


pill = lru_cache(512)(sheet)  # buttons, signs and bars come back again and again


@lru_cache(256)
def outline(w: int, h: int, r: float, thick: float) -> Image.Image:
    """The edge of `pill`, drawn inside it."""
    t = max(1, round(thick))
    if w <= 2 * t or h <= 2 * t:
        return pill(w, h, r)
    hole = Image.new("L", (w, h))
    hole.paste(pill(w - 2 * t, h - 2 * t, max(0.0, r - t)), (t, t))
    return ImageChops.subtract(pill(w, h, r), hole)


@lru_cache(512)
def ring(d: int, thick: float, start: float = 0.0, sweep: float = 360.0, fade: bool = False) -> Image.Image:
    """Part of a circle with round ends; degrees run clockwise from the top.
    `fade`: strong at the end, gone at the start, like a comet."""
    big, pen = _large(d, d)
    t, size = thick * OVER, d * OVER
    r = (size - t) / 2
    if sweep >= 360 and not fade:
        pen.ellipse((0, 0, size - 1, size - 1), fill=255)
        pen.ellipse((t, t, size - 1 - t, size - 1 - t), fill=0)
        return big.reduce(OVER)
    parts = max(1, round(sweep / 5)) if fade else 1
    for i in range(parts):
        a, b = start + sweep * i / parts, start + sweep * (i + 1) / parts
        shade = round(255 * ((i + 1) / parts) ** 1.5)
        pen.arc((0, 0, size - 1, size - 1), a - 90.6, b - 90, fill=shade, width=round(t))
    for angle, shade in ((start, 0 if fade else 255), (start + sweep, 255)):
        if shade:
            x, y = size / 2 + r * math.sin(math.radians(angle)), size / 2 - r * math.cos(math.radians(angle))
            pen.ellipse((x - t / 2, y - t / 2, x + t / 2, y + t / 2), fill=shade)
    return big.reduce(OVER)


@lru_cache(64)
def soft(w: int, h: int, r: float, blur: float, room: int) -> Image.Image:
    """A blurred box with round corners and `room` around it, for shadows."""
    k = 4 if blur >= 6 else 2 if blur >= 3 else 1  # a wide blur is as good at a quarter of the size
    small = Image.new("L", ((w + 2 * room) // k + 1, (h + 2 * room) // k + 1))
    ImageDraw.Draw(small).rounded_rectangle((room / k, room / k, (room + w) / k, (room + h) / k), r / k, fill=255)
    small = small.filter(ImageFilter.GaussianBlur(blur / k))
    grown = small if k == 1 else small.resize((small.width * k, small.height * k), Image.Resampling.BICUBIC)
    return grown.crop((0, 0, w + 2 * room, h + 2 * room))


class Shadow:
    """The panel's shadow at any size, put together from nine pieces of one."""

    def __init__(self, scale: float, r: float, strength: float):
        self.room = round(44 * scale)
        self.drop = round(10 * scale)  # the light comes from above
        self.side = side = self.room + math.ceil(r) + round(30 * scale)
        size = 2 * (side - self.room) + 8
        near = soft(size, size, r, 2.5 * scale, self.room).point([round(i * strength * 0.42) for i in range(256)])
        far = soft(size, size, r, 15 * scale, self.room).point([round(i * strength * 0.72) for i in range(256)])
        self.one = Image.new("L", near.size)
        self.one.paste(near, (0, round(1.5 * scale)))
        lower = Image.new("L", near.size)
        lower.paste(far, (0, self.drop))
        self.one = ImageChops.lighter(self.one, lower)

    def at(self, w: int, h: int) -> Image.Image:
        """For a panel of this size, with `room` on every side."""
        one, n, wide, tall = self.one, self.one.width, w + 2 * self.room, h + 2 * self.room
        cx, cy = min(self.side, wide // 2), min(self.side, tall // 2)
        out = Image.new("L", (wide, tall))
        # The far pieces are what is left of an odd size, so nothing stays empty.
        rows = ((0, cy, 0), (n - min(self.side, tall - cy), n, tall - min(self.side, tall - cy)))
        columns = ((0, cx, 0), (n - min(self.side, wide - cx), n, wide - min(self.side, wide - cx)))
        for y0, y1, top in rows:
            for x0, x1, left in columns:
                out.paste(one.crop((x0, y0, x1, y1)), (left, top))
            if (gap := columns[1][2] - cx) > 0:
                out.paste(one.crop((n // 2, y0, n // 2 + 1, y1)).resize((gap, y1 - y0)), (cx, top))
        if (gap := rows[1][2] - cy) > 0:
            for x0, x1, left in columns:
                out.paste(one.crop((x0, n // 2, x1, n // 2 + 1)).resize((x1 - x0, gap)), (left, cy))
        return out


@lru_cache(32)
def glow(d: int) -> Image.Image:
    """Light that fades from the middle to nothing."""
    n = 64
    values = bytearray(n * n)
    for y in range(n):
        for x in range(n):
            far = math.hypot(x + 0.5 - n / 2, y + 0.5 - n / 2) / (n / 2)
            values[y * n + x] = round(255 * max(0.0, 1 - far) ** 2)
    return Image.frombytes("L", (n, n), bytes(values)).resize((d, d), Image.Resampling.BICUBIC)


@lru_cache(64)
def streak(long: int, thick: float) -> Image.Image:
    """A line of wind at 45 degrees, strong at its lower right end."""
    n = math.ceil(long * 0.71 + thick) + 1
    big, pen = _large(n, n)
    parts, r = 24, thick * OVER / 2
    a, b = r + 1, n * OVER - r - 1
    for i in range(parts):
        x = a + (b - a) * i / (parts - 1)
        pen.ellipse((x - r, x - r, x + r, x + r), fill=round(255 * ((i + 1) / parts) ** 1.4))
        if i:
            back = a + (b - a) * (i - 1) / (parts - 1)
            pen.line((back, back, x, x), fill=round(255 * ((i + 1) / parts) ** 1.4), width=round(2 * r))
    return big.reduce(OVER)


@lru_cache(160)
def wake(d: int, frame: int, frames: int = 40) -> Image.Image:
    """The wind behind the falling Drop, seen through its round window of `d`.
    After `frames` pictures it begins again."""
    k = d / 34
    out = Image.new("L", (d, d))
    # How far beside the Drop, where it begins and ends behind it, how long, when.
    for off, near, far, long, turns, late in (
        (-8.4, 1.0, 16.5, 9, 2, 0.0),
        (8.4, 1.0, 16.5, 9, 2, 0.5),
        (0.0, 9.0, 19.0, 8, 2, 0.25),
        (-12.6, -5.0, 11.0, 7, 1, 0.3),
        (12.6, -5.0, 11.0, 7, 1, 0.8),
    ):
        u = (frame / frames * turns + late) % 1
        along = near + (far - near) * u
        line = streak(max(3, round(long * k)), 2.1 * k).point([round(i * math.sin(math.pi * min(1, u * 1.1)) ** 0.7) for i in range(256)])
        x, y = d / 2 + (off - along) * k * 0.707, d / 2 + (-off - along) * k * 0.707
        spot = Image.new("L", (d, d))
        spot.paste(line, (round(x - line.width / 2), round(y - line.height / 2)))
        out = ImageChops.lighter(out, spot)
    return ImageChops.multiply(out, pill(d, d, d / 2))


@lru_cache(8)
def sky(w: int, h: int, dark: bool) -> Image.Image:
    """High up it is cool, at the horizon warm."""
    stops = [rgb(c) for c in SKY[dark]]
    out = Image.new("RGB", (1, h))
    for y in range(h):
        at = y / max(1, h - 1) * (len(stops) - 1)
        i = min(int(at), len(stops) - 2)
        out.putpixel((0, y), mix(stops[i], stops[i + 1], at - i))
    return out.resize((w, h))


# --------------------------------------------------------------- the small signs
def _stroke(pen: ImageDraw.ImageDraw, k: float, points: list[tuple[float, float]], width: float) -> None:
    """A line with round ends and corners; `points` are on a 24 by 24 grid."""
    at = [(x * k, y * k) for x, y in points]
    r = width * k / 2
    for a, b in zip(at, at[1:]):
        pen.line((a, b), fill=255, width=round(2 * r))
    for x, y in at:
        pen.ellipse((x - r, y - r, x + r, y + r), fill=255)


def _sign_check(pen, k, w):
    _stroke(pen, k, [(5.5, 12.6), (10, 17), (18.6, 7.6)], w)


def _sign_cross(pen, k, w):
    _stroke(pen, k, [(6.5, 6.5), (17.5, 17.5)], w)
    _stroke(pen, k, [(17.5, 6.5), (6.5, 17.5)], w)


def _sign_bang(pen, k, w):
    _stroke(pen, k, [(12, 5), (12, 13)], w * 1.1)
    r = w * 0.72
    pen.ellipse(((12 - r) * k, (18.4 - r) * k, (12 + r) * k, (18.4 + r) * k), fill=255)


def _sign_pause(pen, k, w):
    for x in (8.6, 15.4):
        _stroke(pen, k, [(x, 6.8), (x, 17.2)], w * 1.25)


def _sign_stop(pen, k, w):
    pen.rounded_rectangle((5 * k, 5 * k, 19 * k - 1, 19 * k - 1), 3 * k, fill=255)


def _sign_send(pen, k, w):
    _stroke(pen, k, [(12, 18.6), (12, 5.8)], w)
    _stroke(pen, k, [(6.4, 11.2), (12, 5.6), (17.6, 11.2)], w)


def _sign_mic(pen, k, w):
    pen.rounded_rectangle((8.6 * k, 2.6 * k, 15.4 * k, 14.4 * k), 3.4 * k, fill=255)
    pen.arc((5.2 * k, 5 * k, 18.8 * k, 18.6 * k), 8, 172, fill=255, width=round(w * k))
    _stroke(pen, k, [(12, 18), (12, 21.4)], w)


def _sign_gear(pen, k, w):
    points = []
    for i in range(8):
        middle = i * 45
        for off, r in ((-13.5, 7.5), (-9, 10.2), (9, 10.2), (13.5, 7.5)):
            a = math.radians(middle + off)
            points.append(((12 + r * math.cos(a)) * k, (12 + r * math.sin(a)) * k))
    pen.polygon(points, fill=255)
    pen.ellipse((4.6 * k, 4.6 * k, 19.4 * k, 19.4 * k), fill=255)
    inner = [(x + (12 * k - x) * w * 0.085, y + (12 * k - y) * w * 0.085) for x, y in points]
    r = 7.4 - w * 0.62
    pen.polygon(inner, fill=0)
    pen.ellipse(((12 - r) * k, (12 - r) * k, (12 + r) * k, (12 + r) * k), fill=0)
    pen.ellipse((8.4 * k, 8.4 * k, 15.6 * k, 15.6 * k), fill=255)
    r = 3.6 - w * 0.95
    pen.ellipse(((12 - r) * k, (12 - r) * k, (12 + r) * k, (12 + r) * k), fill=0)


def _sign_screen(pen, k, w):
    pen.rounded_rectangle((2.8 * k, 4 * k, 21.2 * k, 16.8 * k), 2.6 * k, outline=255, width=round(w * k))
    _stroke(pen, k, [(8.4, 20.4), (15.6, 20.4)], w)


def _sign_hand(pen, k, w):
    """A pointer: the arrow every user knows."""
    points = [(5.2, 3.6), (5.2, 18.2), (9.2, 14.8), (11.8, 20.4), (14.6, 19.1), (12.1, 13.6), (17.4, 13.2)]
    _stroke(pen, k, [*points, points[0]], w)


def _sign_shield(pen, k, w):
    _stroke(
        pen,
        k,
        [(12, 2.8), (19.4, 5.6), (19.4, 11.4), (17.6, 16.6), (12, 21), (6.4, 16.6), (4.6, 11.4), (4.6, 5.6), (12, 2.8)],
        w,
    )
    _stroke(pen, k, [(8.6, 11.8), (11.2, 14.4), (15.6, 9.4)], w)


def _sign_bolt(pen, k, w):
    _stroke(pen, k, [(13.4, 2.8), (5.6, 13.4), (11.6, 13.4), (10.4, 21.2), (18.4, 10.4), (12.4, 10.4), (13.4, 2.8)], w)


def _sign_info(pen, k, w):
    _stroke(pen, k, [(12, 11), (12, 18.2)], w)
    r = w * 0.7
    pen.ellipse(((12 - r) * k, (6.2 - r) * k, (12 + r) * k, (6.2 + r) * k), fill=255)


SIGNS: dict[str, Callable] = {n.removeprefix("_sign_"): f for n, f in list(globals().items()) if n.startswith("_sign_")}


@lru_cache(256)
def sign(name: str, px: int, width: float = 2.0) -> Image.Image:
    big, pen = _large(px, px)
    SIGNS[name](pen, px * OVER / 24, width)
    return big.reduce(OVER)


# -------------------------------------------------------------------- the Drop
def _teardrop(k: float, grow: float) -> list[tuple[float, float]]:
    """The Drop on its 28 by 28 box, tip at (3, 3): everything between a point
    and a circle of 9 around (16, 16). `grow` moves its edge outwards."""
    cx, cy, r, tip = 16.0, 16.0, 9.0 + grow, max(0.0, grow)
    tx = ty = 3.0 + max(0.0, -grow) * 2.05 * math.sqrt(0.5)  # an edge moved in moves the tip twice as far
    far, axis = math.hypot(tx - cx, ty - cy), math.atan2(ty - cy, tx - cx)
    open_ = math.acos((r - tip) / far)
    points = []
    for i in range(73):
        a = axis + open_ + (2 * math.pi - 2 * open_) * i / 72
        points.append(((cx + r * math.cos(a)) * k, (cy + r * math.sin(a)) * k))
    for i in range(13):
        a = axis - open_ + 2 * open_ * i / 12
        points.append(((tx + tip * math.cos(a)) * k, (ty + tip * math.sin(a)) * k))
    return points


@lru_cache(4)
def _slope(n: int = 64) -> Image.Image:
    """Dark at the tip's corner, light at the belly's."""
    return Image.frombytes("L", (n, n), bytes(round(255 * (x + y) / (2 * n - 2)) for y in range(n) for x in range(n)))


@lru_cache(512)
def drop(
    px: int,
    shade: str = "orange",
    sign_name: str = "",
    rim: RGB | None = (255, 255, 255),
    tilt: int = 0,
    shine: int = -1,
) -> Image.Image:
    """The Drop in a box of `px`. `tilt` turns it (degrees), `shine` 0 to 23
    is where a band of light is on its way across it."""
    n = px * OVER
    k = n / 28
    body = Image.new("L", (n, n))
    ImageDraw.Draw(body).polygon(_teardrop(k, 0.0 if rim is None else -0.8), fill=255)
    tip, middle, belly = SHADES[shade]
    slope = _slope().resize((n, n), Image.Resampling.BILINEAR)
    fill = Image.composite(
        Image.new("RGB", (n, n), belly),
        Image.new("RGB", (n, n), middle),
        slope.point([max(0, 2 * i - 255) for i in range(256)]),
    )
    fill.paste(tip, mask=slope.point([max(0, 255 - 2 * i) for i in range(256)]))
    gleam = Image.new("L", (n, n))
    ImageDraw.Draw(gleam).ellipse((8 * k, 9.5 * k, 17 * k, 15.5 * k), fill=0 if sign_name else 90)
    fill.paste((255, 255, 255), mask=gleam.rotate(45, center=(12.5 * k, 12.5 * k)))
    if shine >= 0:
        band = Image.new("L", (n, n))
        at = (-6 + 40 * shine / 23) * k
        ImageDraw.Draw(band).rectangle((at - 3 * k, -n, at + 3 * k, 2 * n), fill=205)
        fill.paste((255, 255, 255), mask=band.rotate(-25, center=(at, n / 2)).filter(ImageFilter.GaussianBlur(1.6 * k)))
    if sign_name:
        size = round(13.4 * k)
        fill.paste(
            (255, 255, 255), (round(16 * k) - size // 2, round(16 * k) - size // 2), _sign_large(sign_name, size)
        )
    out = Image.new("RGBA", (n, n), (*(rim or middle), 0))
    if rim is not None:
        edge = Image.new("L", (n, n))
        ImageDraw.Draw(edge).polygon(_teardrop(k, 0.8), fill=255)
        out.putalpha(edge)
    out.paste(fill, mask=body)
    if rim is None:
        out.putalpha(body)
    if tilt:
        out = out.rotate(tilt, Image.Resampling.BILINEAR, center=(14 * k, 14 * k))
    return out.convert("RGBa").reduce(OVER).convert("RGBA")


def _sign_large(name: str, size: int) -> Image.Image:
    big = Image.new("L", (size, size))
    SIGNS[name](ImageDraw.Draw(big), size / 24, 3.6)
    return big


@lru_cache(16)
def drop_shape(px: int) -> Image.Image:
    """Only its outline, filled."""
    big, pen = _large(px, px)
    pen.polygon(_teardrop(px * OVER / 28, 0.0), fill=255)
    return big.reduce(OVER)
