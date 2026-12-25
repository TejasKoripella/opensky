"""Instant commands: a small English grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    switch to Safari | launch Chrome | go to Downloads (Mac)
    go up one folder (Finder) | focus the address bar (Mac browser)
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    scroll down a [full] page | page down | scroll up 2 pages | half a page
                               -> scroll X Y 0 DY   (a page is 85% of the frame height)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-   (ctrl on Windows and Linux)
    find | open the find bar | go back | go forward | reload | new tab | undo
    (and Spanish: buscar en esta página, atrás, adelante, recargar, nueva pestaña, deshacer)
                               -> press cmd+f | cmd+[ | cmd+] | cmd+r | cmd+t | cmd+z
                                  (ctrl+f, alt+left, alt+right, ctrl+r, ctrl+t, ctrl+z off macOS)
                                  all but undo only in a known browser (is_browser)
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)
    another page | one more page -> the same scroll again within 15 s, else one page down

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote_plus

from .act.keys import parse_combo
from .platforms import resolve_platform
from .commands import MAX_TYPE_CHARS, quote
from .commands import MAX_OPEN_CHARS as MAX_LINK_CHARS
from .open_links import instant_link, link_error

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+)+", re.I)
# For trailing words (also app, folder and key below), match only the last
# separator and strip the rest. On a miss, \s+ retries at every space in a run.
_PLEASE_SUFFIX = re.compile(r"\splease[.!]*$", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
_ANOTHER_PAGE = re.compile(r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there|it|that))?$", re.I)
# Common app shortcuts, English and Spanish, by exact phrasing only: anything
# longer ("find Jev on this page", "go back to the inbox") goes to the model.
# Each is one key chord, so nothing is typed and no text field is involved.
_SHORTCUT_PHRASES = {
    "find": (
        r"find|find\s+(?:on|in)\s+(?:this\s+|the\s+)?page|(?:open|show)\s+(?:the\s+)?find(?:\s+bar)?"
        r"|search\s+(?:on\s+)?(?:this|the)\s+page"
        r"|abr[ea]\s+(?:la\s+)?barra\s+de\s+b[uú]squeda|buscar\s+en\s+(?:la|esta)\s+p[aá]gina"
    ),
    "back": r"(?:go\s+)?back|go\s+back\s+a\s+page|(?:ir\s+)?atr[aá]s|vuelve\s+atr[aá]s|volver(?:\s+atr[aá]s)?|regresar",
    "forward": r"go\s+forward|(?:ir\s+)?adelante|avanzar",  # a bare "forward" could mean an email
    "reload": (
        r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?"
        r"|(?:recarga|recargar|actualiza|actualizar)(?:\s+(?:la|esta)\s+p[aá]gina)?"
    ),
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab|(?:abr[ea]\s+)?(?:una\s+)?nueva\s+pesta[nñ]a",
    "undo": r"undo(?:\s+(?:that|it|this))?|deshac(?:er|e)(?:\s+eso)?",
}
_SHORTCUT = re.compile("^(?:" + "|".join(f"(?P<{name}>{rx})" for name, rx in _SHORTCUT_PHRASES.items()) + ")$", re.I)
# These keys mean something else outside a browser: cmd+r is Run in Xcode and
# Reply in Mail, cmd+[ outdents in code editors, cmd+t opens the Fonts panel
# in Mail, cmd+f finds in the source, not on a page. They run locally only
# when the app input goes to is a known browser; anywhere else (or when the
# brain does not know the app) the phrase goes to the model. Undo is global.
BROWSER_ONLY = frozenset({"find", "back", "forward", "reload", "new_tab"})
# Browser app names as the clients report them (macOS localizedName, the
# Windows and Linux target's name), lowercased, without ".exe".
_BROWSER_NAMES = frozenset(
    {
        "chrome",
        "msedge",
        "edge",
        "arc",
        "orion",
        "zen",
        "zen browser",
        "duckduckgo",
        "librewolf",
        "tor browser",
        "mullvad browser",
        "waterfox",
        "floorp",
        "vivaldi",
        "sigmaos",
        "dia",
        "comet",
        "thorium",
        "yandex",
        "whale",
        "naver whale",
        "epiphany",
        "gnome web",
        "konqueror",
    }
)
# Families with channels and editions: "Google Chrome Canary", "Firefox
# Developer Edition", "Safari Technology Preview", "Microsoft Edge Beta".
_BROWSER_FAMILY = re.compile(
    r"^(?:google\s+chrome|chromium|microsoft\s+edge|mozilla\s+firefox|firefox|safari|brave(?:\s+browser)?|opera)"
    r"(?:\s.*)?$"
)


def is_browser(app: str | None) -> bool:
    """True when `app` (a reported or target app name) is a known web browser."""
    if not isinstance(app, str):
        return False
    name = re.sub(r"\.exe$", "", app.strip().lower()).strip()
    return name in _BROWSER_NAMES or bool(_BROWSER_FAMILY.match(name))


def _shortcut_keys(name: str, platform: str | None) -> tuple[str, ...]:
    mac = resolve_platform(platform) == "macos"
    if name == "back":
        return ("cmd", "[") if mac else ("alt", "left")
    if name == "forward":
        return ("cmd", "]") if mac else ("alt", "right")
    key = {"find": "f", "reload": "r", "new_tab": "t", "undo": "z"}[name]
    return ("cmd" if mac else "control", key)


_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


# Restrict conversational verbs to known names. "Switch to the other window"
# and "go to the next meeting" need the planner. Use the Mac client's own
# open command so private capture, mode and safety checks still apply.
_MAC_APPS = {
    name.casefold(): name
    for name in (
        "Finder", "Safari", "Google Chrome", "Firefox", "System Settings", "Notes", "Mail",
        "Messages", "Calendar", "Reminders", "Preview", "TextEdit", "Calculator", "Maps",
        "Photos", "FaceTime", "Slack", "Zoom", "Visual Studio Code",
    )
}
_MAC_APPS.update({"chrome": "Google Chrome", "vs code": "Visual Studio Code"})
_MAC_FOLDERS = {"downloads", "documents", "desktop", "applications", "pictures", "movies"}


def _mac_navigation(phrase: str, app: str | None) -> Intent | None:
    if match := re.fullmatch(r"(?:switch to|launch|open up|open) (.+)", phrase):
        if name := _MAC_APPS.get(match[1].removesuffix(" app")):
            return Intent("open", text=name)
    if match := re.fullmatch(r"go to (?:(?:my|the) )?(\w+)(?: folder)?", phrase):
        if match[1] in _MAC_FOLDERS:
            return Intent("open", text=match[1].title())
    if (app or "").casefold() in {"finder", "com.apple.finder"}:
        if phrase in {"go up one folder", "go up a folder", "go to the parent folder", "go to parent folder"}:
            return Intent("press", keys=("cmd", "up"))
        if phrase == "go to folder":
            return Intent("press", keys=("cmd", "shift", "g"))
        if phrase in {"new finder window", "open a new finder window"}:
            return Intent("press", keys=("cmd", "n"))
    if is_browser(app) and re.fullmatch(r"(?:focus|select|go to) (?:the )?(?:address|url) bar", phrase):
        return Intent("press", keys=("cmd", "l"))
    return None


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat
    text: str = ""  # open: the name; type: the text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    pages: float = 0.0  # scroll: signed pages (down > 0); plan() turns it into pixels of the frame


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and s[0] == "“" and s[-1] == "”":
        return s[1:-1]
    return None


# ------------------------------------------------- the start of a longer request
# "open Notepad and type hello", "click Export, then Save": steps the user
# named in so many words start while the model still reads the request.
_SPLIT = re.compile(r"\s*(?:,\s*(?:and\s+then|then|and)?|;|\.\s+(?:then\b)?|\s(?:and\s+then|then|and)\b)\s*", re.I)
_OPEN = re.compile(r"(?:open(?:\s+up)?|launch|start(?:\s+up)?|go\s+to|switch\s+to)\s+(?P<what>.+)", re.I)
_TAP = re.compile(
    r"(?:click|press|tap|hit|choose|select)(?:\s+on)?\s+(?:the\s+)?(?:\"(?P<q>[^\"]{1,80})\"|(?P<name>.{1,60}?))"
    r"(?P<kind>\s+(?:button|link|tab|icon|option|menu(?:\s+item)?))?",
    re.I,
)
_TYPE = re.compile(r"(?:type|write|enter)\s+(?:\"(?P<q>[^\"\n]+)\")(?:\s+(?:in|into)\s+(?:the\s+)?(?P<into>.{1,60}?)(?:\s+(?:field|box))?)?", re.I)
# A thing in an app, or one only the user can point at: not a name.
_NOT_AN_APP = re.compile(
    r"\b(files?|docs?|documents?|folders?|tabs?|windows?|e?mails?|messages?|links?|pages?|photos?|pictures?|songs?|"
    r"menus?|settings?|sidebar|one|ones|saved|latest|last|first|second|next|previous|recent|yesterday|today|"
    r"i|you|we|he|she|they|from|with|about|for|to|in|on|at)\b",
    re.I,
)
_VAGUE = re.compile(
    r"\b(it|that|this|these|those|them|there|here|each|every|all|any|some|one|ones|first|second|third|last|"
    r"top|bottom|left|right|same|other|another|which|where|if|until|times)\b",
    re.I,
)


# ----------------------------------------------- an app or a site named anywhere
# "send a message in Slack", "find cats on YouTube": whatever comes next, that
# app or page is needed first.
SITES = {
    "youtube": ("https://www.youtube.com", "https://www.youtube.com/results?search_query={}"),
    "gmail": ("https://mail.google.com", ""),
    "google maps": ("https://www.google.com/maps", "https://www.google.com/maps/search/{}"),
    "google docs": ("https://docs.google.com/document", ""),
    "google sheets": ("https://docs.google.com/spreadsheets", ""),
    "google drive": ("https://drive.google.com", ""),
    "google calendar": ("https://calendar.google.com", ""),
    "google": ("https://www.google.com", "https://www.google.com/search?q={}"),
    "wikipedia": ("https://en.wikipedia.org", "https://en.wikipedia.org/w/index.php?search={}"),
    "amazon": ("https://www.amazon.com", "https://www.amazon.com/s?k={}"),
    "ebay": ("https://www.ebay.com", "https://www.ebay.com/sch/i.html?_nkw={}"),
    "reddit": ("https://www.reddit.com", "https://www.reddit.com/search/?q={}"),
    "github": ("https://github.com", "https://github.com/search?q={}"),
    "linkedin": ("https://www.linkedin.com", ""),
    "netflix": ("https://www.netflix.com", ""),
    "facebook": ("https://www.facebook.com", ""),
    "instagram": ("https://www.instagram.com", ""),
}
# App names that are everyday words too: only after "in", "on", "with"...
_EVERYDAY = frozenset(
    "word notes mail calendar photos music maps messages clock files settings paint teams edge access people weather "
    "news store tips camera phone finder preview terminal reminders contacts books podcasts home stocks project excel "
    "outlook code movies console safari shortcuts freeform numbers pages keynote discord zoom steam".split()
) - {"excel", "outlook", "discord", "zoom", "safari", "steam"}
_QUESTION = re.compile(
    r"(?:what|who|whom|whose|why|how|when|where|which|is|are|was|were|does|did|explain|tell me|compare|should)\b", re.I
)
_AGAINST = re.compile(
    r"\b(?:close|quit|exit|kill|uninstall|remove|delete|disable|stop|leave|hide|minimi[sz]e|without|instead of|not|"
    r"don't|do not|never|except|install|download|update|between|versus|vs(?!\s*code))\b",
    re.I,
)
_SEARCH = re.compile(
    r"(?:(?:search|look)(?:\s+(?:up|on|in))?\s+(?P<site1>{s})\s+for\s+(?P<q1>.+)"
    r"|(?:search\s+for|search|look\s+up|look\s+for|find)\s+(?P<q2>.+?)\s+(?:on|in|using|with)\s+(?P<site2>{s})"
    r"|(?:google|search\s+(?:the\s+)?(?:web|internet)\s+for)\s+(?P<q3>.+))".replace(
        "{s}", "|".join(sorted(map(re.escape, SITES), key=len, reverse=True))
    ),
    re.I,
)


def search_link(text: str) -> tuple[str, str] | None:
    """(the page of results, what is left to do) for a request that begins
    with a search on a site Freefall knows the address of."""
    ends = [(m.start(), m.end()) for m in _SPLIT.finditer(text)] + [(len(text), len(text))]
    for start, end in ends:
        if (m := _SEARCH.fullmatch(text[:start].strip())) is None:
            continue
        site = (m["site1"] or m["site2"] or "google").casefold()
        what = (m["q1"] or m["q2"] or m["q3"]).strip().strip('"')
        url = SITES[site][1]
        if not url or not what or len(what) > 120 or _VAGUE.search(what.split()[0]):
            return None
        return url.format(quote_plus(what)), text[end:].strip()
    return None


def _names_of(app: str) -> set[str]:
    """What people call an installed app: its name, without the maker's."""
    full = " ".join(re.sub(r"\s*\([^)]*\)|\b\d{4}\b|[®™]", "", app).split()).casefold()
    out = {full}
    words = full.split()
    if len(words) > 1 and words[0] in {"microsoft", "google", "adobe", "libreoffice", "mozilla", "apple", "vlc", "gnu"}:
        out.add(" ".join(words[1:]) if words[0] != "vlc" else "vlc")
        if words[0] == "libreoffice":
            out.add(full)
    if full.startswith("visual studio code"):
        out |= {"vs code", "vscode"}
    return {n for n in out if len(n) >= 3}


