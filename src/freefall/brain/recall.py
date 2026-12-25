"""Plans that worked, used again without asking the model.

The first time a task runs, a cloud model plans it: about a second before
anything moves. When it ends verified, Freefall keeps what it did as named
steps (`tap "Next"`, `fill "Search" "..."`, brain/ahead.py), and the next time
the same thing is asked for in the same app it starts at once.

It is never a blind replay. Every step still finds its control on the screen
as it is, waits for it, and goes through the safety gate, confirmations and
modes like a line the model just wrote. The first control must be on screen
already. When a step does not fit any more, the plan is forgotten and the
model takes over from that point, with a fresh screenshot.

A word of the request that was typed becomes a blank: after "search for
cats", "search for dogs" is the same plan. What is typed is never written to
disk (as everywhere in Freefall): the file keeps only plans whose typed words
are all blanks. A plan that types anything else is remembered until Freefall
quits. Nothing is kept from a task that asked for a confirmation, sent
something, read the screen out, or used a place no control has a name for.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..app_notes import _while_shared
from ..commands import Command, parse_line, quote
from .ahead import LATE_VERBS, parse_late
from .guess import safe_line

FILE_NAME = "plans.json"
MAX_PLANS = 200
STARTS_NAME = "starts.json"
STARTS_AGREE = 2  # this many requests of a kind in a row began the same way
MAX_STARTS = 500
_SMALL_WORDS = frozenset("a an the my me i to for of in on at with and some this that it please new".split())
MAX_STEPS = 40
MAX_BLANK_CHARS = 80
MAX_BLANK_WORDS = 8
PLAIN_VERBS = frozenset({"press", "type", "open", "wait"})
# Requests whose meaning is not in their own words.
_LEANS_ON_CONTEXT = re.compile(
    r"\b(this|that|these|those|here|there|it|them|again|same|another|next|previous|last|more|other|instead)\b", re.I
)
_POLITE = re.compile(r"^(?:(?:hey|ok|okay|please|freefall|can you|could you|would you|will you|now)[\s,]+)+", re.I)
# A blank that holds one of these is more likely a second instruction.
_TWO_THINGS = re.compile(r"\b(and|then|after|before|but|also)\b|[;\n\r\"]", re.I)
_BLANK = re.compile(r"\{(\d)\}")


def plain(request: str) -> str:
    text = " ".join(request.split())
    text = _POLITE.sub("", text)
    return re.sub(r"[\s,]+(?:please|thanks|thank you)$", "", text.rstrip(" .!?"), flags=re.I).rstrip(" .!?,")


@dataclass
class Plan:
    pattern: str  # the request, typed words replaced by {0}, {1}...
    app: str
    steps: list[str]  # lines, with the same blanks
    used: float = field(default_factory=time.time)
    private: bool = False  # types words the request does not hold: never written to disk

    def match(self, request: str) -> list[str] | None:
        """The words for the blanks when this is the same request, else None."""
        parts = _BLANK.split(self.pattern)
        rx = "".join(re.escape(p) if i % 2 == 0 else f"(?P<b{p}>.+?)" for i, p in enumerate(parts))
        m = re.fullmatch(rx, request, re.I)
        if m is None:
            return None
        words = [m.group(f"b{i}").strip() for i in range(len(parts) // 2)]
        ok = all(w and len(w) <= MAX_BLANK_CHARS and len(w.split()) <= MAX_BLANK_WORDS for w in words)
        return words if ok and not any(_TWO_THINGS.search(w) for w in words) else None

    def lines(self, words: list[str]) -> list[str]:
        escaped = [quote(w)[1:-1] for w in words]
        return [_BLANK.sub(lambda m: escaped[int(m.group(1))], s) for s in self.steps]


def typed_in(step: str) -> str | None:
    """The text a step types, without the line break that submits it."""
    cmd = parse_late(step) or parse_line(step)
    if not isinstance(cmd, Command) or "text" not in cmd.args or cmd.verb not in ("fill", "type"):
        return None
    return cmd.args["text"]


def make_plan(request: str, app: str, steps: list[str]) -> Plan | None:
    """A plan worth keeping, or None."""
    text = plain(request)
    if len(text.split()) < 2 or _LEANS_ON_CONTEXT.search(text) or _BLANK.search(text):
        return None
    if not 1 <= len(steps) <= MAX_STEPS or any(_BLANK.search(s) for s in steps):
        return None
    pattern, out, blanks, private = text, [], [], False
    for step in steps:
        typed = typed_in(step)
        words = typed.strip() if typed is not None else ""
        if typed is None or not words:
            out.append(step)
            continue
        known = next((i for i, b in enumerate(blanks) if b.casefold() == words.casefold()), None)
        if known is None and len(blanks) < 10 and not _TWO_THINGS.search(words):
            hits = list(re.finditer(rf"(?<!\w){re.escape(words)}(?!\w)", pattern, re.I))
            if len(hits) == 1:
                known = len(blanks)
                blanks.append(words)
                pattern = f"{pattern[: hits[0].start()]}{{{known}}}{pattern[hits[0].end() :]}"
        if known is None:
            private = True
            out.append(step)
            continue
        head, tail = typed[: len(typed) - len(typed.lstrip())], typed[len(typed.rstrip()) :]
        blank = f'"{quote(head)[1:-1]}{{{known}}}{quote(tail)[1:-1]}"'
        out.append(step[: step.rindex(quote(typed))] + blank if step.endswith(quote(typed)) else "")
        if not out[-1]:
            return None  # written in a way we would not write it back
    if not re.search(r"\w{2,}", _BLANK.sub(" ", pattern)):
        return None  # only a blank: it would match anything
    return Plan(pattern, app, out, private=private)


def usable(step: object) -> bool:
    if not isinstance(step, str) or "\n" in step or len(step) > 4000:
        return False
    cmd = parse_late(step) or parse_line(step)
    return isinstance(cmd, Command) and cmd.verb in LATE_VERBS | PLAIN_VERBS


class PlanMemory:
    """One store per data folder. The file is owner-only and holds no typed text."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path).expanduser() if path else None
        self._plans: list[Plan] | None = None
        self._starts: dict[str, list[str]] | None = None

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> PlanMemory:
        return _STORES.setdefault(str(Path(data_dir).expanduser() / FILE_NAME), cls(Path(data_dir) / FILE_NAME))

    @property
    def plans(self) -> list[Plan]:
        if self._plans is None:
            self._plans = self._load()
        return self._plans

    def _load(self) -> list[Plan]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path else []
        except (OSError, ValueError):
            return []
        out = []
        for d in data if isinstance(data, list) else []:
            if not isinstance(d, dict):
                continue
            pattern, app, steps, used = (d.get(k) for k in ("pattern", "app", "steps", "used"))
            if not (isinstance(pattern, str) and isinstance(app, str) and isinstance(steps, list)):
                continue
            blanks = set(_BLANK.findall(pattern))
            fits = all(usable(s) and set(_BLANK.findall(s)) <= blanks for s in steps)
            if steps and fits and blanks == {str(i) for i in range(len(blanks))}:
                out.append(Plan(pattern, app, steps, used if isinstance(used, (int, float)) else 0.0))
        return out[:MAX_PLANS]

    def _save(self) -> None:
        if self.path is None:
            return
        data = [
            {"pattern": p.pattern, "app": p.app, "steps": p.steps, "used": round(p.used)}
            for p in self.plans
            if not p.private
        ]
        self._write(self.path.name, data)

    def _write(self, name: str, data: object) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".plans-")  # owner-only from the start
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=1, ensure_ascii=False)
                _while_shared(lambda: os.replace(tmp, self.path.with_name(name)))
            except BaseException:
                os.unlink(tmp)
                raise
        except OSError:
            pass  # a speed-up that could not be kept is no reason to fail a task

    def recall(self, request: str, app: str) -> tuple[Plan, list[str]] | None:
        text = plain(request)
        if _LEANS_ON_CONTEXT.search(text):
            return None
        found = [(p, w) for p in self.plans if p.app == app and (w := p.match(text)) is not None]
        if not found:
            return None
        # The most literal match: "search for the weather" over "search for {0}".
        plan, words = max(found, key=lambda f: (len(_BLANK.sub("", f[0].pattern)), f[0].used))
        plan.used = time.time()
        return plan, plan.lines(words)

    # ---------------------------------------------------- how requests begin
    def _start_key(self, request: str, app: str) -> str | None:
        said = re.findall(r"[a-z']+", plain(request).casefold())
        said = [w for w in said if w not in _SMALL_WORDS]
        return f"{app}|{said[0]} {said[1]}" if len(said) >= 2 else None

    def start_for(self, request: str, app: str) -> str | None:
        """The first step the last requests of this kind ("add row", "reply
        email") all had here, when there were at least two."""
        key = self._start_key(request, app)
        seen = self.starts.get(key, []) if key else []
        return seen[0] if len(seen) >= STARTS_AGREE and len(set(seen)) == 1 else None

    def note_start(self, request: str, app: str, step: str) -> None:
        """Only steps that open, switch or select, and never a typed word: a
        link with a search in it is left out."""
        key = self._start_key(request, app)
        if key is None:
            return
        safe = safe_line(step) if step else None
        if safe is not None and safe.startswith("open") and "?" in safe:
            safe = None
        # Another start is remembered as such: the next ones have to agree again.
        starts = self.starts
        prev = starts.get(key)
        updated = [*(prev or ()), safe or ""][-STARTS_AGREE:]
        if key in starts and updated == prev:
            return
        starts[key] = updated
        if len(starts) > MAX_STARTS:
            starts.pop(next(iter(starts)))
        self._write(STARTS_NAME, starts)

    @property
    def starts(self) -> dict[str, list[str]]:
        if self._starts is None:
            try:
                data = json.loads(self.path.with_name(STARTS_NAME).read_text(encoding="utf-8")) if self.path else {}
            except (OSError, ValueError):
                data = {}
            data = data if isinstance(data, dict) else {}
            self._starts = {
                k: v
                for k, v in data.items()
                if isinstance(v, list) and all(isinstance(x, str) and (not x or safe_line(x) == x) for x in v)
            }
        return self._starts

    def learn(self, request: str, app: str, steps: list[str]) -> Plan | None:
        plan = make_plan(request, app, steps)
        if plan is None or not all(usable(s) for s in plan.steps):
            return None
        self._plans = [p for p in self.plans if (p.pattern.casefold(), p.app) != (plan.pattern.casefold(), app)]
        self._plans.append(plan)
        self._plans = sorted(self._plans, key=lambda p: p.used)[-MAX_PLANS:]
        self._save()
        return plan

    def forget(self, plan: Plan | None = None) -> int:
        """Drop one plan, or all of them."""
        before = len(self.plans)
        self._plans = [] if plan is None else [p for p in self.plans if p is not plan]
        self._save()
        if plan is None:
            self._starts = {}
            self._write(STARTS_NAME, {})
        return before - len(self._plans)


_STORES: dict[str, PlanMemory] = {}

