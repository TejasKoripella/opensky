"""The panel in windows whose every pixel has its own transparency: round
corners and a soft shadow at any scaling. ctypes only.

Three windows: the panel, its shadow below it and the marker that shows where
the next click goes. The last two let every click through. Tk's own loop hands
out their messages, so everything here runs on Tk's thread. But no call into
Tk may be made while a message is handled: Python's Tk module would lose track
of its thread and end the program. So messages are noted down and dealt with a
moment later (`_drain`).
"""

from __future__ import annotations

import ctypes
import logging
import sys
import tkinter as tk
from collections import deque
from ctypes import wintypes
from typing import Any

from PIL import Image, ImageChops

from . import look, win
from .paint import AIM_S, ROUND, aim_picture
from .plain import Box, Plain

log = logging.getLogger(__name__)
# A layered window that takes no keyboard, has no taskbar button and stays on top.
STYLE = 0x00080000 | 0x08000000 | 0x00000080 | 0x00000008
THROUGH = 0x00000020  # clicks go to what is below
CAPTURE_CAN_SKIP = 19041  # the first Windows that can leave a window out of screenshots
CLASS = "FreefallPanel"
NEAR_MS, FAR_MS = 8, 25  # how often noted messages are looked at, with the pointer on the panel and without

if win.WIN:
    # Handles of their own: what is declared here must not meet other modules'.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("proc", WNDPROC), ("cls_extra", ctypes.c_int), ("wnd_extra", ctypes.c_int),
            ("instance", wintypes.HINSTANCE), ("icon", wintypes.HANDLE), ("cursor", wintypes.HANDLE),
            ("back", wintypes.HANDLE), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR),
        ]  # fmt: skip

    class Blend(ctypes.Structure):
        _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_ubyte)]

    class LayerInfo(ctypes.Structure):  # UPDATELAYEREDWINDOWINFO
        _fields_ = [
            ("size", wintypes.DWORD), ("dst", wintypes.HDC), ("at", ctypes.POINTER(wintypes.POINT)),
            ("wide", ctypes.POINTER(wintypes.SIZE)), ("src", wintypes.HDC), ("start", ctypes.POINTER(wintypes.POINT)),
            ("key", wintypes.DWORD), ("blend", ctypes.POINTER(Blend)), ("flags", wintypes.DWORD),
            ("dirty", ctypes.POINTER(wintypes.RECT)),
        ]  # fmt: skip

    class BitmapInfo(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("w", wintypes.LONG), ("h", wintypes.LONG), ("planes", wintypes.WORD),
            ("bits", wintypes.WORD), ("compression", wintypes.DWORD), ("bytes", wintypes.DWORD), ("xppm", wintypes.LONG),
            ("yppm", wintypes.LONG), ("used", wintypes.DWORD), ("important", wintypes.DWORD),
        ]  # fmt: skip

    class TrackMouse(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD), ("hwnd", wintypes.HWND), ("hover", wintypes.DWORD)]

    def _declare(lib: Any, name: str, result: Any, *args: Any) -> None:
        call = getattr(lib, name)
        call.restype, call.argtypes = result, args

    _declare(kernel32, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)
    _declare(user32, "RegisterClassW", wintypes.ATOM, ctypes.POINTER(WNDCLASSW))
    _declare(
        user32, "CreateWindowExW", wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        *[ctypes.c_int] * 4, wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID,
    )  # fmt: skip
    _declare(user32, "DefWindowProcW", ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    _declare(user32, "DestroyWindow", wintypes.BOOL, wintypes.HWND)
    _declare(user32, "ShowWindow", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
    _declare(user32, "UpdateLayeredWindowIndirect", wintypes.BOOL, wintypes.HWND, ctypes.POINTER(LayerInfo))
    _declare(user32, "SetWindowDisplayAffinity", wintypes.BOOL, wintypes.HWND, wintypes.DWORD)
    _declare(user32, "SetCapture", wintypes.HWND, wintypes.HWND)
    _declare(user32, "ReleaseCapture", wintypes.BOOL)
    _declare(user32, "GetMessagePos", wintypes.DWORD)
    _declare(user32, "TrackMouseEvent", wintypes.BOOL, ctypes.POINTER(TrackMouse))
    _declare(user32, "LoadCursorW", wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID)
    _declare(user32, "SetCursor", wintypes.HANDLE, wintypes.HANDLE)
    _declare(gdi32, "CreateCompatibleDC", wintypes.HDC, wintypes.HDC)
    _declare(
        gdi32, "CreateDIBSection", wintypes.HBITMAP, wintypes.HDC, ctypes.POINTER(BitmapInfo), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    )  # fmt: skip
    _declare(gdi32, "SelectObject", wintypes.HANDLE, wintypes.HDC, wintypes.HANDLE)
    _declare(gdi32, "DeleteObject", wintypes.BOOL, wintypes.HANDLE)
    _declare(gdi32, "DeleteDC", wintypes.BOOL, wintypes.HDC)

    _HANDLERS: dict[int, Any] = {}  # window -> who gets its messages

    @WNDPROC
    def _proc(hwnd, msg, wp, lp):
        try:
            handler = _HANDLERS.get(hwnd)
            done = handler(msg, wp, lp) if handler else None
        except Exception:
            log.exception("the panel could not handle a message")
            done = 0
        return done if done is not None else user32.DefWindowProcW(hwnd, msg, wp, lp)


def pixels(picture: Image.Image) -> bytes:
    """As Windows wants them: blue first, colours already weakened by alpha."""
    if picture.mode == "RGB":
        return picture.convert("RGBA").tobytes("raw", "BGRA")
    return picture.convert("RGBa").tobytes("raw", "BGRa")


class Layer:
    """One such window and the pixels it shows."""

    _known = False

    def __init__(self, style: int = 0, handler: Any = None, above: int | None = None):
        """`above`: a window that Windows then always keeps below this one."""
        here = kernel32.GetModuleHandleW(None)
        if not Layer._known:
            cls = WNDCLASSW(proc=_proc, instance=here, name=CLASS)
            if not user32.RegisterClassW(ctypes.byref(cls)):
                raise ctypes.WinError(ctypes.get_last_error())
            Layer._known = True
        self.hwnd = user32.CreateWindowExW(
            STYLE | style, CLASS, "Freefall", 0x80000000, 0, 0, 1, 1, above, None, here, None  # WS_POPUP
        )
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        if handler:
            _HANDLERS[self.hwnd] = handler
        self.dc, self.bitmap, self.bits = gdi32.CreateCompatibleDC(None), None, ctypes.c_void_p()
        self._first = None
        self.room = self.size = (0, 0)
        self.at = (0, 0)
        self.visible = False

    def _make_room(self, w: int, h: int) -> None:
        """Memory for a picture this large; some more, as the panel grows in steps."""
        if w <= self.room[0] and h <= self.room[1]:
            return
        self.room = (max(self.room[0], w + 63 & ~63), max(self.room[1], h + 127 & ~127))
        info = BitmapInfo(size=ctypes.sizeof(BitmapInfo), w=self.room[0], h=-self.room[1], planes=1, bits=32)
        bits = ctypes.c_void_p()
        made = gdi32.CreateDIBSection(self.dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        if not made:
            raise ctypes.WinError(ctypes.get_last_error())
        old = gdi32.SelectObject(self.dc, made)
        if self.bitmap:
            gdi32.DeleteObject(self.bitmap)
        else:
            self._first = old
        self.bitmap, self.bits = made, bits

    def put(self, picture: Image.Image, x: int = 0, y: int = 0) -> None:
        """Lay a picture into the pixels; `send` makes it seen."""
        data, row, stride = pixels(picture), picture.width * 4, self.room[0] * 4
        start = (self.bits.value or 0) + y * stride + x * 4
        source = ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p).value or 0
        if x == 0 and row == stride:
            ctypes.memmove(start, source, len(data))
            return
        for i in range(picture.height):
            ctypes.memmove(start + i * stride, source + i * row, row)

    def send(self, x: int, y: int, size: tuple[int, int], dirty: tuple[int, int, int, int] | None = None, alpha=255) -> None:
        self.at, self.size = (x, y), size
        blend = Blend(0, 0, alpha, 1)
        info = LayerInfo(
            size=ctypes.sizeof(LayerInfo), at=ctypes.pointer(wintypes.POINT(x, y)), wide=ctypes.pointer(wintypes.SIZE(*size)),
            src=self.dc, start=ctypes.pointer(wintypes.POINT(0, 0)), blend=ctypes.pointer(blend), flags=2,
            dirty=ctypes.pointer(wintypes.RECT(*dirty)) if dirty else None,
        )  # fmt: skip
        if not user32.UpdateLayeredWindowIndirect(self.hwnd, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())

    def paint(self, picture: Image.Image, x: int, y: int) -> None:
        self._make_room(*picture.size)
        self.put(picture)
        self.send(x, y, picture.size)

    def keep_out_of_screenshots(self) -> bool:
        return bool(user32.SetWindowDisplayAffinity(self.hwnd, 0x11))

    def show(self, on: bool = True) -> None:
        if on != self.visible:
            self.visible = on
            user32.ShowWindow(self.hwnd, 4 if on else 0)  # SW_SHOWNOACTIVATE, SW_HIDE

    def close(self) -> None:
        _HANDLERS.pop(self.hwnd, None)
        user32.DestroyWindow(self.hwnd)
        if self.bitmap:
            gdi32.SelectObject(self.dc, self._first)
            gdi32.DeleteObject(self.bitmap)
        gdi32.DeleteDC(self.dc)


class Glass:
    def __init__(self, root: tk.Tk, panel: Any):
        self.root, self.panel = root, panel
        self.layers: list[Layer] = []
        try:
            self.shadow = self._layer(THROUGH)
            self.main = self._layer(0, self._message, self.shadow.hwnd)
            self.marker = self._layer(THROUGH)
            for layer in self.layers:
                layer.paint(Image.new("RGBA", (1, 1)), 0, 0)
            # The model must never see the panel. Where Windows refuses that for
            # this kind of window, the ordinary one does it.
            can = sys.getwindowsversion().build >= CAPTURE_CAN_SKIP  # type: ignore[attr-defined]
            if not all([layer.keep_out_of_screenshots() for layer in self.layers]) and can:
                raise OSError("this window cannot be left out of screenshots")
        except Exception:
            self.close()
            raise
        self.box = Box(root, panel)
        self._shade: look.Shadow | None = None
        self._cast: Any = None  # the size the shadow was drawn for
        self._inside = self._pressed = False
        self._noted: deque[tuple] = deque()
        self._look_at: float | None = None  # when to see how Windows is set now
        self._aim: tuple[float, float, float] | None = None
        self._read()
        root.after(FAR_MS, self._drain)

    def _layer(self, style: int, handler: Any = None, above: int | None = None) -> Layer:
        self.layers.append(Layer(style, handler, above))
        return self.layers[-1]

    def _read(self) -> None:
        self.scale, self.dark, self.calm = win.zoom(self.main.hwnd), win.dark_mode(), win.calm_mode()

    def close(self) -> None:
        for layer in reversed(self.layers):  # the panel goes before the shadow it belongs to
            layer.close()
        self.layers = []

    def opened(self) -> None:
        theme = look.DARK if self.dark else look.LIGHT
        self._shade, self._cast = look.Shadow(self.scale, round(ROUND * self.scale), theme.shadow), None
        self.box.colors()

    def work(self, at: tuple[int, int] | None = None) -> tuple[int, int, int, int]:
        return win.work_area(at) or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())

    # ---------------------------------------------------------------- pictures
    def show(self, stage: Any, x: int, y: int, redraw: bool) -> None:
        if redraw:
            self.main.paint(stage.cut(), x, y)
        else:
            self.main.send(x, y, stage.size)
        self._shadow(x, y, stage.size)
        if not self.main.visible:
            self.shadow.show()
            self.main.show()

    def patch(self, stage: Any, boxes: list) -> None:
        for box in boxes:
            self.main.put(stage.cut(box), box[0], box[1])
        area = min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)
        self.main.send(*self.main.at, stage.size, area)

    def _shadow(self, x: int, y: int, size: tuple[int, int]) -> None:
        assert self._shade is not None
        room = self._shade.room
        if size == self._cast:
            return self.shadow.send(x - room, y - room, self.shadow.size)
        self._cast, strength = size, self._shade.at(*size)
        # Nothing where the panel is: the shadow can never lie over it.
        hole = strength.crop((room, room, room + size[0], room + size[1]))
        shape = look.sheet(*size, round(ROUND * self.scale))
        strength.paste(ImageChops.multiply(hole, ImageChops.invert(shape)), (room, room))
        picture = Image.new("RGBA", strength.size)
        picture.putalpha(strength)
        self.shadow.paint(picture, x - room, y - room)

    def aim(self, x: float, y: float) -> None:
        """Show where the next click goes, for a moment."""
        running, self._aim = self._aim is not None, (x, y, self.panel.now())
        if not running:
            self._aim_frame()

    def _aim_frame(self) -> None:
        if self._aim is None or not self.layers:
            return
        x, y, began = self._aim
        age = self.panel.now() - began
        if age >= AIM_S:
            self._aim = None
            return self.marker.show(False)
        picture, dx, dy = aim_picture(self.scale, age, self.calm)
        self.marker.paint(picture, round(x) - dx, round(y) - dy)
        self.marker.show()
        self.root.after(15, self._aim_frame)

    # ---------------------------------------------------------------- the text box
    def place_box(self, box: tuple[int, int, int, int] | None, shown: bool) -> None:
        self.box.place(box, shown)

    def take_keyboard(self) -> None:
        self.box.take()

    def give_keyboard_back(self) -> None:
        self.box.give_back()

    def empty_box(self) -> None:
        self.box.empty()

    # ---------------------------------------------------------------- messages
    def _message(self, msg: int, wp: int, lp: int) -> int | None:
        panel = self.panel
        if msg == 0x0200:  # WM_MOUSEMOVE
            if not self._inside:  # ask to be told when the pointer leaves
                self._inside = True
                track = TrackMouse(ctypes.sizeof(TrackMouse), 2, self.main.hwnd, 0)
                user32.TrackMouseEvent(ctypes.byref(track))
            if self._noted and self._noted[-1][0] == panel.point:  # only the last place matters
                self._noted.pop()
            self._noted.append((panel.point, *self._pointer()))
        elif msg == 0x02A3:  # WM_MOUSELEAVE
            self._inside = False
            self._noted.append((panel.left,))
        elif msg == 0x0201:  # WM_LBUTTONDOWN
            self._pressed = True
            user32.SetCapture(self.main.hwnd)
            self._noted.append((panel.press, *self._pointer()))
        elif msg == 0x0202 and self._pressed:  # WM_LBUTTONUP
            self._pressed = False
            user32.ReleaseCapture()
            self._noted.append((panel.release, *self._pointer()))
        elif msg == 0x0215 and self._pressed:  # WM_CAPTURECHANGED: taken away, so no click
            self._pressed = False
            self._noted.append((panel.release, -(10**6), -(10**6)))
        elif msg == 0x0020:  # WM_SETCURSOR
            name = {"hand": 32649, "text": 32513}.get(panel.cursor(), 32512)
            user32.SetCursor(user32.LoadCursorW(None, name))
            return 1
        elif msg == 0x0021:  # WM_MOUSEACTIVATE
            return 3  # MA_NOACTIVATE
        elif msg == 0x0010:  # WM_CLOSE: only the panel's own words close it
            return 0
        elif msg in (0x001A, 0x007E, 0x02E0):  # settings, screens or scaling changed
            self._look_at = panel.now() + 0.3
            return None
        else:
            return None
        return 0

    @staticmethod
    def _pointer() -> tuple[int, int]:
        at = user32.GetMessagePos()
        return ctypes.c_short(at & 0xFFFF).value, ctypes.c_short(at >> 16 & 0xFFFF).value

    def _drain(self) -> None:
        if not self.layers:
            return
        self.root.after(NEAR_MS if self._inside or self._pressed else FAR_MS, self._drain)
        while self._noted:
            what, *where = self._noted.popleft()
            what(*where)
        if self._look_at is not None and self.panel.now() >= self._look_at and not self._pressed:
            self._look_again()

    def _look_again(self) -> None:
        self._look_at = None
        before = self.scale, self.dark, self.calm, self.work()
        self._read()
        if before != (self.scale, self.dark, self.calm, self.work()) or not self._on_screen():
            self.panel.open(self)

    def _on_screen(self) -> bool:
        x0, y0, x1, y1 = self.panel.rect
        w = self.work(((x0 + x1) // 2, (y0 + y1) // 2))
        return x0 >= w[0] and y0 >= w[1] and x1 <= w[2] and y1 <= w[3]


def open_window(root: tk.Tk, panel: Any) -> Glass | Plain:
    if win.WIN:
        try:
            return Glass(root, panel)
        except Exception as exc:
            log.warning("no see-through window (%s: %s), using a plain one", type(exc).__name__, exc)
    return Plain(root, panel)
