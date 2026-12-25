"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""

from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageFilter, ImageStat

THUMB = (96, 60)
_ANY_LUT = [0] + [255] * 255
_BEYOND_LUT = [0] * 12 + [255] * 244
_INSIDE_LUT = [0] * 40 + [255] * 216


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.BILINEAR)


def encode_jpeg(img: Image.Image, quality: int = 70) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


def peak_score(a: Image.Image | None, b: Image.Image) -> float:
    """The most changed spot of two gray thumbnails, 0..255. A button that
    comes or goes on a large screen moves the mean by almost nothing."""
    if a is None:
        return 255.0
    return float(ImageChops.difference(a, b).getextrema()[1])


def _small(jpeg: bytes) -> Image.Image:
    """An eighth of the size, in gray, straight from the JPEG's own blocks."""
    im = Image.open(io.BytesIO(jpeg))
    im.draft("L", (max(1, im.width // 8), max(1, im.height // 8)))
    return im.convert("L")


def _gray_crop(jpeg: bytes, box: tuple[int, int, int, int]) -> Image.Image:
    """Decode only the luminance plane of `jpeg` before cropping."""
    with Image.open(io.BytesIO(jpeg)) as im:
        im.draft("L", im.size)
        gray = im if im.mode == "L" else im.convert("L")
        return gray.crop(box)


def _motion(small: list[Image.Image]) -> Image.Image:
    """Every spot that differs at all between one picture and the next: 255."""
    seen = Image.new("L", small[0].size)
    for a, b in zip(small, small[1:]):
        seen = ImageChops.lighter(seen, ImageChops.difference(a, b))
    return seen.point(_ANY_LUT)


def moving_box(shots: list[bytes]) -> tuple[int, int, int, int] | None:
    """The place (x, y, w, h) where screenshots in a row keep changing, as a
    video does. None with fewer than three, which show one change at most,
    when it takes up over half of the screen, and when most of the place
    stands still: two small things far apart are no video."""
    small = [_small(s) for s in shots]
    if len(small) < 3 or len({s.size for s in small}) > 1:
        return None
    seen = _motion(small)
    if (box := seen.getbbox()) is None:
        return None
    x, y, w, h = box[0], box[1], box[2] - box[0], box[3] - box[1]
    if w * h * 2 > seen.width * seen.height or seen.histogram()[255] * 3 < w * h:
        return None
    return x * 8, y * 8, w * 8, h * 8


def drawn_over(before: bytes, shots: list[bytes], least: float = 0.002) -> bool:
    """Whether more than `least` of the screen looks different from `before`
    and stands still in `shots`: something new, and not a video going on."""
    first, small = _small(before), [_small(s) for s in shots]
    if len({s.size for s in (first, *small)}) > 1:
        return True
    diff = ImageChops.difference(first, small[-1]).point(_BEYOND_LUT)
    # A spot next to motion counts as moving: parts of a slow picture hold still for a moment.
    still = ImageChops.subtract(diff, _motion(small).filter(ImageFilter.MaxFilter(3)))
    return still.histogram()[255] >= least * still.width * still.height


def changed_beyond(before: bytes, now: bytes, box: tuple[int, int, int, int] | None = None, least: float = 0.002) -> bool:
    """Whether two screenshots of one size differ in more than `least` of
    their area, not counting what lies in `box` (x, y, w, h): a button that
    looks pressed is no new screen."""
    a, b = _small(before), _small(now)
    if a.size != b.size:
        return True
    diff = ImageChops.difference(a, b).point(_BEYOND_LUT)
    if box is not None:
        x, y, w, h = (v / 8 for v in box)
        diff.paste(0, (max(0, int(x) - 2), max(0, int(y) - 2), min(diff.width, int(x + w) + 3), min(diff.height, int(y + h) + 3)))
    return diff.histogram()[255] >= least * diff.width * diff.height


def changed_apart(shots: list[bytes], now: bytes, least: float = 0.002) -> bool:
    """Whether `now` differs from the last of `shots` in more than `least` of
    the screen, not counting spots that changed within `shots` already."""
    small, last = [_small(s) for s in shots], _small(now)
    if len({s.size for s in (*small, last)}) > 1:
        return False
    diff = ImageChops.difference(small[-1], last).point(_BEYOND_LUT)
    diff = ImageChops.subtract(diff, _motion(small).filter(ImageFilter.MaxFilter(3)))
    return diff.histogram()[255] >= least * diff.width * diff.height


def changed_inside(before: bytes, now: bytes, box: tuple[int, int, int, int]) -> bool:
    """Whether text inside `box` looks different: a letter is enough, a caret
    or the ring around a field that has the keyboard is not."""
    x, y, w, h = box
    x, y, w, h = x + 3, y + 3, max(1, w - 6), max(1, h - 6)
    crop_box = (x, y, x + w, y + h)
    a, b = _gray_crop(before, crop_box), _gray_crop(now, crop_box)
    if a.size != b.size:
        return True
    diff = ImageChops.difference(a, b).point(_INSIDE_LUT)
    spot = diff.getbbox()
    return spot is not None and spot[2] - spot[0] >= 5 and diff.histogram()[255] >= 12


class ChangeGate:
    """Keep a frame when it differs enough from the last kept frame, or when
    `heartbeat_s` has passed so the model never works from a stale view."""

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0, peak: float | None = None):
        self.threshold = threshold
        # Also changed when one spot differs by this much (0..255). None: off.
        self.peak = peak
        self.heartbeat_s = heartbeat_s
        self.last_thumb: Image.Image | None = None
        self.last_kept_t: float | None = None
        self._seen: tuple[Image.Image, Image.Image] | None = None  # the last picture and its thumbnail

    def check(self, img: Image.Image, t: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, score)."""
        # A backend that knows nothing changed hands out the same picture again.
        if self._seen is None or self._seen[0] is not img:
            self._seen = (img, thumbnail(img))
        th = self._seen[1]
        if th is self.last_thumb:
            score = 0.0
            changed = score >= self.threshold or (self.peak is not None and 0.0 >= self.peak)
        elif self.last_thumb is None:
            score = 255.0
            changed = score >= self.threshold or (self.peak is not None and 255.0 >= self.peak)
        else:
            diff = ImageChops.difference(self.last_thumb, th)
            score = float(ImageStat.Stat(diff).mean[0])
            changed = score >= self.threshold or (self.peak is not None and float(diff.getextrema()[1]) >= self.peak)
        heartbeat = self.last_kept_t is None or (t - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb = th
            self.last_kept_t = t
        return keep, changed, score
