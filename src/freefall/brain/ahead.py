"""Plan ahead by name: one model call for many screens.

A cloud model needs about a second to look at a screen and answer, whatever
Freefall does. Asking it again after every screen change puts that second in
front of every step. So the model may write the steps after a screen change
too, naming each control instead of pointing at it:

    press cmd+t
    fill "Address and search bar" "weather in Austin\\n"
    tap "Images"
    done "opened the image results"

`tap "Name"` presses the control with that name, `fill "Name" "text"` types
into it, `set "Name" on` ticks it unless it is ticked, `await "Name"` only
waits for it. Freefall watches the
accessibility tree itself and acts when the control is there, in
milliseconds and with no model call. If it does not appear, or two controls
share the name, nothing is guessed: the rest of the plan is dropped and the
model gets a fresh screenshot.

Every line still becomes an ordinary command (`press #7`, `click 412 230`)
that goes through the same safety gate, confirmations and modes, judged
against the screen as it is at that moment and not as it was when the model
planned it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from ..commands import (
    MAX_LABEL_CHARS,
    MAX_TYPE_CHARS,
    Command,
    LineParser,
    Parsed,
    Rejected,
    _clean,
    _unquote,
    element_describe,
    element_name,
)
from ..elements import SECURE_ROLES, ElementTable
from ..typed_text import remember as remember_typed

LATE_VERBS = frozenset({"tap", "fill", "set", "await"})
# Lines that may follow one of them in the same reply: none carries a place
# or an element number from the old screenshot.
AFTER_LATE = LATE_VERBS | {"type", "press", "wait", "say", "note", "task", "open", "done", "answer"}
WAIT_S = 5.0  # how long a control gets to appear
MAX_WAIT_S = 15.0
# After an action the old screen can still be up for a moment, with controls
# of its own by the same name. Give the change this long to show before
# believing what is there.
REACT_S = 0.35
POLL_S = 0.06  # between reads of a tree nobody pushes
MAX_TIMES = 500  # presses one `tap "Name" x12` or `until` line may stand for
# Roles that keep keyboard focus once clicked or pressed (Return there
# submits the field's form or does nothing; it presses no button).
# "field", "combobox" and "password" (a password field, listed by role and
# frame only): the roles the Rust clients (Windows, Linux) report.
TEXT_ROLES = frozenset(
    {
        "AXTextField",
        "AXTextArea",
        "AXSearchField",
        "AXComboBox",
        "AXSecureTextField",
        # the Windows and Linux clients' names for them
        "field",
        "combobox",
        "password",
        "password text",
    }
)
WORD_ROLE = "word"  # read off the picture, where an app names nothing (desk/words.py)
STATIC_ROLES = frozenset({"AXStaticText", "AXImage", WORD_ROLE})
# Where text goes in at the cursor; any other field takes a new text for the old.
LONG_TEXT_ROLES = frozenset({"AXTextArea"})
# What can say that it is on or off ("1", "0" as its value, on both systems).
STATE_ROLES = frozenset(
    {
        "AXCheckBox",
        "AXRadioButton",
        "AXSwitch",
        "AXButton",
        "AXMenuItem",
        # the Windows and Linux clients' names for them
        "checkbox",
        "check box",
        "radiobutton",
        "radio button",
        "toggle button",
        "switch",
    }
)
# Buttons that lead on: after one of these the controls change, not only the picture.
LEADS_ON = re.compile(
    r"\W*(?:next|continue|back|ok(?:ay)?|yes|no|save|submit|send|add|create|install|finish|done|apply|confirm|close|"
    r"cancel|open|go|sign in|log ?in|search|find|new|delete|remove|accept|agree|start|view|edit|export|import|download|upload)"
    r"\b.*",
    re.I,
)

PROMPT = """
Planning ahead (this is what makes you fast: each reply costs about a second, a line costs milliseconds):
tap "Name"                (wait until the control with this visible name is there, then press it)
fill "Name" "text"        (wait for the text field with this name, then put this text in it, for what it held; end with \\n to submit. In a large text area it adds the text at the cursor)
set "Name" on             (tick this box, switch or radio button if it is not on yet; or off. Never tap one to turn it on: it may be on already)
tap "Name" x12            (press it 12 times, each time once the screen has moved on)
tap "Next" until "Finish" (press it again and again until something with the other name is there; use it when you cannot know how often)
tap "Not now" if shown    (for something that may pop up at any point from here on: it is pressed if and when it appears, and never waited for)
tap "Next|Continue"       (when you are not sure of the exact name: any of these; works in fill and await too)
await "Name"              (only wait until something with this name is there; add a number of ms to wait longer: await "Name" 10000)
- Write the whole task in one reply whenever you can predict the screens. After any line that changes the screen, go on with tap, fill, set and await: each waits up to 5 seconds for its control by itself. Up to 80 lines.
- Use the exact name the control shows, as listed in the elements or as you know it from this app. If nothing by that name appears, or two controls share it, the rest of your lines are dropped and you get a new screenshot, so a wrong guess is safe but slow.
- After the first tap, fill, set or await you may only add tap, fill, set, await, type, press KEY, open, wait, say, note and done. Coordinates and #N belong to the current screenshot only; use them before that.
- Stop early only when you must read the result to decide what comes next.
"""
# What the plain prompt says about ending the turn at every screen change.
STOP_AT_CHANGE = (
    "- Emit only the next few commands you are confident about (at most 6), then stop. You will get a fresh "
    "screenshot showing the result.\n"
    "- End the turn after anything that changes the screen a lot (opening an app, loading a page, a dialog).\n"
)
GO_ON = "- Emit every command you are confident about, across screen changes, then stop (see Planning ahead).\n"

_QUOTED = re.compile(r'\s*:?\s*("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')')


def planning_prompt(prompt: str) -> str:
    return prompt.replace(STOP_AT_CHANGE, GO_ON) + PROMPT


def _strings(rest: str) -> tuple[list[str], str]:
    out = []
    while m := _QUOTED.match(rest):
        out.append(_unquote(m.group(1)))
        rest = rest[m.end() :]
    return out, rest.strip()


def _loop(tail: str) -> dict | str | None:
    """What makes a tap a loop: `x12`, `until "Name"`, or both. A string says
    what is wrong with it; None: it is not one."""
    m = re.fullmatch(r"(?:[x×]\s?(\d{1,5})\b)?\s*(?:until\s*(.+))?", tail, re.I | re.S)
    if m is None or not (m.group(1) or m.group(2)):
        return None
    out: dict = {"times": MAX_TIMES}
    if m.group(1):
        out["times"] = int(m.group(1))
        if not 1 <= out["times"] <= MAX_TIMES:
            return f"tap can be repeated 1 to {MAX_TIMES} times"
    if m.group(2):
        names, rest = _strings(m.group(2))
        until = " ".join(names[0].split()) if len(names) == 1 else ""
        if rest or not until or len(until) > MAX_LABEL_CHARS or not until.isprintable():
            return 'until needs one name in quotes: tap "Next" until "Finish"'
        out["until"] = until
    return out


def parse_late(line: str, index: int = 0) -> Parsed | None:
    """`tap`, `fill`, `set` and `await` lines; None for anything else."""
    raw = _clean(line)
    m = re.match(r"([A-Za-z_]+)\b(.*)$", raw, re.S)
    if not m or m.group(1).lower() not in LATE_VERBS:
        return None
    verb, rest = m.group(1).lower(), m.group(2)

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    strings, tail = _strings(rest)
    if not strings:
        return None if m.group(1)[0].isupper() else bad(f'{verb} needs the control\'s name in quotes: {verb} "Save"')
    name = " ".join(strings[0].split())
    if not name or len(name) > MAX_LABEL_CHARS or not name.isprintable():
        return bad(f"{verb} needs one short name (1-{MAX_LABEL_CHARS} printable characters)")
    args: dict = {"name": name, "wait_s": WAIT_S}
    if verb == "tap" and re.fullmatch(r"if\s+(?:it\s+is\s+|it's\s+)?(?:shown|there|present|visible)", tail, re.I):
        return Command(verb, {**args, "maybe": True}, raw, index)
    if verb == "tap" and tail and (loop := _loop(tail)) is not None:
        if isinstance(loop, str):
            return bad(loop)
        if len(strings) != 1:
            return bad("tap takes one name")
        return Command(verb, {**args, **loop}, raw, index)
    if verb == "set":
        how = re.fullmatch(r"(?:to\s+)?(on|off|checked|unchecked)", tail, re.I)
        if how is None or len(strings) != 1:
            return bad('set needs a name and on or off: set "Dark mode" on')
        return Command(verb, {**args, "on": how.group(1).lower() in ("on", "checked")}, raw, index)
    if tail:
        if not re.fullmatch(r"\d{1,6}", tail):
            return bad(f"{verb} takes a name{' and a text' if verb == 'fill' else ''}, not {tail[:40]!r}")
        args["wait_s"] = min(MAX_WAIT_S, int(tail) / 1000)
    if verb == "fill":
        if len(strings) != 2 or not strings[1]:
            return bad('fill needs a name and a text: fill "Search" "text"')
        if len(strings[1]) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        args["text"] = strings[1]
        remember_typed(strings[1])  # written down only as its length (typed_text.py)
    elif len(strings) != 1:
        return bad(f"{verb} takes one name")
    return Command(verb, args, raw, index)


class AheadParser(LineParser):
    """The line parser plus tap, fill, set and await. After the first of those the
    model is writing about screens it has not seen: a line that points into
    the current screenshot is refused there, never sent to the wrong place."""

    late = False

    def _line(self, line: str) -> list[Parsed]:
        stripped = line.strip()
        p = parse_late(stripped, self.count) if stripped and not self.in_fence else None
        parsed = [p] if p is not None else super()._line(line)
        if p is not None:
            self.count += 1
        out: list[Parsed] = []
        for p in parsed:
            if isinstance(p, Command):
                if p.verb in LATE_VERBS:
                    # What may pop up is no step: the screenshot still holds.
                    self.late = self.late or "maybe" not in p.args
                elif self.late and p.verb not in AFTER_LATE:
                    p = Rejected(
                        p.as_written,
                        "after tap, fill, set or await the screen is a new one: name the control instead of "
                        "using coordinates or #N from the old screenshot",
                        p.index,
                    )
            out.append(p)
        return out


# ------------------------------------------------------------------- matching
def _norm(text: str) -> str:
    """Names as people read them: case, spacing, a trailing "..." or ":" and
    the & of a Windows shortcut letter do not count."""
    return " ".join(str(text).replace("&", "").split()).casefold().rstrip(" .…:")


def _names(el: dict) -> list[str]:
    keys = ("title", "label", "placeholder", "help")
    out = [_norm(v) for k in keys if isinstance(v := el.get(k), str) and v.strip()]
    if not out and isinstance(v := el.get("id"), str) and v.strip():
        out.append(_norm(v))
    # A row of text or a list entry often carries its words as its value. A
    # field's value is what someone typed there, never its name.
    if el.get("role") not in TEXT_ROLES and is_on(el) is None and isinstance(v := el.get("value"), str) and v.strip():
        out.append(_norm(v))
    return out


def is_on(el: dict) -> bool | None:
    """Whether a box, a switch or a radio button is on. None: it is something
    else, or the app does not say."""
    if el.get("role") not in STATE_ROLES:
        return None
    return {"1": True, "0": False}.get(str(el.get("value", "")).strip())


@dataclass
class Match:
    el: dict | None = None
    n: int | None = None
    why: str = "missing"  # missing | disabled | ambiguous | stateless

    def __bool__(self) -> bool:
        return self.el is not None


def _same_place(els: list[dict]) -> bool:
    """One control listed twice (a link and the button inside it): the
    centre of each lies inside all the others."""
    for a in els:
        cx, cy = a["x"] + a["w"] / 2, a["y"] + a["h"] / 2
        if not all(b["x"] <= cx <= b["x"] + b["w"] and b["y"] <= cy <= b["y"] + b["h"] for b in els):
            return False
    return True


# The same button under another name. Only words that mean the same step, never
# ones that could do something else.
SAME = [
    {"sign in", "log in", "login", "signin"},
    {"sign out", "log out", "logout", "signout"},
    {"ok", "okay", "got it"},
    {"next", "continue"},
    {"done", "finish"},
    {"settings", "preferences", "options"},
    {"search", "find"},
    {"not now", "maybe later", "later", "skip"},
]
_NOT = re.compile(r"\b(?:not|never|no|without|cannot|(?:do|does|did|is|was|are|have|has|ca|wo|could)n['’]?t)\b")
_KIND = re.compile(r"\s+(?:button|link|tab|icon|menu item|checkbox|field|box)$")


def pick(verb: str, name: str, elements: Iterable[tuple[int, dict]]) -> Match:
    """The one control `name` means for `verb`, or why there is none. `name`
    may give several, "Next|Continue"; the first that is there counts."""
    items = list(elements)
    controls = [i for i in items if i[1].get("role") != WORD_ROLE]
    seen_only = len(controls) < len(items)
    if seen_only:
        # A word on the picture counts only where no control answers, and only whole.
        if (m := pick(verb, name, controls)) or m.why != "missing":
            return m
        items = [i for i in items if i[1].get("role") == WORD_ROLE]
    first = pick_one(verb, name, items, exact=seen_only)
    if first or first.why != "missing":
        return first
    if verb == "set" and (m := pick("tap", name, items)):
        return Match(m.el, m.n, why="stateless")  # it is there, and does not say whether it is on
    others = [n for n in name.split("|") if n.strip()] if "|" in name else []
    if short := _KIND.sub("", _norm(name)) if not others else "":
        others += [short] if short != _norm(name) else []
        others += sorted(n for group in SAME if short in group for n in group if n != short)
        exact = True
    else:
        exact = seen_only
    why = "missing"
    for other in others:
        m = pick_one(verb, other, items, exact=exact)
        if m:
            return m
        why = m.why if m.why != "missing" else why
    return Match(why=why)


def pick_one(verb: str, name: str, elements: Iterable[tuple[int, dict]], exact: bool = False) -> Match:
    """The one control `name` means for `verb`, or why there is none.

    Exact names first, then names that start with or contain the words. What
    sits in an open menu or dialog wins over what is behind it. Two different
    controls left over is `ambiguous`: Freefall does not choose."""
    want = _norm(name)
    if not want:
        return Match()
    fits: dict[int, list[tuple[int, dict]]] = {0: [], 1: [], 2: []}
    for n, el in elements:
        role = el.get("role")
        if el.get("w", 0) <= 0 or el.get("h", 0) <= 0:
            continue
        if verb == "fill" and role not in TEXT_ROLES:
            continue
        if verb == "set" and is_on(el) is None:
            continue
        for have in _names(el):
            if have == want:
                fits[0].append((n, el))
            elif _NOT.search(have) and not _NOT.search(want):
                continue  # "Do not accept" is no "Accept", "Not saved" is no "Saved"
            elif have.startswith(want):
                fits[1].append((n, el))
            elif re.search(rf"(?<!\w){re.escape(want)}(?!\w)", have):
                fits[2].append((n, el))
            else:
                continue
            break
    for tier in (0,) if exact else (0, 1, 2):
        found = fits[tier]
        if not found:
            continue
        if verb == "await":
            return Match(found[0][1], found[0][0])
        if on_top := [f for f in found if f[1].get("layer")]:
            found = on_top
        if verb == "tap" and (real := [f for f in found if f[1].get("role") not in STATIC_ROLES]):
            found = real  # the button, not the text painted on it
        enabled = [f for f in found if f[1].get("enabled") is not False]
        if not enabled:
            return Match(why="disabled")
        if len(enabled) > 1 and not _same_place([el for _, el in enabled]):
            return Match(why="ambiguous")
        n, el = min(enabled, key=lambda f: f[1]["w"] * f[1]["h"])
        return Match(el, n)
    return Match()


def identity(el: dict) -> tuple:
    return (el.get("role"), element_name(el), el.get("x"), el.get("y"))


def screen_of(table: ElementTable) -> frozenset:
    """What tells one screen from the next: which controls are where, which
    can be used and which are on."""
    # Words read off the picture come a moment later than the picture: they are
    # no sign that something changed.
    return frozenset(
        (*identity(e), e.get("enabled") is not False, is_on(e))
        for e in table.elements.values()
        if e.get("role") != WORD_ROLE
    )


def names_line(table: ElementTable | None, limit: int = 60) -> str:
    """The controls on screen by name, for a session whose elements the model
    cannot address by number."""
    if table is None:
        return ""
    seen: list[str] = []
    for el in table.elements.values():
        if el.get("role") in STATIC_ROLES or el.get("role") in SECURE_ROLES or not element_name(el):
            continue
        what = element_describe(el)
        if (on := is_on(el)) is not None:
            what += " (on)" if on else " (off)"
        if what not in seen:
            seen.append(what)
        if len(seen) >= limit:
            break
    return "; ".join(seen)