def named_in(text: str, apps: list[str], front: str | None = None) -> str | None:
    """The one app or site a request names, as `open` takes it, when using it
    is what the request is about; else None."""
    if _QUESTION.match(text) or _AGAINST.search(text):
        return None
    low = f" {text.casefold()} "
    found: dict[str, str] = {}
    for app in apps:
        for name in _names_of(app):
            near = r"\b(?:in|on|using|with|via|through|into|to|from)\s+(?:the\s+|my\s+)?" if name in _EVERYDAY else r"(?<![\w.@/-])"
            after = r"(?:\s+(?:app|application))?(?=\s*(?:$|[,.;:!?]|\s(?:and|then|to|for|with|that|saying|called|please)\b))" if name in _EVERYDAY else r"(?![\w@-]|\.\w)"
            if re.search(near + re.escape(name) + after, low):
                found[name] = app
    for site, (home, _) in SITES.items():
        if re.search(rf"(?<![\w.@/-]){re.escape(site)}(?![\w@-]|\.\w)", low):
            found.setdefault(site, home)
    # "Google Maps" also holds "Google": the longest names win.
    kept = [n for n in found if not any(n != o and re.search(rf"\b{re.escape(n)}\b", o) for o in found)]
    targets = {found[n] for n in kept}
    if len(targets) != 1:
        return None
    target = targets.pop()
    here = (front or "").casefold()
    if here and any(here in n or n in here for n in _names_of(target)) and "://" not in target:
        return None  # it is in front already
    return target


