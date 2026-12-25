"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""

from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageStat

THUMB = (96, 60)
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
