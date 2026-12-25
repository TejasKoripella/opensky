"""Screen grab backends. Each returns a PIL image already at the target size.

- ScreenCaptureKit (macOS 14+): SCScreenshotManager with an SCContentFilter
  that can exclude apps by bundle id. The GPU scales to the target size, so a
  5K display costs about the same as a 1280 px one.
- DXGI Desktop Duplication (Windows): the graphics card says whether anything
  changed; when nothing did, the last picture is handed out again. mss takes
  over whenever it cannot be used.
- mss: portable fallback (CGWindowListCreateImage on macOS). Scales on CPU.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Any

from PIL import Image

from ..types import DisplayGeometry
from .gate import downscale, fit_size


class CaptureError(RuntimeError):
    pass


def _cgimage_to_pil(cgimage) -> Image.Image:
    import Quartz as Q

    w = Q.CGImageGetWidth(cgimage)
    h = Q.CGImageGetHeight(cgimage)
    bpr = Q.CGImageGetBytesPerRow(cgimage)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(cgimage))
    img = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1)
    return img.convert("RGB")


def _wait(fn, timeout: float = 5.0):
    """Call an ObjC API that takes a completion handler; block for its result."""
    done = threading.Event()
    box: dict = {}

    def handler(*args):
        box["args"] = args
        done.set()

    fn(handler)
    if not done.wait(timeout):
        raise CaptureError("ScreenCaptureKit timed out")
    return box["args"]


# Password managers and the system's password windows (the Mac app's
# PasswordManagers.bundleIDs): never in a ScreenCaptureKit frame, whatever
# --exclude-app adds. The mss fallback cannot leave apps out.
PASSWORD_MANAGER_BUNDLE_IDS = frozenset(
    {
        "com.1password.1password",
        "com.agilebits.onepassword7",
        "com.agilebits.onepassword-osx",
        "com.bitwarden.desktop",
        "org.keepassxc.keepassxc",
        "com.dashlane.dashlanephonefinal",
        "com.dashlane.Dashlane",
        "com.lastpass.LastPass",
        "me.proton.pass.electron",
        "ch.protonmail.pass",
        "com.apple.keychainaccess",
        "com.apple.Passwords",
        "com.apple.SecurityAgent",
    }
)


class SCKBackend:
    name = "screencapturekit"

    def __init__(self, exclude_bundle_ids: list[str] | None = None, shows_cursor: bool = True):
        import ScreenCaptureKit  # noqa: F401  (import check)

        self.exclude = set(exclude_bundle_ids or []) | PASSWORD_MANAGER_BUNDLE_IDS
        self.shows_cursor = shows_cursor
        self._filter = None
        self._filter_display: int | None = None
        self._filter_at = 0.0

    def _content(self):
        import ScreenCaptureKit as SCK

        content, error = _wait(
            lambda h: (
                SCK.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                    False, True, h
                )
            )
        )
        if content is None:
            raise CaptureError(f"no shareable content (Screen Recording permission?): {error}")
        return content

    def _get_filter(self, display: DisplayGeometry):
        import ScreenCaptureKit as SCK

        now = time.monotonic()
        if self._filter is not None and self._filter_display == display.display_id and now - self._filter_at < 5.0:
            return self._filter
        content = self._content()
        sc_display = next((d for d in content.displays() if int(d.displayID()) == display.display_id), None)
        if sc_display is None:
            raise CaptureError(f"display {display.display_id} not shareable")
        apps = [a for a in content.applications() if a.bundleIdentifier() in self.exclude]
        self._filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingApplications_exceptingWindows_(
            sc_display, apps, []
        )
        self._filter_display = display.display_id
        self._filter_at = now
        return self._filter

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        import ScreenCaptureKit as SCK

        filt = self._get_filter(display)
        w, h = fit_size(int(display.width_pt * display.scale), int(display.height_pt * display.scale), max_edge)
        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(w)
        cfg.setHeight_(h)
        cfg.setShowsCursor_(self.shows_cursor)
        cfg.setScalesToFit_(True)
        image, error = _wait(
            lambda hnd: SCK.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_(filt, cfg, hnd)
        )
        if image is None:
            raise CaptureError(f"capture failed: {error}")
        return _cgimage_to_pil(image)


class MSSBackend:
    """Copies the whole screen each time. When every pixel is as it was, the
    last picture is handed out again, so nobody shrinks and compares it twice.

    A picture that is handed out again is the same object: do not draw on it.
    """

    name = "mss"

    def __init__(self) -> None:
        import mss

        # mss objects are thread-affine on Windows (capture runs on the
        # Capturer thread), so create one per grab instead of sharing it.
        self._mss = mss.MSS
        # The last screen as it was copied, what it was made for, and its picture.
        self._last: tuple[Any, tuple, Image.Image] | None = None

    def forget(self) -> None:
        """Free the last screen (8 MB at 1080p): another backend serves now."""
        self._last = None

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        region = {
            "left": int(display.x),
            "top": int(display.y),
            "width": int(display.width_pt),
            "height": int(display.height_pt),
        }
        size, pixels = self._copy(region)
        made_for = (tuple(region.values()), size, max_edge)
        last = self._last  # read once: forget() may come from another thread
        if last is not None and last[1] == made_for and last[0] == pixels:
            return last[2]
        picture = downscale(Image.frombytes("RGB", size, pixels, "raw", "BGRX"), max_edge)
        self._last = pixels, made_for, picture
        return picture

    def grab_region(self, x: int, y: int, w: int, h: int) -> Image.Image:
        """Part of the desktop in desktop pixels, at full size."""
        size, pixels = self._copy({"left": int(x), "top": int(y), "width": int(w), "height": int(h)})
        return Image.frombytes("RGB", size, pixels, "raw", "BGRX")

    def _copy(self, region: dict) -> tuple[tuple[int, int], Any]:
        """(size, BGRX pixels) of this part of the desktop, a buffer of our own."""
        with self._mss() as sct:
            shot = sct.grab(region)
        # ScreenShot.bgra copies the whole buffer. Pillow can read raw directly
        # and still give us an independent RGB image. mss makes a new buffer
        # for each screenshot, so it can be kept to compare with the next.
        pixels = getattr(shot, "raw", None)
        if pixels is None:
            pixels = shot.bgra
        return tuple(shot.size), pixels


def _open_duplication(x: int, y: int, w: int, h: int):
    from .dxgi import Duplication

    return Duplication(x, y, w, h)


def _displays() -> list[DisplayGeometry]:
    from .displays import list_displays

    return list_displays()


class DXGIBackend:
    """Desktop Duplication, with mss for everything it cannot do right now.

    Windows ends a duplication when the display mode changes, the screen is
    locked or an administrator prompt appears. It is opened again at once; if
    that fails, mss serves (and raises its own error when the screen really
    cannot be seen) and the next try waits a little longer each time.

    A picture that is handed out again is the same object: do not draw on it.
    """

    WAIT_S, LONGEST_WAIT_S = 1.0, 10.0

    def __init__(self, open_screen=_open_duplication, fallback=None, displays=_displays, clock=time.monotonic):
        self.name = "dxgi"  # "mss" while that serves: it goes into each frame's meta
        self.fallback = fallback or MSSBackend()
        self._open, self._displays, self._clock = open_screen, displays, clock
        self._lock = threading.Lock()  # the capture thread, and whoever asks for a region
        self._screen = None
        self._area: tuple[int, int, int, int] | None = None  # of the open display: x, y, w, h
        self._has_frame = False  # whether Windows has given us a picture of our own yet
        self._picture: Image.Image | None = None  # what grab() returned, still current
        self._retry_at, self._wait = 0.0, self.WAIT_S

    def close(self) -> None:
        with self._lock:
            self._drop()

    def _drop(self) -> None:
        screen, self._screen, self._picture, self._has_frame = self._screen, None, None, False
        if screen is not None:
            try:
                screen.close()
            except Exception:
                pass  # it is gone either way

    def _look(self, area: tuple[int, int, int, int]):
        """The open display with its newest picture taken, or None: use mss."""
        if self._screen is not None and area != self._area:
            self._drop()
        if self._area != area:
            self._area, self._retry_at, self._wait = area, 0.0, self.WAIT_S
        was_open = self._screen is not None
        for _ in range(2 if was_open else 1):
            if self._screen is None and self._clock() < self._retry_at:
                break
            try:
                if self._screen is None:
                    self._screen = self._open(*area)
                if self._screen.next_frame():
                    self._has_frame, self._picture = True, None
                self._wait = self.WAIT_S
                return self._screen
            except Exception:
                self._failed(count=not was_open)
                was_open = False
        return None

    def _failed(self, count: bool = True) -> None:
        self._drop()
        if count:
            self._retry_at = self._clock() + self._wait
            self._wait = min(self.LONGEST_WAIT_S, self._wait * 2)

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        area = (int(display.x), int(display.y), int(display.width_pt), int(display.height_pt))
        size = fit_size(area[2], area[3], max_edge)
        with self._lock:
            screen = self._look(area)
            if screen is not None:
                if self._picture is not None and self._picture.size == size:
                    self.name = "dxgi"
                    return self._picture
                try:
                    if self._has_frame:
                        self._picture = downscale(screen.read(0, 0, area[2], area[3]), max_edge)
                    else:
                        # Right after opening there may be no picture until something
                        # moves. mss's picture is taken after we asked for changes, so
                        # it stays right until the next change is reported.
                        self._picture = self.fallback.grab(display, max_edge)
                        if self._picture.size != size:
                            picture, self._picture = self._picture, None
                            return picture
                    self._forget_fallback()
                    self.name = "dxgi"
                    return self._picture
                except Exception:
                    self._failed()
            self.name = "mss"
            return self.fallback.grab(display, max_edge)

    def _forget_fallback(self) -> None:
        forget = getattr(self.fallback, "forget", None)
        if forget is not None:
            forget()

    def grab_region(self, x: int, y: int, w: int, h: int) -> Image.Image:
        """Part of the desktop as it is now, in desktop pixels, at full size."""
        x, y, w, h = int(x), int(y), int(w), int(h)
        with self._lock:
            area = self._area_of(x, y, w, h)
            if area is not None and (screen := self._look(area)) is not None and self._has_frame:
                try:
                    return screen.read(x - area[0], y - area[1], w, h)
                except Exception:
                    self._failed()
            return self.fallback.grab_region(x, y, w, h)

    def _area_of(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int] | None:
        """The display that holds all of the region. While one is captured, only
        that one: opening another would close it."""
        if self._area is not None:
            areas = [self._area]
        else:
            try:
                areas = [(int(d.x), int(d.y), int(d.width_pt), int(d.height_pt)) for d in self._displays()]
            except Exception:
                return None
        for a in areas:
            if w > 0 and h > 0 and a[0] <= x and a[1] <= y and x + w <= a[0] + a[2] and y + h <= a[1] + a[3]:
                return a
        return None


def make_backend(prefer: str = "auto", exclude_bundle_ids: list[str] | None = None):
    errors = []
    if sys.platform == "win32":
        if exclude_bundle_ids:
            raise CaptureError("--exclude-app requires macOS. Windows captures the entire selected display.")
        if prefer in ("sck", "screencapturekit"):
            raise CaptureError("sck is macOS-only; use --capture-backend dxgi or mss on Windows")
        if prefer in ("auto", "dxgi"):
            return DXGIBackend()
    elif prefer == "dxgi":
        raise CaptureError("dxgi is Windows-only")
    if prefer in ("auto", "sck", "screencapturekit"):
        try:
            return SCKBackend(exclude_bundle_ids)
        except Exception as exc:  # pyobjc missing or macOS < 14
            errors.append(f"sck: {exc}")
    if prefer in ("auto", "mss"):
        try:
            return MSSBackend()
        except Exception as exc:
            errors.append(f"mss: {exc}")
    raise CaptureError("; ".join(errors) or f"unknown capture backend {prefer}")
