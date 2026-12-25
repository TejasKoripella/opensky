"""Concise macOS planner guidance and per-turn contextual hints.

Kept separate from `prompt.py` so macOS-specific heuristics (app shortcuts,
Accessibility targeting, focus and overlay checks) stay easy to maintain and
never affect Windows or Linux prompts.

Security: values extracted from untrusted client state (`frontmost_app`,
`frontmost_bundle`), user tasks, or element tables are only used to select
fixed, curated hint strings—never interpolated back into the prompt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from ..instant import is_browser
from ..platforms import local_platform, resolve_platform

# Concise macOS guidance included in the macOS acting system prompt.
# Avoids global shortcuts (cmd+space, cmd+tab, session/screenshot chords) and
# always-confirm shortcuts (cmd+w, cmd+q, cmd+delete, send chords).
MAC_SYSTEM_HINTS = (
    "- macOS navigation: cmd+f searches an app or System Settings, control+tab / control+shift+tab switches "
    "tabs, cmd+backtick cycles an app's windows, cmd+shift+g opens Go to Folder in Finder or Open/Save sheets, "
    "and escape dismisses menus, popovers or sheets.\n"
    "- Focus and overlays: handle or dismiss a top sheet, dialog, popover or menu before acting behind it, "
    "and verify app and field focus before typing. On macOS permission, password or Touch ID prompts, stop "
    'and ask with say "...".'
)

# Appended to ELEMENT_PROMPT on macOS acting turns when an element table is in use.
MAC_ELEMENT_HINT = (
    '- On macOS, prefer press #N, type #N "text" and focus #N over guessed clicks—especially for toolbar '
    "icons, sidebar rows, pop-up buttons, switches and sheet controls. Check a listed switch or checkbox value "
    '("1" on, "0" off) before toggling it.\n'
)

# At most this many app-specific hint lines are added per turn.
MAX_APP_HINTS = 2

APP_HINTS: dict[str, str] = {
    "finder": (
        "macOS tip (Finder): use cmd+shift+g for Go to Folder (type a path like ~/Downloads and press return), "
        "cmd+f to search, cmd+shift+n for a new folder, and cmd+o or cmd+down to open a selected item "
        "(return renames it)."
    ),
    "browser": (
        "macOS tip (browser): use cmd+l for the address bar, cmd+t for a new tab, cmd+f to find on page, "
        "cmd+[ / cmd+] for back/forward, and control+tab / control+shift+tab to switch tabs; handle or dismiss "
        "cookie, sign-in or permission popovers before acting behind them."
    ),
    "system_settings": (
        "macOS tip (System Settings): press cmd+f to focus sidebar Search and type the setting name instead of "
        'scrolling; check a switch value before toggling, and pause with say "..." if an authentication or '
        "Touch ID prompt appears."
    ),
    "terminal": (
        "macOS tip (Terminal): verify the active pane has focus before typing, use cmd+t for a new tab and "
        "cmd+f to search output, and never run unrequested, sudo, or destructive commands."
    ),
    "mail": (
        "macOS tip (Mail): use cmd+option+f to search mailboxes and cmd+n for a new draft; verify recipient, "
        "subject and body focus before typing, and never send (Send or cmd+shift+d) unless clearly asked."
    ),
    "notes": (
        "macOS tip (Notes): use cmd+n for a new note, cmd+option+f to search all notes, and cmd+f to find in "
        "the current note; confirm the note body has focus before typing."
    ),
    "messages": (
        "macOS tip (Messages): use cmd+f to search conversations and cmd+n for a new message; verify the active "
        "conversation and message field focus before typing, and never send unless clearly asked."
    ),
    "preview": (
        "macOS tip (Preview): use cmd+f to search text, cmd+option+g for Go to Page, cmd+= / cmd+- to zoom, "
        "and cmd+shift+a to toggle Markup tools."
    ),
    "calendar": (
        "macOS tip (Calendar): use cmd+n for a new event, cmd+t for Today, cmd+f to search, and "
        "cmd+1 / cmd+2 / cmd+3 / cmd+4 for Day, Week, Month or Year view."
    ),
    "textedit": (
        "macOS tip (TextEdit): use cmd+n for a new document, cmd+f to find, cmd+s to save (cmd+shift+g in the "
        "Save sheet picks a folder), and cmd+shift+t to toggle Plain/Rich Text."
    ),
    "activity_monitor": (
        "macOS tip (Activity Monitor): press cmd+option+f to filter processes by name instead of scrolling; "
        "never quit or force-quit a process unless the user clearly asked."
    ),
    "reminders": (
        "macOS tip (Reminders): press cmd+n to add a reminder and cmd+f to search; verify the active list in "
        "the sidebar before adding."
    ),
    "contacts": "macOS tip (Contacts): press cmd+f to search contacts and cmd+n for a new card.",
}

OPEN_FILE_SHEET_HINT = (
    "macOS tip (file sheet): target the listed (in open sheet)/(in open dialog) controls first (or escape to "
    "cancel); press cmd+shift+g to jump directly to any folder path."
)
OPEN_DIALOG_HINT = (
    "macOS tip (dialog/sheet): an overlay is on top—handle the listed (in open sheet)/(in open dialog) "
    "controls first, or press escape to dismiss it before acting behind it."
)
OPEN_MENU_HINT = (
    "macOS tip (open menu/popover): use press #N on a listed (in open menu)/(in open popover) item directly, "
    "or press escape to close it before acting elsewhere."
)
SECURE_FIELD_HINT = (
    "macOS tip (password field): a password field is present—never guess credentials; only enter user-provided "
    'credentials with confirmation, or pause with say "...".'
)

# Locale-independent bundle identifiers -> APP_HINTS category.
_BUNDLE_CATEGORIES: dict[str, str] = {
    "com.apple.finder": "finder",
    "com.apple.systempreferences": "system_settings",
    "com.apple.safari": "browser",
    "com.apple.safaritechnologypreview": "browser",
    "com.google.chrome": "browser",
    "com.google.chrome.beta": "browser",
    "com.google.chrome.dev": "browser",
    "com.google.chrome.canary": "browser",
    "org.chromium.chromium": "browser",
    "org.mozilla.firefox": "browser",
    "org.mozilla.firefoxdeveloperedition": "browser",
    "org.mozilla.nightly": "browser",
    "company.thebrowser.browser": "browser",
    "company.thebrowser.dia": "browser",
    "com.brave.browser": "browser",
    "com.brave.browser.beta": "browser",
    "com.brave.browser.nightly": "browser",
    "com.microsoft.edgemac": "browser",
    "com.microsoft.edgemac.beta": "browser",
    "com.kagi.kagimacos": "browser",
    "com.vivaldi.vivaldi": "browser",
    "com.operasoftware.opera": "browser",
    "app.zen-browser.zen": "browser",
    "com.duckduckgo.macos.browser": "browser",
    "com.apple.terminal": "terminal",
    "com.googlecode.iterm2": "terminal",
    "dev.warp.warp-stable": "terminal",
    "com.mitchellh.ghostty": "terminal",
    "net.kovidgoyal.kitty": "terminal",
    "org.alacritty": "terminal",
    "com.github.wez.wezterm": "terminal",
    "com.apple.mail": "mail",
    "com.apple.notes": "notes",
    "com.apple.mobilesms": "messages",
    "com.apple.preview": "preview",
    "com.apple.ical": "calendar",
    "com.apple.textedit": "textedit",
    "com.apple.activitymonitor": "activity_monitor",
    "com.apple.reminders": "reminders",
    "com.apple.addressbook": "contacts",
}

# Exact normalized macOS app names -> APP_HINTS category (browsers also use instant.is_browser).
_APP_CATEGORIES: dict[str, str] = {
    "finder": "finder",
    "system settings": "system_settings",
    "system preferences": "system_settings",
    "terminal": "terminal",
    "iterm": "terminal",
    "iterm2": "terminal",
    "warp": "terminal",
    "ghostty": "terminal",
    "kitty": "terminal",
    "alacritty": "terminal",
    "wezterm": "terminal",
    "mail": "mail",
    "apple mail": "mail",
    "notes": "notes",
    "apple notes": "notes",
    "messages": "messages",
    "imessage": "messages",
    "apple messages": "messages",
    "preview": "preview",
    "calendar": "calendar",
    "apple calendar": "calendar",
    "textedit": "textedit",
    "activity monitor": "activity_monitor",
    "reminders": "reminders",
    "contacts": "contacts",
}

# Unambiguous macOS app mentions in a task string. Everyday words such as
# "notes", "mail", "messages", "preview", "calendar", "reminders", "contacts"
# or "arc" require explicit app phrasing ("Apple Mail", "Notes app", "Mail.app")
# so web tasks ("check my mail in Chrome", "take notes in Docs") do not emit
# misleading Apple-app tips.
_TASK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("system_settings", re.compile(r"\bsystem\s+(?:settings|preferences)\b", re.I)),
    ("finder", re.compile(r"\bfinder(?:\.app)?\b", re.I)),
    (
        "browser",
        re.compile(
            r"\b(?:safari|google\s+chrome|chrome|firefox|brave\s+browser|microsoft\s+edge|"
            r"vivaldi|zen\s+browser|arc\s+browser|orion\s+browser)\b",
            re.I,
        ),
    ),
    ("terminal", re.compile(r"\b(?:terminal(?:\.app)?|iterm2?|ghostty|wezterm|alacritty)\b", re.I)),
    ("activity_monitor", re.compile(r"\bactivity\s+monitor\b", re.I)),
    ("textedit", re.compile(r"\btextedit(?:\.app)?\b", re.I)),
    ("mail", re.compile(r"\b(?:apple\s+mail|mail\.app|mail\s+app)\b", re.I)),
    ("notes", re.compile(r"\b(?:apple\s+notes|notes\.app|notes\s+app)\b", re.I)),
    ("messages", re.compile(r"\b(?:imessage|apple\s+messages|messages\.app|messages\s+app)\b", re.I)),
    ("preview", re.compile(r"\b(?:preview\.app|preview\s+app)\b", re.I)),
    ("calendar", re.compile(r"\b(?:apple\s+calendar|calendar\.app|calendar\s+app)\b", re.I)),
    ("reminders", re.compile(r"\b(?:apple\s+reminders|reminders\.app|reminders\s+app)\b", re.I)),
    ("contacts", re.compile(r"\b(?:apple\s+contacts|contacts\.app|contacts\s+app)\b", re.I)),
)

_CLIENT_STATE_PREFIX = "Client state (untrusted): "
_JSON_FRONT_APP = re.compile(r'"frontmost_app"\s*:\s*("(?:[^"\\]|\\.)*")')
_JSON_FRONT_BUNDLE = re.compile(r'"frontmost_bundle"\s*:\s*("(?:[^"\\]|\\.)*")')

_OPEN_DIALOG_RE = re.compile(r"\(in open (?:sheet|dialog)\)")
_OPEN_MENU_RE = re.compile(r"\(in open (?:menu|popover)\)")
_FILE_SHEET_CONTROL_RE = re.compile(r'"(?:Save As|New Folder|Where|Export As|Format|Tags|Go to Folder)\b', re.I)
_SECURE_FIELD_RE = re.compile(r"^#\d+\s+securetextfield\b")


def _norm_app_name(name: str) -> str:
    s = name.strip().lower()
    if s.endswith(".app"):
        s = s[:-4]
    return " ".join(s.split())


def _is_windows_app(name: str | None) -> bool:
    return isinstance(name, str) and name.strip().lower().endswith(".exe")


def _decode_json_str(raw: str) -> str | None:
    try:
        val = json.loads(raw)
    except ValueError:
        return None
    return val if isinstance(val, str) else None


def extract_client_state(hints: Sequence[str] | None) -> tuple[str | None, str | None]:
    """Read `(frontmost_app, frontmost_bundle)` from `Client state (untrusted)` hints.

    Tolerates truncated JSON (session.py caps the JSON string at 1024 chars).
    """
    front_app: str | None = None
    front_bundle: str | None = None
    for h in hints or ():
        if not isinstance(h, str) or not h.startswith(_CLIENT_STATE_PREFIX):
            continue
        payload = h[len(_CLIENT_STATE_PREFIX) :].strip()
        try:
            data = json.loads(payload)
        except ValueError:
            data = None
        if isinstance(data, dict):
            a = data.get("frontmost_app")
            b = data.get("frontmost_bundle")
            if isinstance(a, str) and a.strip():
                front_app = a.strip()
            if isinstance(b, str) and b.strip():
                front_bundle = b.strip()
        else:
            if m := _JSON_FRONT_APP.search(payload):
                if val := _decode_json_str(m.group(1)):
                    front_app = val.strip() or front_app
            if m := _JSON_FRONT_BUNDLE.search(payload):
                if val := _decode_json_str(m.group(1)):
                    front_bundle = val.strip() or front_bundle
    return front_app, front_bundle


def app_category(app_name: str | None = None, bundle_id: str | None = None) -> str | None:
    """Map a macOS app name or bundle id to a known `APP_HINTS` category."""
    if isinstance(bundle_id, str) and bundle_id.strip():
        if cat := _BUNDLE_CATEGORIES.get(bundle_id.strip().lower()):
            return cat
    if isinstance(app_name, str) and app_name.strip():
        if _is_windows_app(app_name):
            return None
        key = _norm_app_name(app_name)
        if cat := _APP_CATEGORIES.get(key):
            return cat
        if is_browser(key):
            return "browser"
    return None


def _task_app_categories(task: str) -> list[str]:
    if not task:
        return []
    found: list[tuple[int, str]] = []
    for cat, pattern in _TASK_PATTERNS:
        if m := pattern.search(task):
            found.append((m.start(), cat))
    found.sort(key=lambda item: item[0])
    out: list[str] = []
    for _, cat in found:
        if cat not in out:
            out.append(cat)
    return out


def _overlay_hints(elements: Sequence[str] | None, *, has_finder_tip: bool) -> list[str]:
    if not elements:
        return []
    has_dialog = False
    has_file_sheet = False
    has_menu = False
    has_secure = False
    for line in elements:
        if not isinstance(line, str):
            continue
        if _OPEN_DIALOG_RE.search(line):
            has_dialog = True
            if _FILE_SHEET_CONTROL_RE.search(line):
                has_file_sheet = True
        elif _OPEN_MENU_RE.search(line):
            has_menu = True
        if _SECURE_FIELD_RE.match(line):
            has_secure = True
    out: list[str] = []
    if has_dialog:
        out.append(OPEN_FILE_SHEET_HINT if (has_file_sheet and not has_finder_tip) else OPEN_DIALOG_HINT)
    elif has_menu:
        out.append(OPEN_MENU_HINT)
    if has_secure:
        out.append(SECURE_FIELD_HINT)
    return out


def mac_context_hints(
    *,
    task: str = "",
    app: str | None = None,
    hints: Sequence[str] | None = None,
    elements: Sequence[str] | None = None,
    app_notes: tuple[str, list[str]] | None = None,
    platform: str | None = None,
    guide: bool = False,
) -> list[str]:
    """Return concise, low-overhead macOS contextual hints for one planner turn.

    Returns an empty list in Guide mode and on non-macOS platforms.
    """
    if guide:
        return []
    if platform is not None:
        if resolve_platform(platform) != "macos":
            return []
    elif local_platform() != "macos":
        return []

    front_app, front_bundle = extract_client_state(hints)
    notes_app = app_notes[0] if app_notes else None
    # When platform was omitted (e.g. a remote Windows client on a macOS host),
    # a .exe process name signals a Windows target—skip macOS tips.
    if platform is None and any(_is_windows_app(name) for name in (app, front_app, notes_app)):
        return []

    categories: list[str] = []
    active = app_category(app) or app_category(front_app, front_bundle) or app_category(notes_app)
    if active:
        categories.append(active)
    for cat in _task_app_categories(task):
        if cat not in categories:
            categories.append(cat)
        if len(categories) >= MAX_APP_HINTS:
            break

    out = [APP_HINTS[cat] for cat in categories[:MAX_APP_HINTS]]
    out.extend(_overlay_hints(elements, has_finder_tip="finder" in categories))
    return out
