"""Cross-platform workflow hints for common planner tasks.

Task text is used only to select fixed guidance. Installed app names are
sanitized and emitted only when they exactly match a curated allowlist.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .prompt import plain_note

_EMAIL = re.compile(
    r"\b(?:write|draft|compose|send|shoot|reply\s+to|respond\s+to|answer)\b"
    r"(?:\W+\w+){0,4}\W+\b(?:e[- ]?mails?|gmail|outlook|mail)\b|"
    r"\b(?:e[- ]?mails?|gmail|outlook|mail)\b(?:\W+\w+){0,4}\W+"
    r"\b(?:write|draft|compose|send|shoot|reply|respond|answer)\b|"
    r"(?:^|\b(?:please|can\s+you|could\s+you|help\s+me)\s+)\b(?:e[- ]?mail)\s+\w+",
    re.I,
)
_MESSAGE = re.compile(
    r"\b(?:send|write|draft|reply\s+to|respond\s+to)\b"
    r"(?:\W+\w+){0,4}\W+\b(?:messages?|dms?|slack|teams?|discord)\b|"
    r"\b(?:send|reply\s+to|respond\s+to)\b(?:\W+\w+){0,4}\W+\btexts?\b|"
    r"\b(?:messages?|dms?|slack|teams?|discord)\b(?:\W+\w+){0,4}\W+"
    r"\b(?:send|write|draft|reply|respond)\b|"
    r"(?:^|\b(?:please|can\s+you|could\s+you|help\s+me)\s+)\b(?:message|text|dm|ping)\s+\w+",
    re.I,
)
_NOTES = re.compile(
    r"\b(?:take|write|create|draft|add)\b(?:\W+\w+){0,4}\W+"
    r"\b(?:notes?|memos?|documents?|docs?)\b|"
    r"\b(?:notes?|memos?|documents?|docs?)\b(?:\W+\w+){0,4}\W+"
    r"\b(?:take|write|create|draft|add)\b",
    re.I,
)
_CODE_EVENT = re.compile(r"\bevent\s+(?:listeners?|handlers?|loops?|emitters?|bus(?:es)?)\b", re.I)
_CALENDAR = re.compile(
    r"\b(?:schedule|book|create|add)\b(?:\W+\w+){0,4}\W+"
    r"\b(?:meetings?|events?|calendar|appointments?|invites?)\b|"
    r"\b(?:meetings?|events?|calendar|appointments?|invites?)\b(?:\W+\w+){0,4}\W+"
    r"\b(?:schedule|book|create|add)\b",
    re.I,
)

_APP_FAMILIES: dict[str, tuple[str, ...]] = {
    "mail": (
        "Mail", "Apple Mail", "Outlook", "Microsoft Outlook", "Thunderbird", "Spark",
        "Superhuman", "Mimestream", "Mailbird", "eM Client",
    ),
    "messaging": (
        "Messages", "Slack", "Microsoft Teams", "Teams", "Discord", "WhatsApp", "Telegram", "Signal",
    ),
    "notes": (
        "Notes", "TextEdit", "Notepad", "Word", "Microsoft Word", "Obsidian", "Notion", "Pages", "Google Docs",
    ),
    "calendar": ("Calendar", "Outlook", "Microsoft Outlook", "Fantastical", "Notion Calendar"),
}
_APP_ALIASES = {
    family: {name.casefold(): name for name in names}
    for family, names in _APP_FAMILIES.items()
}


def _matched_apps(family: str, installed_apps: Sequence[str] | None) -> list[str]:
    if not installed_apps:
        return []
    aliases = _APP_ALIASES[family]
    found: list[str] = []
    for raw in installed_apps:
        clean = plain_note(raw)
        canonical = aliases.get(clean.casefold())
        if canonical and canonical not in found:
            found.append(canonical)
    return found


def workflow_context_hints(
    *,
    task: str,
    app: str | None = None,
    platform: str | None = None,
    guide: bool = False,
    installed_apps: Sequence[str] | None = None,
    can_open: bool = True,
) -> list[str]:
    """Return up to two fixed, cross-platform hints selected by task intent."""
    del app, platform  # reserved for compatible callers; workflow wording is cross-platform
    if guide:
        return []

    matches = (
        ("mail", _EMAIL, "email"),
        ("messaging", _MESSAGE, "messaging"),
        ("notes", _NOTES, "notes"),
        ("calendar", _CALENDAR, "calendar"),
    )
    out: list[str] = []
    for family, pattern, kind in matches:
        if kind == "calendar" and _CODE_EVENT.search(task):
            continue
        if not pattern.search(task):
            continue
        apps = _matched_apps(family, installed_apps)
        app_phrase = ", ".join(apps) if apps else {
            "mail": "Mail or Outlook",
            "messaging": "an installed chat app",
            "notes": "an installed notes or editor app",
            "calendar": "an installed calendar app",
        }[family]
        if kind == "email":
            mailto_clause = ', or open "mailto:..." when the recipient address is known' if can_open else ""
            out.append(
                f"Workflow tip (email): check for an open mail app or webmail tab (Gmail, Outlook, etc.) first; "
                f"if none is open, use {app_phrase}{mailto_clause}. "
                "Write a complete subject and body, then stop at the draft; never send unless clearly asked. "
                'If recipient or topic is missing, open compose and ask with say "...".'
            )
        elif kind == "messaging":
            out.append(
                f"Workflow tip (messaging): check for an open chat app or tab first (available app: {app_phrase}); "
                "verify the right conversation and recipient before typing, and stop before sending unless explicitly "
                'asked. If recipient or message content is missing, ask with say "...".'
            )
        elif kind == "notes":
            out.append(
                f"Workflow tip (notes and documents): use an open editor or notes window, or open {app_phrase}; "
                "focus the document body before typing and write clear, structured text."
            )
        else:
            out.append(
                f"Workflow tip (calendar): check an open calendar app or tab first (available app: {app_phrase}); "
                "fill in the title, date and time. If key details such as time or attendees are missing, ask with "
                'say "..." before saving or sending invitations.'
            )
        if len(out) == 2:
            break
    return out