# ------------------------------------------------ while it is still being said
NAME_WORDS = 5
_GOES_ON = frozenset({"and", "then", "to", "for"})  # after a name: what to do there
# These ask whether to start in safe mode when Ctrl is down while they start.
_MINDS_CTRL = re.compile(r"\b(?:word|excel|powerpoint|outlook|access|visio|project|onenote|office)\b", re.I)


def opening(said: str, apps: list[str]) -> str | None:
    """The `open` line a request that is still being said clearly begins with:
    an installed app by its whole name, or a site. None while the name may go
    on ("Visual Studio" ... "Code") or be the start of something else ("Word"
    ... "document about cats")."""
    m = _OPEN.fullmatch(_POLITE.sub("", " ".join(said.split())))
    if m is None:
        return None
    spoken = m["what"].split()
    if spoken[0].casefold() in ("the", "my"):
        spoken = spoken[1:]
    plain = [w.strip(",;:!?.\"'“”").casefold() for w in spoken]
    whole = " ".join(plain)
    known: dict[str, set[str]] = {}
    for app in apps:
        for name in _names_of(app):
            known.setdefault(name, set()).add(app)
    for site, (home, _) in SITES.items():
        known.setdefault(site, {home})
    if any(name.startswith(whole) and name != whole for name in known):
        return None
    count = next((n for n in range(min(len(plain), NAME_WORDS), 0, -1) if " ".join(plain[:n]) in known), 0)
    if count:
        name = " ".join(plain[:count])
        found = known[name]
        target = next((a for a in found if a.casefold() == name), next(iter(found)) if len(found) == 1 else None)
    else:
        name, count = "", 1
        target = instant_link(spoken[0].strip(",;:!?.\"“”")) if spoken else None
    if target is None:
        return None
    plain_name = "://" not in target and name not in _EVERYDAY
    if len(plain) == count:
        return f"open {quote(target)}" if plain_name else None
    after = plain[count]
    if after in _GOES_ON or spoken[count - 1].endswith((",", ";")) or plain_name and not _NOT_AN_APP.fullmatch(after):
        return f"open {quote(target)}"
    return None


