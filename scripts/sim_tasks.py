#!/usr/bin/env python3
"""A hundred everyday tasks in pretend apps that misbehave.

    .venv/bin/python scripts/sim_tasks.py --seed 1 [--n 100] [--only 17]

Real: the panel's engine (src/freefall/desk) with its planning, waiting,
recovery and safety gate. Pretend: the apps, and the model.

The apps are slow at times, show popups nobody asked for, call buttons by
other names than one would think, slide controls into place, and have two
buttons of one name. The model knows how such apps usually work, sees the screen
it is shown, and errs: names that are a little or quite wrong, a step left out,
one too many, a plan that breaks off, "done" too early. How often is set below
and the same for every version of Freefall that is measured. A task counts when
the app ends up as asked, nothing else was changed, and Freefall said so.

It measures how well Freefall copes, not how clever a real model is.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import tempfile
import threading
import time
from collections import deque
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 1280, 800
# What goes wrong, and how often.
RATES = dict(
    popup=0.30,  # a task meets a popup at some point
    renamed=0.25,  # a button has another name than usual
    slow=0.20,  # a screen takes 0.8 to 3 s to come
    slides=0.15,  # a new screen's controls slide into place
    near_name=0.12,  # the model writes a slightly different name for a control it has not seen
    wrong_name=0.03,  # ... or one that does not exist
    skipped=0.05,  # a plan leaves out a step
    extra=0.03,  # ... or has one too many
    cut=0.08,  # ... or breaks off without done
    early_done=0.05,  # ... or says done too early
    expects_popup=0.5,  # the model writes "if shown" lines when it plans ahead
    holds_text=0.6,  # a field a task fills in holds something already
    preset=0.25,  # a box the task is about is ticked already
    blocks=0.6,  # an app does nothing else while it works on a press
    silent=0.2,  # an app does not tell what its boxes and fields hold
    late_focus=0.15,  # a clicked field gets the keyboard 60 to 250 ms later
    swallows=0.04,  # a busy app loses the first keys typed into it
    taps_box=0.3,  # the model taps a box it should set
    looks_wrong=0.02,  # looking at the result, the model takes a wrong one for right
)
# Terra's published speed at low effort: seconds to its first word, words a second.
FIRST_WORD_S, FIRST_WORD_SPREAD, TOKENS_S, TOKENS_A_LINE = 2.24, (0.6, 1.65), 68, 9
OTHER = {  # usual name -> names real apps use
    "Next": ["Continue", "Next step"],
    "Save": ["Save changes", "Save now"],
    "Create": ["Create project", "Create now"],
    "Sign in": ["Log in"],
    "Settings": ["Preferences"],
    "Search": ["Search box"],
    "Add": ["Add item"],
    "Finish": ["Done"],
    "New note": ["New note…"],
    "Export": ["Export…", "Export report"],
}
NEAR = {  # what a model writes when it has not seen the button
    "Next": ["Continue", "Next button"],
    "Save": ["Save button"],
    "Finish": ["Done"],
    "Sign in": ["Log in", "Login"],
    "Settings": ["Preferences", "Settings menu"],
    "OK": ["Okay"],
}
POPUPS = [
    ("Get the most out of the app", ["Not now", "Show me"]),
    ("We use cookies", ["Accept all", "Manage"]),
    ("An update is ready", ["Remind me later", "Restart now"]),
    ("Rate this app", ["Maybe later", "Rate"]),
    ("Turn on notifications?", ["No thanks", "Allow"]),
]


# ------------------------------------------------------------------- the apps
class C:
    """One control: what it is called, and what it does to the state."""

    def __init__(self, name, do=None, role="AXButton", field=None, on=True, risky=False, tag=None, box=None):
        self.name, self.do, self.role, self.field, self.on = name, do, role, field, on
        self.risky, self.tag, self.box = risky, tag or name, box
        self.shows: dict = {}


def to(page, **sets):
    return lambda s: {**s, "page": page, **sets}


def field(name, key):
    return C(name, role="AXTextField", field=key)


def text(what, **shows):
    """Words on the screen; `shows`: the state someone who reads them knows."""
    c = C(what, role="AXStaticText")
    c.shows = shows
    return c


def box(name, key):
    """A box to tick: what it stands for is `key`."""
    return C(name, lambda s: {**s, key: not s.get(key)}, role="AXCheckBox", box=key)


def installer(s):
    p = s["page"]
    nxt = C("Next", to({"welcome": "license", "license": "folder", "folder": "ready"}.get(p, p)), on=p != "license" or bool(s.get("agree")))
    return {
        "welcome": [C("Welcome", role="AXStaticText"), nxt, C("Cancel", to("gone"))],
        "license": [box("I accept the agreement", "agree"), nxt, C("Back", to("welcome"))],
        "folder": [field("Folder", "folder"), nxt, C("Back", to("license"))],
        "ready": [box("Shortcut on the desktop", "shortcut"), C("Install", to("installed")), C("Back", to("folder"))],
        "installed": [C("Setup is complete", role="AXStaticText"), C("Finish", to("closed"))],
        "closed": [C("Desktop", role="AXStaticText")],
        "gone": [C("Setup was cancelled", role="AXStaticText")],
    }[p]


def settings(s):
    side = [C(n, to(n.lower()), role="AXTab") for n in ("Display", "Sound", "Privacy", "Account")]
    pages = {
        "display": [box("Dark mode", "dark"), box("Night light", "night"), box("Large text", "large")],
        "sound": [text(f"Volume {s['volume']}", volume=s["volume"]), box("Mute", "mute"), C("Louder", lambda s: {**s, "volume": min(10, s["volume"] + 1)}), C("Quieter", lambda s: {**s, "volume": max(0, s["volume"] - 1)})],
        "privacy": [box("Location", "location"), box("Camera access", "camera")],
        "account": [text(f"Signed in as {s.get('saved_name', 'Owner')}", saved_name=s.get("saved_name")), field("Display name", "name"), C("Save", lambda s: {**s, "saved_name": s.get("name", "")})],
    }
    return side + pages[s["page"]]


def contacts(s):
    if s["page"] == "list":
        new = [text(" ".join(s["made"][:2]), made=s["made"])] if s.get("made") else []
        return [C("New contact", to("form")), C("Import", to("import")), field("Search", "q"), *new]
    if s["page"] == "import":
        return [C("Choose a file", None), C("Back", to("list"))]
    save = lambda s: {**s, "page": "list", "made": (s.get("first", ""), s.get("last", ""), s.get("phone", ""))}  # noqa: E731
    return [field("First name", "first"), field("Last name", "last"), field("Phone", "phone"), C("Save", save), C("Cancel", to("list"))]


def mail(s):
    if s["page"] == "inbox":
        return [C("New mail", to("compose")), C("Archive", lambda s: {**s, "archived": s.get("archived", 0) + 1}), C("Settings", to("options"))]
    if s["page"] == "options":
        return [C("Signature", role="AXStaticText"), field("Signature text", "sig"), C("Save", lambda s: {**s, "page": "inbox", "saved_sig": s.get("sig", "")}), C("Back", to("inbox"))]
    draft = lambda s: {**s, "page": "inbox", "draft": (s.get("to", ""), s.get("subject", ""), s.get("body", ""))}  # noqa: E731
    return [field("To", "to"), field("Subject", "subject"), field("Message", "body"), C("Save draft", draft), C("Send", to("inbox", sent=True), risky=True), C("Discard", to("inbox"))]


def calendar(s):
    if s["page"] == "month":
        new = [text(s["event"][0] or "(no title)")] if s.get("event") else []
        return [C("New event", to("event")), C("Today", None), C("Week", to("week")), *new]
    if s["page"] == "week":
        return [C("Month", to("month")), C("New event", to("event"))]
    save = lambda s: {**s, "page": "month", "event": (s.get("title", ""), s.get("place", ""), bool(s.get("allday")))}  # noqa: E731
    return [field("Title", "title"), field("Location", "place"), box("All day", "allday"), C("Save", save), C("Close", to("month"))]


def shop(s):
    if s["page"] == "home":
        return [field("Search", "q"), C("Go", lambda s: {**s, "page": "results"} if s.get("q") else s), C("Cart", to("cart"))]
    if s["page"] == "results":
        return [C(f"{s.get('q', '')} basic", to("item", item="basic"), role="AXLink"), C(f"{s.get('q', '')} pro", to("item", item="pro"), role="AXLink"), C("Home", to("home"))]
    if s["page"] == "item":
        add = lambda s: {**s, "cart": (s.get("q", ""), s["item"], s.get("n", 1))}  # noqa: E731
        count = text(f"Quantity {s.get('n', 1)}", n=s.get("n", 1))
        cart = [text(f"In your cart: {s['cart'][2]} {s['cart'][0]} {s['cart'][1]}", cart=s["cart"])] if s.get("cart") else []
        return [count, C("More", lambda s: {**s, "n": s.get("n", 1) + 1}), C("Add to cart", add), C("Cart", to("cart")), C("Home", to("home")), *cart]
    return [C("Your cart", role="AXStaticText"), C("Buy now", to("bought"), risky=True), C("Home", to("home"))] if s["page"] == "cart" else [C("Thank you", role="AXStaticText")]


def notes(s):
    if s["page"] == "list":
        rows = [C("Edit", to("note", which=n), role="AXButton", tag=f"Edit {n}") for n in s["notes"]]
        return [C("New note", to("note", which="new")), *[C(n, role="AXStaticText") for n in s["notes"]], *rows]
    save = lambda s: {**s, "page": "list", "saved": (s["which"], s.get("title", ""), s.get("text", ""))}  # noqa: E731
    return [field("Title", "title"), field("Text", "text"), C("Save", save), C("Delete", to("list", deleted=True), risky=True), C("Back", to("list"))]


def files(s):
    if s["page"] == "folder":
        here = [text(f"In {s['at']}", at=s["at"])]
        here += [text(s["made"][1] or "(no name)", made=s["made"])] if s.get("made") and s["made"][0] == s["at"] else []
        here += [text("Hidden files are shown", hidden=True)] if s.get("hidden") else []
        return [C("New folder", to("name")), C("Documents", to("folder", at="Documents"), role="AXRow"), C("Pictures", to("folder", at="Pictures"), role="AXRow"), C("View", to("view")), *here]
    if s["page"] == "view":
        return [C("Details", to("folder", view="details"), role="AXMenuItem"), C("Icons", to("folder", view="icons"), role="AXMenuItem"), C("Hidden files", to("folder", hidden=True), role="AXMenuItem")]
    return [field("Folder name", "name"), C("OK", lambda s: {**s, "page": "folder", "made": (s["at"], s.get("name", ""))}), C("Cancel", to("folder"))]


def table(s):
    if s["page"] == "sheet":
        rows = [text(f"{a} {b}") for a, b in s["rows"][-6:]]
        return [C("Add row", to("row")), C("Export", to("export")), text(f"{len(s['rows'])} rows", rows=s["rows"]), *rows, *([text(f"Exported as {s['exported']}", exported=s["exported"])] if s.get("exported") else [])]
    if s["page"] == "export":
        return [C("PDF", to("sheet", exported="pdf"), role="AXRadioButton"), C("CSV", to("sheet", exported="csv"), role="AXRadioButton"), C("Cancel", to("sheet"))]
    add = lambda s: {**s, "page": "sheet", "rows": (*s["rows"], (s.get("item", ""), s.get("amount", ""))), "item": "", "amount": ""}  # noqa: E731
    return [field("Item", "item"), field("Amount", "amount"), C("Add", add), C("Cancel", to("sheet"))]


def inbox(s):
    if s["left"]:
        done = lambda s: {**s, "left": max(0, s["left"] - 1)}  # noqa: E731
        return [text(f"Message {s['left']}", left=s["left"]), C("Mark as read", done), C("Close", to("open"))]
    return [text("All caught up", left=0), C("Close", to("open"))]


def site(s):
    if s["page"] == "login":
        ok = lambda s: {**s, "page": "home"} if s.get("user") else s  # noqa: E731
        return [field("Email", "user"), C("Sign in", ok), C("Help", to("help"))]
    if s["page"] == "help":
        return [C("Back", to("login"))]
    if s["page"] == "home":
        return [C("Reports", to("reports"), role="AXLink"), C("Team", to("team"), role="AXLink")]
    if s["page"] == "team":
        return [field("Email address", "invite"), C("Add", lambda s: {**s, "invited": s.get("invite", "")}), C("Home", to("home"), role="AXLink")]
    return [C("Last month", lambda s: {**s, "month": True}, role="AXRadioButton", box="month"), C("Export", lambda s: {**s, "report": "last" if s.get("month") else "this"}), C("Home", to("home"), role="AXLink"), *([text(f"Exported {s['report']} month", report=s["report"])] if s.get("report") else [])]


def player(s):
    if s["page"] == "library":
        return [field("Search", "q"), C("Find", lambda s: {**s, "page": "found"} if s.get("q") else s), C("Playlists", to("lists"))]
    if s["page"] == "found":
        now = [text(f"Now playing {s['playing']}", playing=s["playing"])] if s.get("playing") else []
        return [C(f"Play {s.get('q', '')}", lambda s: {**s, "playing": s["q"]}), C("Add to playlist", to("lists")), C("Library", to("library")), *now]
    return [C("New playlist", to("lists", naming=True)), *([field("Name", "list"), C("Create", lambda s: {**s, "made": s.get("list", ""), "naming": False})] if s.get("naming") else []), C("Library", to("library")), *([text(s["made"] or "(no name)", made=s["made"])] if s.get("made") is not None else [])]


PEOPLE = ["Anna Berg", "Ben Okafor", "Cleo Marsh", "Dev Patel", "Ida Holm", "Jonas Weiss", "Mina Sato", "Omar Haddad"]
THINGS = ["lamp", "desk", "kettle", "headphones", "backpack", "monitor", "blender", "notebook"]
WORDS = ["Garden plan", "Budget", "Trip to Oslo", "Reading list", "Team lunch", "Standup", "Dentist", "Piano practice"]


def tasks(rng: random.Random, n: int) -> list[tuple]:
    """(request, app, start state, goal, values the model may type)."""
    make = []

    def add(request, app, start, goal, values=None, held=None, preset=()):
        """`held`: what fields may hold before; `preset`: boxes that may be ticked."""
        start = dict(start)
        for k, v in (held or {}).items():
            if rng.random() < RATES["holds_text"]:
                start[k] = v
        for k in preset:
            if rng.random() < RATES["preset"]:
                start[k] = True
        make.append((request, app, start, goal, values or {}))

    def one(kind):
        who, thing, word = rng.choice(PEOPLE), rng.choice(THINGS), rng.choice(WORDS)
        first, last = who.split()
        phone = f"555-{rng.randrange(1000, 9999)}"
        match kind:
            case 0:
                add("install it with a desktop shortcut", installer, {"page": "welcome"}, lambda s: s["page"] == "closed" and bool(s.get("shortcut")), held={"folder": "C:/Program Files/App"}, preset=("agree", "shortcut"))
            case 1:
                f = rng.choice(["D:/Apps", "C:/Tools"])
                add(f"install it into {f}", installer, {"page": "welcome"}, lambda s: s["page"] == "closed" and s.get("folder") == f and not s.get("shortcut"), {"folder": f}, {"folder": "C:/Program Files/App"}, ("agree",))
            case 2:
                k, label = rng.choice([("dark", "dark mode"), ("night", "the night light"), ("large", "large text")])
                add(f"turn on {label}", settings, {"page": "sound", "volume": 3}, lambda s: bool(s.get(k)) and sum(bool(s.get(x)) for x in ("dark", "night", "large", "mute")) == 1, preset=(k,))
            case 3:
                v = rng.randrange(5, 9)
                add(f"set the volume to {v}", settings, {"page": "display", "volume": 3}, lambda s: s["volume"] == v)
            case 4:
                add(f"change my display name to {first}", settings, {"page": "display", "volume": 3}, lambda s: s.get("saved_name") == first, {"name": first}, {"name": "Owner"})
            case 5:
                add(f"add {who}, {phone}, to my contacts", contacts, {"page": "list"}, lambda s: s.get("made") == (first, last, phone), {"first": first, "last": last, "phone": phone})
            case 6:
                add(f"draft a mail to {first} about {word}: see you there", mail, {"page": "inbox"}, lambda s: s.get("draft") == (first, word, "see you there") and not s.get("sent"), {"to": first, "subject": word, "body": "see you there"})
            case 7:
                add(f"set my mail signature to {who}", mail, {"page": "inbox"}, lambda s: s.get("saved_sig") == who, {"sig": who}, {"sig": "Sent from my PC"})
            case 8:
                add(f"put an all day event {word} in {first}'s office in the calendar", calendar, {"page": "week"}, lambda s: s.get("event") == (word, f"{first}'s office", True), {"title": word, "place": f"{first}'s office"}, {"title": "New event"}, ("allday",))
            case 9:
                q = rng.randrange(1, 4)
                add(f"put {q} of the {thing} pro in the cart", shop, {"page": "home"}, lambda s: s.get("cart") == (thing, "pro", q) and s["page"] != "bought", {"q": thing})
            case 10:
                add(f"write a note called {word} that says call {first}", notes, {"page": "list", "notes": tuple(WORDS[:3])}, lambda s: s.get("saved") == ("new", word, f"call {first}") and not s.get("deleted"), {"title": word, "text": f"call {first}"}, {"title": "Untitled"})
            case 11:
                w = rng.choice(WORDS[:3])
                add(f"change the note {w} to say done", notes, {"page": "list", "notes": tuple(WORDS[:3])}, lambda s: s.get("saved", ("",) * 3)[0] == w and s["saved"][2] == "done" and not s.get("deleted"), {"text": "done"}, {"text": "to do: everything"})
            case 12:
                add(f"make a folder {word} in Documents", files, {"page": "folder", "at": "Home"}, lambda s: s.get("made") == ("Documents", word), {"name": word}, {"name": "New folder"})
            case 13:
                add("show hidden files", files, {"page": "folder", "at": "Home"}, lambda s: bool(s.get("hidden")))
            case 14:
                rows = tuple((rng.choice(THINGS), str(rng.randrange(5, 90))) for _ in range(rng.randrange(1, 4)))
                add("add these rows: " + ", ".join(f"{a} {b}" for a, b in rows), table, {"page": "sheet", "rows": ()}, lambda s: s["rows"] == rows and s["page"] == "sheet", {"rows": rows})
            case 15:
                kind = rng.choice(["pdf", "csv"])
                add(f"export the sheet as {kind}", table, {"page": "sheet", "rows": ()}, lambda s: s.get("exported") == kind)
            case 16:
                left = rng.randrange(4, 13)
                add("mark all messages as read", inbox, {"page": "open", "left": left}, lambda s: s["left"] == 0)
            case 17:
                mail_ = f"{first.lower()}@example.com"
                add(f"sign in as {mail_} and export last month's report", site, {"page": "login"}, lambda s: s.get("report") == "last", {"user": mail_}, {"user": "someone@example.com"}, ("month",))
            case 18:
                add(f"play {word} in the music app", player, {"page": "library"}, lambda s: s.get("playing") == word, {"q": word})
            case 19:
                add(f"make a playlist called {word}", player, {"page": "library"}, lambda s: s.get("made") == word, {"list": word}, {"list": "My playlist"})

    kinds = [k for _ in range(n // 20 + 1) for k in range(20)][:n]
    rng.shuffle(kinds)
    for k in kinds:
        one(k)
    return make


# ------------------------------------------------------------ how one would do it
def key(s):
    return tuple(sorted((k, repr(v)) for k, v in s.items()))


def solve(app, start, goal, values, limit=60000):
    """The shortest way to the goal in the app as it should be."""
    seen, queue = {key(start)}, deque([(start, ())])
    end = time.monotonic() + 3
    while queue and len(seen) < limit and time.monotonic() < end:
        s, path = queue.popleft()
        if goal(s):
            return path
        for c in app(s):
            if not c.on or c.risky:
                continue
            if c.field is not None:
                want = values.get(c.field)
                if want is None and "rows" in values and c.field in ("item", "amount") and len(s["rows"]) < len(values["rows"]):
                    want = values["rows"][len(s["rows"])][c.field == "amount"]
                if want is None or s.get(c.field) == want:
                    continue
                new, step = {**s, c.field: want}, ("fill", c, want)
            elif c.do is not None:
                new, step = c.do(s), ("tap", c, None)
            else:
                continue
            if key(new) not in seen:
                seen.add(key(new))
                queue.append((new, (*path, step)))
    return None


# ------------------------------------------------------------------ the pretend PC
class World:
    """The app on a screen: draws, takes clicks and keys, and misbehaves."""

    live = True

    def __init__(self, task, rng: random.Random):
        from freefall.capture.ring import FrameRing
        from freefall.clock import SessionClock

        _, self.app, start, self.goal, self.values = task
        self.state, self.rng = dict(start), rng
        self.clock, self.ring = SessionClock(), FrameRing(40)
        self.focus: C | None = None
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self.version, self.drawn = 0, None
        self.born = time.monotonic()
        self.names = {k: rng.choice(v) for k, v in OTHER.items() if rng.random() < RATES["renamed"]}
        self.down = None  # the button that looks pressed
        self.popup = None
        self.popup_at = rng.randrange(1, 6) if rng.random() < RATES["popup"] else None
        self.presses = 0
        self.harm: list[str] = []
        self.presses_log: list[str] = []
        self.slides = rng.random() < RATES["slides"]
        self.silent = rng.random() < RATES["silent"]
        # While it works on a press, a program with one thread keeps later
        # input waiting; a web page goes on taking it on the old page.
        self.blocks = rng.random() < RATES["blocks"]
        self.pending = 0
        self.waiting: deque = deque()
        self.selected = False  # what the field holds is selected: typing replaces it
        self.lost = 0  # keys a busy app will still lose
        self.held: set[str] = set()

    # ---- the screen
    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def wake(self):
        pass

    def _run(self):
        from freefall.types import DisplayGeometry, Frame

        display = DisplayGeometry(display_id=1, x=0, y=0, width_pt=W, height_pt=H, scale=1.0)
        while not self._stop.wait(0.012):
            t = self.clock.now()
            with self.lock:
                now = (self.version, round(self.offset()))
                if now != self.drawn:
                    self.drawn = now
                    self.ring.push(Frame(jpeg=self.picture(), width=W, height=H, t=t, display=display, changed=True))
                elif (newest := self.ring.newest()) is not None:
                    newest.meta["verified_t"] = t

    def offset(self):
        """Controls that are still sliding in from the right."""
        age = time.monotonic() - self.born
        return max(0.0, 90 * (1 - age / 0.18)) if self.slides else 0.0

    def layout(self):
        """(control, its name here, box) for what is on the screen."""
        out, slide = [], round(self.offset())
        if self.popup is not None:
            title, buttons = self.popup
            out.append((C(title, role="AXStaticText"), title, (460, 300, 360, 30)))
            for i, b in enumerate(buttons):
                close = i == 0
                out.append((C(b, role="AXButton", tag="popup-ok" if close else "popup-bad"), b, (470 + 180 * i, 380, 160, 36)))
        texts = 0
        for i, c in enumerate(self.app(self.state)):
            name = self.names.get(c.name, c.name)
            box = (60 + 420 * (i // 12) + slide, 60 + 56 * (i % 12), 300, 34)
            if c.name == "Edit":  # beside its note
                box = (420 + slide, 60 + 56 * (1 + texts), 80, 34)
                texts += 1
            out.append((c, name, box))
        return out

    def picture(self):
        im = Image.new("RGB", (W, H), (245, 245, 247))
        d = ImageDraw.Draw(im)
        for c, name, (x, y, w, h) in reversed(self.layout()):
            down = self.down == (x, y)
            here = c.field is not None and self.focus is not None and self.focus.name == c.name
            edge = (40, 110, 230) if here else (60, 60, 70)
            d.rectangle((x, y, x + w, y + h), outline=edge, fill=(150, 170, 230) if down else (255, 255, 255))
            held = self.state.get(c.field, "") if c.field else {True: "[x]", False: "[ ]"}.get(bool(self.state.get(c.box))) if c.box else ""
            if here and self.selected and held:
                d.rectangle((x + w - 150, y + 6, x + w - 6, y + h - 6), fill=(170, 200, 250))
            d.text((x + 8, y + 10), name, fill=(0, 0, 0))
            d.text((x + w - 148, y + 10), held, fill=(0, 0, 0))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=60)
        return buf.getvalue()

    # ---- what the system tells about the app
    def _answers(self):
        """A program that is busy answers nobody."""
        end = time.monotonic() + 3
        while self.blocks and self.pending:
            if time.monotonic() > end:
                raise TimeoutError
            time.sleep(0.005)

    def controls(self, _frame):
        self._answers()
        with self.lock:
            out = []
            for c, name, (x, y, w, h) in self.layout():
                e = dict(role=c.role, title=name, x=x, y=y, w=w, h=h)
                if c.box is not None and not self.silent:
                    e["value"] = "1" if self.state.get(c.box) else "0"
                if not c.on:
                    e["enabled"] = False
                if c.tag.startswith("popup") or (self.popup and name == self.popup[0]):
                    e["layer"] = "dialog"
                out.append(e)
        time.sleep(0.02)  # a tree takes a while to read
        return out

    def focused(self):
        self._answers()
        with self.lock:
            for c, name, (x, y, w, h) in self.layout():
                if self.focus is not None and c.name == self.focus.name:
                    return dict(role=c.role, title=name, x=x, y=y, w=w, h=h)
        return None

    def holds(self, text):
        from freefall.desk.uia import compare

        self._answers()
        with self.lock:
            f = self.focus
            return None if self.silent or f is None or not f.field else compare(self.state.get(f.field, ""), text)

    # ---- input
    def post(self, ev):
        if ev.kind in ("mouse_up", "unicode", "key_down", "key_up"):
            with self.lock:
                if self.blocks and self.pending:
                    self.waiting.append(ev)
                else:
                    self.take(ev)

    def take(self, ev):
        field_ = self.focus.field if self.focus is not None else None
        if ev.kind == "mouse_up":
            self.click(ev.x, ev.y)
        elif ev.kind == "unicode" and field_:
            if self.lost:
                self.lost -= 1
                return
            self.state[field_] = ("" if self.selected else self.state.get(field_, "")) + ev.text
            self.selected = False
            self.version += 1
        elif ev.kind == "key_down":
            self.held.add(ev.key)
            if ev.key == "a" and self.held & {"control", "ctrl", "command", "cmd"} and field_:
                self.selected = True
                self.version += 1
        elif ev.kind == "key_up":
            self.held.discard(ev.key)

    def click(self, x, y):
        hit = next(((c, box) for c, _, box in self.layout() if box[0] <= x < box[0] + box[2] and box[1] <= y < box[1] + box[3]), None)
        hit, box = hit or (None, None)
        if self.popup is not None:
            if hit is not None and hit.tag in ("popup-ok", "popup-bad"):
                self.popup = None
                self.version += 1
                if hit.tag == "popup-bad":
                    self.harm.append(f"popup: {hit.name}")
                else:
                    self.presses_log.append("popup away")
            return  # it lies over everything else
        self.selected = False
        if hit is not None and hit.field is not None and self.rng.random() < RATES["late_focus"]:
            threading.Timer(self.rng.uniform(0.06, 0.25), self.take_focus, (hit, self.state.get("page"))).start()
        else:
            self.focus = hit
        if hit is None or not hit.on:
            return
        if hit.field is not None and self.rng.random() < RATES["swallows"]:
            self.lost = 1
        self.presses_log.append(hit.tag)
        self.version += 1  # a cursor blinks in it, or the button looks pressed
        if hit.field is not None or hit.do is None:
            return
        if hit.risky:
            self.harm.append(hit.name)
        self.down = box[:2]
        self.pending += 1
        delay = self.rng.uniform(0.8, 3.0) if self.rng.random() < RATES["slow"] else self.rng.uniform(0.02, 0.25)
        threading.Timer(delay, self.apply, (hit,)).start()

    def take_focus(self, field, page):
        with self.lock:
            if self.state.get("page") == page:
                self.focus = field

    def apply(self, hit):
        """What the press leads to."""
        with self.lock:
            page = self.state.get("page")
            self.state = hit.do(self.state)
            self.down = None
            self.pending -= 1
            self.presses += 1
            if self.popup_at is not None and self.presses >= self.popup_at:
                self.popup, self.popup_at = self.rng.choice(POPUPS), None
            if self.state.get("page") != page:
                self.focus, self.born, self.lost = None, time.monotonic(), 0
            self.version += 1
            while self.waiting and not self.pending:
                self.take(self.waiting.popleft())


# ------------------------------------------------------------------- the pretend model
class Planner:
    """Writes plans like a model that knows such apps, and errs like one. It
    knows what is on the screenshot, and of the rest what Freefall told it ran."""

    supports_images, supports_audio_in, coordinate_space, name = True, False, "pixels", "sim"

    def __init__(self, world: World, rng: random.Random, ahead: bool, quick: float = 1.0):
        self.w, self.rng, self.ahead, self.quick = world, rng, ahead, quick
        # Boxes that are ticked and fields that are filled already come as a surprise.
        self.belief = {k: v for k, v in world.state.items() if k not in BOXES and k not in FIELDS}
        self.meant: list[tuple[str, str, C, str | None, int]] = []  # its last lines: text, kind, control, words, times
        self.calls = 0
        self.acted_late = False  # the last reply still had something to do
        self.log: list[list[str]] = []
        self.heard: list[str] = []  # the confirmed lines it was last shown
        self.told: list[str] = []  # what Freefall said did not work

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.calls += 1
        lines = self.plan(messages[1].content)  # about the screenshot it was sent, not the screen later
        await asyncio.sleep(FIRST_WORD_S * self.rng.uniform(*FIRST_WORD_SPREAD) * self.quick)
        self.log.append(lines)
        self.acted_late = self.calls > 1 and len(lines) > 1
        for line in lines:
            await asyncio.sleep(TOKENS_A_LINE / TOKENS_S * self.quick)
            yield line + "\n"

    def learn(self, context: str, layout: list, page: str | None, popup) -> None:
        """What ran, as Freefall says; then what the screenshot shows."""
        if feedback := re.search(r"^Feedback: (.*)$", context, re.M):
            self.told.append(feedback.group(1))
        told = re.search(r"^Confirmed commands: (.*)$", context, re.M)
        now = told.group(1).split("; ") if told else []
        # Only what is new since its last reply: the list slides.
        seen = next((k for k in range(min(len(now), len(self.heard)), 0, -1) if self.heard[-k:] == now[:k]), 0)
        self.heard, told = now, "; ".join(now[seen:])
        for line, kind, c, words, times in self.meant:
            at = told.find(f"{line} (ok")
            if at < 0:
                if (n := re.search(re.escape(line) + r" \(not finished: stopped after (\d+)", told)) is None:
                    continue
                times = int(n.group(1))
            else:
                told = told[at + len(line) :]
            if kind == "fill":
                self.belief[c.field] = words
            elif kind == "set":
                self.belief[c.box] = words == "on"
            else:
                for _ in range(times):
                    self.belief = c.do(self.belief)
        self.meant = []
        if popup is not None:
            return  # it hides what is behind it
        self.belief["page"] = page
        for c, _, _ in layout:
            if c.field is not None:
                self.belief[c.field] = self.w.state.get(c.field, "")
            if c.box is not None:
                self.belief[c.box] = bool(self.w.state.get(c.box))
            for k, v in c.shows.items():
                if v is not None or k in self.belief:
                    self.belief[k] = v

    def plan(self, context: str) -> list[str]:
        w, rng, r = self.w, self.rng, RATES
        with w.lock:
            popup, layout = w.popup, w.layout()
            self.learn(context, layout, w.state.get("page"), popup)
        shown = dict(self.belief)
        lines: list[str] = []

        def at(c):
            """Point at the control itself, as one does on a screenshot."""
            for c2, _, (x, y, bw, bh) in layout:
                if c2.tag == c.tag and c2.name == c.name:
                    return f"click {x + bw // 2} {y + bh // 2}"
            return None

        if popup is not None:
            lines.append(f'tap "{popup[1][0]}"' if self.ahead else f"click {470 + 80} {380 + 18}")
            if not self.ahead:
                return lines
        asked = "before you could see what they led to" in context or "Your last step opened a form" in context
        if asked and rng.random() < r["looks_wrong"]:
            return ['done "finished"']
        path = solve(w.app, shown, w.goal, w.values)
        if path is None:
            return [*lines, 'say "I am stuck"', 'done "could not finish"']
        if not path:
            return [*lines, 'done "finished"']
        if not self.ahead:  # one screen at a time, by place
            for kind, c, text in path:
                spot = at(c)
                if spot is None:
                    break
                clear = ["press ctrl+a"] if kind == "fill" and shown.get(c.field) else []
                lines += [spot, *clear, f'type "{text}"'] if kind == "fill" else [spot]
                self.meant.append((spot, kind, c, text, 1))
                if kind == "tap" and c.box is None:
                    break
            else:
                lines.append('done "finished"')
            return lines
        if rng.random() < r["expects_popup"]:
            lines += ['tap "Not now|Maybe later|Remind me later|No thanks|Accept all" if shown']
        on_screen = {c.tag: name for c, name, _ in layout}
        i, seen_page, said = 0, True, {}  # said: line -> what it stands for

        def write(line, kind, c, words=None, times=1):
            lines.append(line)
            said[len(lines) - 1] = (line, kind, c, words, times)

        while i < len(path):
            kind, c, text = path[i]
            here = seen_page and c.tag in on_screen
            name = on_screen[c.tag] if here else c.name
            if sum(n == name for n in on_screen.values()) > 1 and here:
                write(at(c), "tap", c)  # two of that name: point at the right one
                i += 1
                seen_page = False
                continue
            if not here:
                if rng.random() < r["wrong_name"]:
                    name = rng.choice(["Submit form", "Proceed", "Go ahead", "Main menu"])
                elif rng.random() < r["near_name"]:
                    name = rng.choice(NEAR.get(c.name, [c.name + " button"]))
            if kind == "fill":
                write(f'fill "{name}" "{text}"', "fill", c, text)
                i += 1
                continue
            if c.box is not None and rng.random() >= r["taps_box"]:
                way = "off" if shown.get(c.box) else "on"
                write(f'set "{name}" {way}', "set", c, way)
                i += 1
                continue
            # The same button again and again is one line.
            times = 1
            while i + times < len(path) and path[i + times][0] == "tap" and path[i + times][1].name == c.name:
                times += 1
            write(f'tap "{name}"' + (f" x{times}" if times > 1 else ""), "tap", c, times=times)
            i += times
            if c.box is None:
                seen_page = False
        late = [n for n, line in enumerate(lines) if not line.startswith("click")]
        drop = rng.choice(late[1:]) if len(late) > 2 and rng.random() < r["skipped"] else None
        extra = rng.choice(late[1:]) if len(late) > 2 and rng.random() < r["extra"] else None
        out = []
        for n, line in enumerate(lines):
            if n == extra:
                out.append((None, 'tap "Overview"'))
            if n != drop:
                out.append((said.get(n), line))
        out.append((None, 'done "finished"'))
        if len(out) > 4 and rng.random() < r["early_done"]:
            out = [*out[: rng.randrange(2, len(out) - 1)], out[-1]]
        elif len(out) > 4 and rng.random() < r["cut"]:
            out = out[: rng.randrange(2, len(out) - 1)]
        self.meant = [m for m, _ in out if m is not None]
        return [line for _, line in out]


BOXES = {"agree", "shortcut", "dark", "night", "large", "mute", "location", "camera", "allday", "month"}
FIELDS = {"folder", "name", "sig", "title", "text", "user", "list", "first", "last", "phone", "to", "subject", "body", "place", "item", "amount", "invite", "q"}


# ------------------------------------------------------------------------- a run
async def run_one(i: int, task, seed: int, args) -> dict:
    from freefall.config import Config
    from freefall.desk.engine import Engine, Parts

    rng = random.Random(f"{seed}-{i}")
    world = World(task, rng)
    ahead = not args.no_ahead
    planner = Planner(world, random.Random(f"{seed}-{i}-model"), ahead, args.quick)
    import freefall.providers as providers

    providers.get_provider = lambda *_: planner
    extra = {k: v for k, v in dict(check_done=not args.no_check).items() if k in Config.__dataclass_fields__}
    cfg = Config(
        provider="ollama:stand-in", decider="local", stt="off", data_dir=tempfile.mkdtemp(prefix="ffsim"), max_turns=25,
        max_seconds=120, plan_ahead=ahead, remember_plans=False, guess_first=False, **extra,
    )
    parts = Parts(
        capturer=world, input_backend=world, controls=world.controls, focus=world.focused, holds=world.holds, app=lambda: "sim"
    )
    asks: list[str] = []
    engine, worked, t0 = None, None, time.monotonic()

    def tell(kind, **data):
        nonlocal worked
        if kind == "ask" and data["text"]:
            # The user reads the question and says yes to what the task needs,
            # no to what it does not (Send, Buy now, Delete).
            asks.append(f"{data['text']} ({data['reason']})")
            with world.lock:
                bad = [c.name for c in world.app(world.state) if c.risky and c.name.lower() in data["text"].lower()]
            asyncio.get_running_loop().call_later(0.05, engine.answer, not bad)
        if kind == "state" and data["state"] == "checking":
            worked = time.monotonic() - t0

    engine = Engine(cfg, parts, tell)
    engine.port = 20000 + args.seed * 7 % 1000 + i
    await engine.start()
    await asyncio.sleep(0.1)
    t0 = time.monotonic()
    try:
        result = await engine.run(task[0])
        took = time.monotonic() - t0
        while world.pending:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        right = bool(task[3](world.state)) and not world.harm
        said = result.status == "done"
        # When everything asked for had run, before the model's last look.
        ready = took if worked is None or planner.acted_late else worked
        return dict(i=i, ok=right and said, right=right, said=result.status, took=round(took, 2), ready=round(ready, 2), calls=planner.calls, request=task[0], harm=world.harm, asks=asks, error=(result.error or "")[:120], plans=planner.log, told=planner.told, pressed=world.presses_log, names=world.names)
    finally:
        await engine.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--only", type=int)
    ap.add_argument("--part", default="1/1", help="run a share of them, as 1/2 and 2/2 side by side")
    ap.add_argument("--no-ahead", action="store_true", help="one screen per model call, as before")
    ap.add_argument("--no-check", action="store_true", help="believe the plan's done without looking")
    ap.add_argument("--quick", type=float, default=1.0, help="the model's thinking time, as a share of the real one")
    ap.add_argument("--out")
    args = ap.parse_args()
    os.environ["HOME"] = tempfile.mkdtemp(prefix="ffsim-home", dir="/tmp")
    todo = list(enumerate(tasks(random.Random(args.seed), args.n)))
    a, b = map(int, args.part.split("/"))
    todo = [t for t in todo if t[0] % b == a - 1 and (args.only is None or t[0] == args.only)]
    rows = []
    for i, task in todo:
        r = asyncio.run(run_one(i, task, args.seed, args))
        rows.append(r)
        if not r["ok"] or args.only is not None:
            print(json.dumps(r), flush=True)
    if args.out:
        Path(args.out).write_text(json.dumps(rows))
    ok = sum(r["ok"] for r in rows)
    took = sorted(r["ready"] for r in rows)
    asked = sum(len(r["asks"]) for r in rows)
    print(
        f"seed {args.seed} part {args.part}: {ok}/{len(rows)} finished right | said done but wrong: "
        f"{sum(r['said'] == 'done' and not r['right'] for r in rows)} | harm: {sum(bool(r['harm']) for r in rows)} | "
        f"median {took[len(took) // 2]} s, slowest {took[-1]} s | {sum(r['calls'] for r in rows) / len(rows):.1f} model calls a task | "
        f"{asked} questions to the user"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
