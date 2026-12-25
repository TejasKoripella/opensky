"""The few window calls the Windows panel and its engine need (ctypes only)."""

from __future__ import annotations

import ctypes
import os
import re
import sys
import time
from ctypes import wintypes
from pathlib import Path

from ..open_links import SCHEME, link_error

WIN = sys.platform == "win32"
VK_CONTROL, VK_LWIN, VK_RWIN = 0x11, 0x5B, 0x5C
TALK_VKS = (VK_CONTROL, 0xA2, 0xA3, VK_LWIN, VK_RWIN)  # as the keyboard hook names them, left and right

if WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.EnumWindows.argtypes = [_ENUM, wintypes.LPARAM]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]


def foreground() -> int:
    return int(user32.GetForegroundWindow() or 0) if WIN else 0


def work_window() -> int:
    """The window being worked in: the one in front, or the one behind it
    while Freefall's own panel has the keyboard."""
    front = foreground()
    if not WIN or not front or window_pid(front) != os.getpid():
        return front
    for hwnd, cls, title in visible_windows():
        shell = cls in ("Shell_TrayWnd", "Progman", "WorkerW", "Shell_SecondaryTrayWnd")
        if title and not shell and window_pid(hwnd) != os.getpid() and not user32.IsIconic(hwnd):
            return hwnd
    return 0


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    if WIN and hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _text(call, hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    call(hwnd, buf, 256)
    return buf.value


def window_class(hwnd: int) -> str:
    return _text(user32.GetClassNameW, hwnd) if WIN else ""


def window_title(hwnd: int) -> str:
    return _text(user32.GetWindowTextW, hwnd) if WIN else ""


def window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Left, top, right, bottom in screen pixels."""
    r = wintypes.RECT()
    if not (WIN and hwnd and user32.GetWindowRect(hwnd, ctypes.byref(r))) or r.right <= r.left or r.bottom <= r.top:
        return None
    return r.left, r.top, r.right, r.bottom


def zoom(hwnd: int) -> float:
    """How large the window's screen draws things: 1.0 at 100 %."""
    try:
        return max(1.0, user32.GetDpiForWindow(hwnd) / 96) if WIN else 1.0
    except Exception:
        return 1.0  # before Windows 10 1607


def visible_windows(pid: int | None = None) -> list[tuple[int, str, str]]:
    """(handle, class, title), front to back."""
    out: list[tuple[int, str, str]] = []
    if not WIN:
        return out

    def see(hwnd, _):
        if user32.IsWindowVisible(hwnd) and (pid is None or window_pid(hwnd) == pid):
            out.append((int(hwnd), window_class(hwnd), window_title(hwnd)))
        return True

    callback = _ENUM(see)
    user32.EnumWindows(callback, 0)
    return out


def app_name(hwnd: int) -> str | None:
    """The program a window belongs to, by its file name ("chrome")."""
    pid = window_pid(hwnd)
    if not pid:
        return None
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return Path(buf.value).stem or None
    finally:
        kernel32.CloseHandle(handle)


def bring_forward(hwnd: int) -> bool:
    if not (WIN and hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(user32.SetForegroundWindow(hwnd))


def keys_held(*vks: int) -> bool:
    return WIN and all(user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks)


def talk_keys_held() -> bool:
    """Ctrl and a Windows key together."""
    return keys_held(VK_CONTROL) and (keys_held(VK_LWIN) or keys_held(VK_RWIN))


def panel_window(widget_id: int) -> int:
    """The top-level window Tk made for a widget."""
    return int(user32.GetAncestor(widget_id, 2) or 0) if WIN else 0


def keep_out_of_the_way(hwnd: int, rounded: bool = True) -> None:
    """Clicking the panel never takes the keyboard from the app being used,
    and the panel is left out of screenshots, so the model never sees it."""
    if not (WIN and hwnd):
        return
    style = user32.GetWindowLongPtrW(hwnd, -20)
    user32.SetWindowLongPtrW(hwnd, -20, style | 0x08000000 | 0x00000080)  # NOACTIVATE, TOOLWINDOW
    user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE, Windows 10 2004 and later
    try:  # round or square corners, Windows 11
        corners = ctypes.c_int(2 if rounded else 1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(corners), 4)
    except (AttributeError, OSError):
        pass


# --------------------------------------------------------------- how Windows is set
class _Monitor(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def work_area(at: tuple[int, int] | None = None) -> tuple[int, int, int, int] | None:
    """The screen this point is on (or the main one) without its taskbar."""
    if not WIN:
        return None
    x, y = at or (0, 0)  # the main screen begins at 0, 0
    find = user32.MonitorFromPoint
    find.argtypes, find.restype = [wintypes.POINT, wintypes.DWORD], wintypes.HMONITOR
    info = _Monitor(size=ctypes.sizeof(_Monitor))
    read = user32.GetMonitorInfoW
    read.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_Monitor)]
    if not read(find(wintypes.POINT(x, y), 2 if at else 1), ctypes.byref(info)):
        return None
    return info.work.left, info.work.top, info.work.right, info.work.bottom


def dark_mode() -> bool:
    """Apps are set to dark in Windows' settings."""
    if not WIN:
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def calm_mode() -> bool:
    """Animations are switched off in Windows' settings."""
    on = wintypes.BOOL(True)
    if WIN:
        user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return not on.value


# ------------------------------------------------------------------------- open
_MENU: tuple[float, list[Path]] = (float("-inf"), [])
MENU_S = 120.0  # how long the list of installed apps is believed


def _start_menu() -> list[Path]:
    """What the Start menu can start. Reading its folders takes a while, so the
    list is kept for a moment."""
    global _MENU
    if time.monotonic() - _MENU[0] > MENU_S:
        _MENU = (time.monotonic(), _read_start_menu())
    return _MENU[1]


def _read_start_menu() -> list[Path]:
    roots = [os.environ.get("APPDATA"), os.environ.get("PROGRAMDATA")]
    out: list[Path] = []
    for root in filter(None, roots):
        folder = Path(root) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        out += [p for p in folder.rglob("*") if p.suffix.lower() in (".lnk", ".appref-ms", ".url")]
    return out


def best_name(name: str, names: list[str]) -> int | None:
    """The entry `name` means: the same name, else the only one that starts
    with it, else the only one that has it as whole words."""
    want = " ".join(name.casefold().removesuffix(".exe").split())
    have = [" ".join(n.casefold().split()) for n in names]
    if want in have:
        return have.index(want)
    for fits in (lambda n: n.startswith(want + " "), lambda n: f" {want} " in f" {n} "):
        hits = {n: i for i, n in reversed(list(enumerate(have))) if fits(n)}
        if len(hits) == 1:
            return next(iter(hits.values()))
        if hits:
            return None
    return None


def app_names() -> list[str]:
    """The apps the Start menu lists, without its web links and helpers."""
    # A helper shortcut says so at its start or its end. A word in the middle
    # or at the front ("License Manager") is part of an app's own name.
    aside = re.compile(
        r"^(?:uninstall|what's new)\b|\b(?:uninstall|help|readme|release notes|website|documentation|license)$"
    )
    names = {p.stem for p in _start_menu() if p.suffix.lower() != ".url"}
    return sorted(n for n in names if n.casefold() == "get help" or not aside.search(n.casefold()))


def can_open(name: str) -> bool:
    """`open_target` would find one clear answer for this name."""
    name = name.strip()
    if SCHEME.match(name):
        return link_error(name) is None
    if best_name(name, [app_name(w[0]) or "" for w in visible_windows() if w[2]]) is not None:
        return True
    return best_name(name, [p.stem for p in _start_menu()]) is not None


def open_target(name: str) -> str | None:
    """Open a link, or switch to or start an app by name. None when it
    worked, else why not. Only http, https and mailto links, and only what is
    in the Start menu or already open: never a path or a command."""
    name = name.strip()
    if SCHEME.match(name):
        if error := link_error(name):
            return error
        os.startfile(name)  # type: ignore[attr-defined]
        return None
    if any(c in name for c in '\\/:*?"<>|'):
        return "open takes an app's name or a web address"
    windows = [w for w in visible_windows() if w[2]]
    apps = [app_name(w[0]) or "" for w in windows]
    i = best_name(name, apps)
    if i is not None and bring_forward(windows[i][0]):
        return None
    entries = _start_menu()
    i = best_name(name, [p.stem for p in entries])
    if i is None:
        return "open_not_found"
    os.startfile(entries[i])  # type: ignore[attr-defined]
    return None