def ways_to_open(target: str) -> set[str]:
    """How a model may write the line that opens this app or page."""
    return {f"open {quote(n)}".casefold() for n in {target, *_names_of(target)}}


def minds_ctrl(line: str) -> bool:
    return line.startswith("open ") and "://" not in line and bool(_MINDS_CTRL.search(line))


class Once(set):
    """Lines that are on their way already. The model may write each of them
    again at the start of its reply; after something else, the same words are
    a new step ("Next" on the second page)."""

    def __contains__(self, line: object) -> bool:
        if super().__contains__(line):
            self.discard(line)
            return True
        self -= {x for x in self if not x.startswith("open ")}
        return False


@dataclass(frozen=True)
class Lead:
    lines: list[str]
    rest: str  # what is left for the model; "" when the lines are all of it
    said: set[str]  # ways the model may write the same lines again


def _clause(text: str, on_screen, can_open, platform, app) -> tuple[str, bool] | None:
    """(line, sure) for one step in so many words. `sure`: what it names is
    there now; else it may be a control of a later screen."""
    if m := _TYPE.fullmatch(text):
        into = (m["into"] or "").strip().strip('"')
        if into and _VAGUE.search(into):
            return None
        return (f"fill {quote(into)} {quote(m['q'])}" if into else f"type {quote(m['q'])}"), False
    if (m := _OPEN.fullmatch(text)) and (site := SITES.get(m["what"].casefold())) and not can_open(m["what"]):
        return f"open {quote(site[0])}", True
    if (m := _OPEN.fullmatch(text)) and (instant_link(m["what"]) or not _NOT_AN_APP.search(m["what"])):
        intent = match(f"open {m['what']}", platform=platform, app=app)
        if intent is not None and intent.kind == "open" and intent.text and can_open(intent.text):
            return f"open {quote(intent.text)}", True
    if (keys := match(text, platform=platform, app=app)) is not None and keys.kind == "press" and keys.keys:
        return "press " + "+".join(keys.keys), True
    if m := _TAP.fullmatch(text):
        name = (m["q"] or m["name"]).strip()
        whole = name + (m["kind"] or "")
        for n in (whole, name):
            if on_screen(n):
                return f"tap {quote(n)}", True
        plain_name = m["q"] or (len(name.split()) <= 3 and not _VAGUE.search(name) and not _NOT_AN_APP.search(name))
        return (f"tap {quote(name)}", False) if plain_name else None
    return None


