"""The controls of the window in front on Windows, through UI Automation.

Freefall's Windows client reads the one app it is bound to. A whole-screen
session acts on whatever is in front, so this reads that window and the menus
and dialogs the same program has open, with one cached query per window: name,
kind, place, whether it is enabled and whether it is on. What a field holds is
not listed; the field being typed into is only compared with the text that goes
in (`Reader.holds`), and the answer is one word. A password field is listed by
kind and place, and never compared.
"""

from __future__ import annotations

import ctypes
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

# UIA control type -> the role names the rest of Freefall uses.
ROLES = {
    50000: "AXButton",
    50002: "AXCheckBox",
    50003: "AXComboBox",
    50004: "AXTextField",
    50005: "AXLink",
    50006: "AXImage",
    50007: "AXRow",  # list item
    50011: "AXMenuItem",
    50013: "AXRadioButton",
    50015: "AXSlider",
    50016: "AXIncrementor",
    50019: "AXTab",
    50020: "AXStaticText",
    50024: "AXRow",  # tree item
    50029: "AXRow",  # data item
    50030: "AXTextArea",  # document
    50031: "AXMenuButton",  # split button
    50035: "AXCell",  # header item
}
CAN_TOGGLE, TOGGLED, CAN_SELECT, SELECTED = 30041, 30086, 30036, 30079
VALUE_PATTERN = 10002
MAX_COMPARED = 20_000
NAME, KIND, RECT, ENABLED, OFFSCREEN, PASSWORD, AUTOMATION_ID, HELP = (
    30005,
    30003,
    30001,
    30010,
    30022,
    30019,
    30011,
    30013,
)
MENU_CLASS = "#32768"
DIALOG_CLASS = "#32770"
ONE_LINE = 58  # a field taller than this (at 100 % scaling) holds more than one line
MAX_WINDOWS = 6
MAX_ITEMS = 290  # elements.MAX_WIRE_ELEMENTS is 300
MAX_TEXTS = 60  # plain text rarely names something to press


def to_element(item: dict, origin: tuple[float, float], scale: float, frame: tuple[int, int]) -> dict | None:
    """One control in the screenshot's pixels, or None when it is not there.
    `item` holds what UI Automation said; `origin` is the display's top left
    corner on the desktop and `scale` screenshot pixels per screen pixel."""
    role = ROLES.get(item["kind"])
    left, top, right, bottom = item["rect"]
    if role == "AXTextField" and bottom - top > ONE_LINE * item.get("zoom", 1.0):
        role = "AXTextArea"  # Windows has one kind for a line and for a page of text
    if role is None or item["offscreen"] or right - left < 2 or bottom - top < 2:
        return None
    w, h = frame
    x0, y0 = max(0, round((left - origin[0]) * scale)), max(0, round((top - origin[1]) * scale))
    x1, y1 = min(w, round((right - origin[0]) * scale)), min(h, round((bottom - origin[1]) * scale))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    out: dict[str, Any] = {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}
    if item["password"]:
        return {"role": "AXSecureTextField", **out}
    out = {"role": role, **out}
    for key, value in (("title", item["name"]), ("id", item["id"]), ("help", item["help"])):
        if value:
            out[key] = value
    if item.get("on") is not None:
        out["value"] = "1" if item["on"] else "0"  # as a Mac says it
    if not item["enabled"]:
        out["enabled"] = False
    if item.get("layer"):
        out["layer"] = item["layer"]
    if item.get("dialog"):
        out["dialog"] = item["dialog"]
    return out


def order(elements: list[dict]) -> list[dict]:
    """What is on top first, then what can be used, then plain text (capped)."""
    texts = [e for e in elements if e["role"] in ("AXStaticText", "AXImage") and e.get("title")][:MAX_TEXTS]
    real = [e for e in elements if e["role"] not in ("AXStaticText", "AXImage")]
    real.sort(key=lambda e: (not e.get("layer"), e.get("enabled") is False))
    return (real + texts)[:MAX_ITEMS]


def compare(have: str, text: str) -> str:
    """How a field's text compares with one that should be in it. An app that
    writes a phone number or a date its own way holds the same."""
    a, b = (s.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").strip("\n") for s in (have, text))
    if not a:
        return "empty"
    if a == b:
        return "same"
    if "\n" in a:
        return "lines"  # somebody's text, not a value: never replaced as a whole
    if b and b in a:
        return "has"
    x, y = ("".join(c for c in s if c.isalnum()).casefold() for s in (a, b))
    return "same" if y and x == y else "other"


class Reader:
    """Reads on one thread of its own: COM objects stay where they were made."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("UI Automation is Windows only")
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="freefall-uia", initializer=self._init)
        self._uia = self._cache = self._wanted = None
        self.error: str | None = None
        self.own_pid = ctypes.windll.kernel32.GetCurrentProcessId()

    def _init(self) -> None:
        try:
            # Multithreaded, as Microsoft asks of UI Automation clients.
            # comtypes joins the thread that first imports it to COM by
            # itself, single-threaded unless told, and a thread's kind cannot
            # change afterwards (RPC_E_CHANGED_MODE): tell it first.
            sys.coinit_flags = 0
            import comtypes
            import comtypes.client

            comtypes.CoInitializeEx(0)  # imported before on another thread: this one still has to join

            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as api

            uia = comtypes.client.CreateObject(api.CUIAutomation, interface=api.IUIAutomation)
            cache = uia.CreateCacheRequest()
            wants = (NAME, KIND, RECT, ENABLED, OFFSCREEN, PASSWORD, AUTOMATION_ID, HELP)
            for prop in (*wants, CAN_TOGGLE, TOGGLED, CAN_SELECT, SELECTED):
                cache.AddProperty(prop)
            cache.AutomationElementMode = 0  # copies only: no call back into the app per control
            wanted = None
            for kind in ROLES:
                one = uia.CreatePropertyCondition(KIND, kind)
                wanted = one if wanted is None else uia.CreateOrCondition(wanted, one)
            self._uia, self._cache, self._wanted = uia, cache, wanted
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    def windows(self) -> list[tuple[int, str, str]]:
        """(handle, class, title) of the window in front, after the menus and
        dialogs the same program shows above it. Never one of Freefall's own."""
        from . import win

        front = win.work_window()
        pid = win.window_pid(front)
        if not front or pid in (0, self.own_pid):
            return []
        out = [w for w in win.visible_windows(pid) if w[0] != front and w[1] in (MENU_CLASS, DIALOG_CLASS)]
        return [*out[: MAX_WINDOWS - 1], (front, win.window_class(front), win.window_title(front))]

    def _read(self, origin, scale, frame) -> list[dict] | None:
        from . import win

        if self._uia is None:
            return None
        out: list[dict] = []
        for handle, cls, title in self.windows():
            layer = "menu" if cls == MENU_CLASS else "dialog" if cls == DIALOG_CLASS else None
            zoom = win.zoom(handle)
            try:
                root = self._uia.ElementFromHandle(handle)
                found = root.FindAllBuildCache(4, self._wanted, self._cache)  # descendants
                n = min(found.Length, 1500) if found else 0
            except Exception:
                continue  # the window closed, or runs as administrator
            for i in range(n):
                try:
                    e = found.GetElement(i)
                    r = e.CachedBoundingRectangle
                    item = {
                        "kind": e.CachedControlType,
                        "rect": (r.left, r.top, r.right, r.bottom),
                        "offscreen": bool(e.CachedIsOffscreen),
                        "enabled": bool(e.CachedIsEnabled),
                        "password": bool(e.CachedIsPassword),
                        "name": (e.CachedName or "")[:200],
                        "id": (e.CachedAutomationId or "")[:80],
                        "help": (e.CachedHelpText or "")[:200],
                        "layer": layer,
                        "dialog": title if layer == "dialog" else None,
                        "on": self._on(e),
                        "zoom": zoom,
                    }
                except Exception:
                    continue
                if (el := to_element(item, origin, scale, frame)) is not None:
                    out.append(el)
        return order(out)

    def _focus(self) -> dict | None:
        if self._uia is None:
            return None
        try:
            e = self._uia.GetFocusedElementBuildCache(self._cache)
            if e.CachedIsPassword:
                return {"role": "AXSecureTextField"}
            role = ROLES.get(e.CachedControlType)
            if role is None:
                return None
            name = (e.CachedName or "")[:200]
            r = e.CachedBoundingRectangle
            place = {"rect": (r.left, r.top, r.right, r.bottom)} if r.right > r.left and r.bottom > r.top else {}
            return {"role": role, **({"title": name} if name else {}), **place}
        except Exception:
            return None

    @staticmethod
    def _on(e: Any) -> bool | None:
        """Whether a box, switch, toggle button or radio button is on."""
        try:
            if e.GetCachedPropertyValue(CAN_TOGGLE):
                return {0: False, 1: True}.get(e.GetCachedPropertyValue(TOGGLED))  # 2: partly
            if e.CachedControlType == 50013 and e.GetCachedPropertyValue(CAN_SELECT):
                return bool(e.GetCachedPropertyValue(SELECTED))
        except Exception:
            pass
        return None

    def _holds(self, text: str) -> str | None:
        if self._uia is None:
            return None
        try:
            from comtypes.gen import UIAutomationClient as api

            e = self._uia.GetFocusedElement()
            # A document's value is its address, not its text.
            if e.CurrentIsPassword or e.CurrentControlType not in (50003, 50004):
                return None
            pattern = e.GetCurrentPattern(VALUE_PATTERN)
            if not pattern:
                return None
            have = pattern.QueryInterface(api.IUIAutomationValuePattern).CurrentValue or ""
            return compare(have, text) if len(have) <= MAX_COMPARED else None
        except Exception:
            return None

    def holds(self, text: str) -> str | None:
        """What the field with the keyboard holds next to `text`: "empty",
        "same", "has", "lines" or "other". None: it cannot be told, or is a
        password."""
        return self._pool.submit(self._holds, text).result(timeout=1)

    def read(self, origin: tuple[float, float], scale: float, frame: tuple[int, int]) -> list[dict] | None:
        return self._pool.submit(self._read, origin, scale, frame).result(timeout=3)

    def focus(self) -> dict | None:
        """Kind and name of the control that has the keyboard."""
        return self._pool.submit(self._focus).result(timeout=1)