def _by_name(request: str, can_open, apps: list[str] | None, front: str | None) -> Lead | None:
    """The app or page a request needs, though it does not say "open"."""
    if (found := search_link(request)) is not None and can_open(found[0]):
        line = f"open {quote(found[0])}"
        return Lead([line], found[1], Once({line.casefold()}))
    target = named_in(request, apps or [], front)
    if target is None or not can_open(target):
        return None
    line = f"open {quote(target)}"
    return Lead([line], request, Once({line.casefold()}))


def lead_in(
    text: str,
    *,
    platform: str | None = None,
    app: str | None = None,
    on_screen=lambda name: False,
    can_open=lambda name: True,
    apps: list[str] | None = None,
) -> Lead | None:
    """The steps a request names in so many words, from its start: all of
    them, or the ones that are sure to be possible now. None when the first
    one already needs thinking."""
    if not isinstance(text, str) or len(text) > 600 or "\n" in text.strip():
        return None
    request = _POLITE.sub("", " ".join(text.split()))
    if please := _PLEASE_SUFFIX.search(request):
        request = request[: please.start()].rstrip(" ,")
    lines, sure = [], []
    rest = request.rstrip(".!")
    after_first = rest
    while rest:
        # The shortest piece that reads as a step; "and" may be part of a name.
        ends = [(m.start(), m.end()) for m in _SPLIT.finditer(rest)] + [(len(rest), len(rest))]
        found = None
        for start, end in ends:
            if rest[:start].count('"') % 2:
                continue  # inside a quoted text
            piece = rest[:start].strip()
            if lines and lines[-1].startswith("tap") and on_screen(piece):
                piece = f"click {piece}"  # "click Export, then Save"
            if (step := _clause(piece, on_screen, can_open, platform, app)) is not None:
                found = (step, rest[end:].strip())
                break
        if found is None:
            break
        line, certain = found[0]
        if lines and not line.startswith(("tap", "fill")):
            break  # keys go to whatever has the keyboard: only a named control waits for the new screen
        rest = found[1]
        lines.append(line)
        sure.append(certain)
        if len(lines) == 1:
            after_first = rest
    if not lines or not sure[0]:
        return _by_name(request, can_open, apps, app)
    if rest:
        # Something needs the model: only what can be done now.
        lines, rest = lines[:1], after_first
        if lines[0].startswith("open") and len(rest.split()) < 2:
            return None  # "open Chrome and Slack": two apps, not an app and a task
    said = set(lines) | {line.replace('open "', 'open "', 1) for line in lines}
    return Lead(lines, rest, Once(s.casefold() for s in said))


def match(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    app: str | None = None,
) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    `platform` (session.create; None: the brain's own OS): zoom uses ctrl off macOS.
    `app` is the app input goes to (the target app, else the frontmost app
    the client reports; None: unknown). Find, back, forward, reload and new
    tab match only when it is a known browser (BROWSER_ONLY).
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    # Do this before stripping sentence punctuation: a final dot or ! may
    # belong to the address. Keep multi-part requests on the planner path.
    request = _POLITE.sub("", text.strip())
    if please := _PLEASE_SUFFIX.search(request):
        request = request[: please.start()].rstrip().removesuffix(",")
    if match_open := re.fullmatch(r"open\s+(.+)", request, re.I):
        rest = match_open[1]
        quoted = _quoted(rest)
        if quoted is not None or not any(c.isspace() for c in rest):
            link = instant_link(quoted or rest)
            # A dictated sentence ends in a full stop: "Open Amazon.com."
            # Retry an unquoted bare name without one trailing period, and
            # keep the result only when it is an https link to a host with a
            # real TLD. Quoted addresses and anything with a path, query or
            # fragment keep the period, which may belong to the address.
            # App names win: "Notes." and "Safari.app." are no host, so they
            # stay app names below. The retry runs before accepting a
            # scheme-like reading ("example.org:8443." reads as a scheme).
            if (
                quoted is None
                and rest.endswith(".")
                and not any(c in rest for c in "/#?")
                and (link is None or not link.startswith("https://"))
            ):
                retry = instant_link(rest[:-1])
                if retry is not None and retry.startswith("https://"):
                    link = retry
            if link:
                return Intent("open", text=link)
    s = request.replace("’", "'").rstrip(" .!").strip()
    if not s:
        return None
    low = s.lower()
    # Split the verb on any whitespace run, not just a literal space: pasted
    # or dictated text may carry a tab or nonbreaking space after the verb
    # ("press\tcmd+t"), which must not send the command to the model (#422).
    verb_match = re.match(r"^(\S+)(?:\s+(.*))?$", s, re.S)
    if verb_match is None:
        return None
    verb = verb_match.group(1).lower()
    rest = (verb_match.group(2) or "").strip()

    # Quoted words are text to act on, never a shortcut ("search 'undo'").
    if not any(q in s for q in "\"'“”‘«»"):
        if resolve_platform(platform) == "macos" and (nav := _mac_navigation(" ".join(low.split()), app)):
            return nav
        # Dictation and some keyboards send decomposed accents ("atra" plus a
        # combining acute), which the phrases below never match. Normalise
        # only this copy: the text that gets typed must stay as it was sent.
        m = _SHORTCUT.match(unicodedata.normalize("NFC", low).lstrip("¡¿").strip())
        if m and m.lastgroup:
            if m.lastgroup in BROWSER_ONLY and not is_browser(app):
                # Not here, and not as anything else either: "open the find
                # bar" must not become `open "find bar"`.
                return None
            return Intent("press", keys=_shortcut_keys(m.lastgroup, platform))

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s(app|application)$", "", name, flags=re.I).strip()
        name = re.sub(r"\sfolder$", "", name, flags=re.I).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _PAGE_SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2):
            return Intent("scroll", pages=sign * 0.5)
        n = _NUM.get(m.group(3)) or int(m.group(3))
        if not 1 <= n <= MAX_PAGES:
            return None
        return Intent("scroll", pages=float(sign * n))

    m = _PAGE_KEY.match(low)
    if m:
        return Intent("scroll", pages=1.0 if m.group(1) == "down" else -1.0)

    if _ANOTHER_PAGE.match(low):
        if last_scroll is not None and now is not None:
            t, dx, dy = last_scroll
            if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
                return Intent("repeat", dx=dx, dy=dy)
        if low.startswith("another") and "page" not in low and "screen" not in low:
            return None  # a bare "another" means nothing without a scroll just before
        return Intent("scroll", pages=1.0)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        shortcut = "cmd" if resolve_platform(platform) == "macos" else "control"  # ctrl on Windows and Linux
        return Intent("press", keys=(shortcut, "=") if m.group(1) == "in" else (shortcut, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        modifier = m.group(1)
        if modifier == "double":
            return Intent("click", count=2)
        if modifier == "right":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        dy = intent.dy
        if intent.pages:
            dy = int(math.copysign(max(NOTCH_PX, round(abs(intent.pages) * height * PAGE_FRACTION)), intent.pages))
        return [f"scroll {x} {y} {intent.dx} {dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        if error := link_error(intent.text):
            raise InstantError(error)
        if len(intent.text) > MAX_LINK_CHARS:
            raise InstantError(f"open address exceeds {MAX_LINK_CHARS} characters")
        return ["open " + quote(intent.text)]
    if k == "click":
        if pointer is None:
            raise InstantError(
                "Point at what to click, then hold the talk keys and say “click”: "
                "the pointer is not over the screen Freefall sees."
            )
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)
