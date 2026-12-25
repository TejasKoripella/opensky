"""Pictures of every state of the Windows panel, drawn without Windows.

    python scripts/panel_shots.py OUT_DIR [--only NAME ...] [--scale 1.5] [--dark | --light] [--time]

The same Panel, painter and frames as in the real window, with a clock of its
own. Segoe UI is only on Windows: elsewhere Open Sans stands in for it, which
is about 5 % wider, so what fits here fits there.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from freefall.desk import look, paint  # noqa: E402
from freefall.desk.panel import Panel, Place  # noqa: E402


class NoWindow:
    """What glass.py is to the panel, without a window."""

    def __init__(self, scale: float, dark: bool, calm: bool = False):
        self.scale, self.dark, self.calm = scale, dark, calm
        self.box = None

    def work(self, at=None):
        return 0, 0, 2560, 1400

    def place_box(self, box, shown):
        self.box = box if shown else None

    def __getattr__(self, name):
        return lambda *a, **k: None


class Play:
    """A panel and a clock that only moves when told."""

    def __init__(self, scale: float, dark: bool, *, calm: bool = False, up: bool = True):
        self.t, self.spent = 100.0, []
        place = Place(2544, 1384 if up else 16, True, up)
        self.panel = Panel(None, lambda kind, **data: None, now=lambda: self.t, place=place)
        self.window = NoWindow(scale, dark, calm)
        self.panel.open(self.window)
        self.wait(0.3)

    def wait(self, seconds: float) -> Play:
        end = self.t + seconds
        while self.t < end - 1e-9:
            began = time.perf_counter()
            self.panel.frame()
            self.spent.append(time.perf_counter() - began)
            self.t = min(end, self.t + paint.FRAME)
        self.panel.frame()
        return self

    def tell(self, kind: str, **data) -> Play:
        self.panel.handle(kind, data)
        return self

    def ready(self) -> Play:
        return self.tell("settings", provider="chatgpt:gpt-6.1-terra", fast=False, early=True).tell("state", state="idle")

    def task(self, text: str, steps=(), took: float = 0.8) -> Play:
        """`steps`: (text, state) pairs, each `took` seconds."""
        self.tell("task", text=text).wait(0.9)
        for i, (words, state) in enumerate(steps, 1):
            self.tell("step", id=i, text=words, state="now").wait(took if state != "now" else 0.45)
            if state != "now":
                self.tell("step", id=i, text=words, state=state).wait(0.06)
        return self

    def say(self, text: str = "", seconds: float = 1.4) -> Play:
        """Someone holds the keys and talks."""
        voice = [0.1, 0.35, 0.8, 0.62, 0.9, 0.5, 0.2, 0.55, 0.95, 0.7, 0.4, 0.12, 0.3, 0.75, 0.6, 0.85, 0.45, 0.25]
        self.panel.talk(True)
        self.tell("state", state="listening")
        for i in range(int(seconds / 0.05)):
            self.tell("level", v=voice[i % len(voice)]).wait(0.05)
            if text and i == 8:
                self.tell("heard", text=text)
        return self

    def picture(self, room: int = 34) -> Image.Image:
        """The panel with its shadow on something like a desktop."""
        stage, scale = self.panel.stage, self.window.scale
        w, h = stage.size
        m = round(room * scale)
        out = desktop(w + 2 * m, h + 2 * m, self.window.dark)
        theme = look.DARK if self.window.dark else look.LIGHT
        shadow = look.Shadow(scale, round(paint.ROUND * scale), theme.shadow)
        out.paste((0, 0, 0), (m - shadow.room, m - shadow.room), shadow.at(w, h))
        cut = stage.cut()
        out.paste(cut, (m, m), cut)
        if self.window.box and self.panel.focus == "box":  # the real box has a caret
            x0, y0, x1, y1 = self.window.box
            px, py = x0 - self.panel.rect[0] + m, (y0 + y1) // 2 - self.panel.rect[1] + m
            px += round(stage.painter.type.width(self.panel.text, paint.TEXT)) if self.panel.text else 0
            half = round(9 * scale)
            ImageDraw.Draw(out).rectangle((px, py - half, px + max(0, round(scale) - 1), py + half - 1), fill=theme.ink)
        return out


def desktop(w: int, h: int, dark: bool) -> Image.Image:
    a, b = (look.rgb("#26344E"), look.rgb("#4B5D80")) if dark else (look.rgb("#B9CCE6"), look.rgb("#E3EAF4"))
    line = Image.new("RGB", (1, h))
    for y in range(h):
        line.putpixel((0, y), look.mix(a, b, y / max(1, h - 1)))
    return line.resize((w, h))


NOTE = [("Open Notepad", "done"), ("Press New tab", "done"), ("Type into Text editor", "now")]
LONG = "Open the quarterly report from Paul, copy the totals of all four regions into the new spreadsheet and mail it to accounting"
MANY = [
    ("Open Edge", "done"), ("Type into Address and search bar", "done"), ("Press Enter", "done"), ("Wait for Orders", "done"),
    ("Press Orders", "done"), ("Turn on Show closed orders", "failed"), ("Press Filter", "done"), ("Press Show closed orders of the last twelve months", "done"),
    ("Type into Customer account number or name", "now"),
]  # fmt: skip
SETUP = [
    dict(name="ChatGPT sign-in", ok=True, text="Signed in"),
    dict(name="Microphone", ok=False, text="Windows keeps it from desktop apps. Turn it on in Settings, Privacy & security, Microphone."),
    dict(name="Speech model", ok=False, text="Not on this computer yet. Run Setup.cmd again. You can type until then."),
]


def consent_points():
    from freefall.config import Config
    from freefall.desk.panel import consent_points

    return consent_points(Config(provider="chatgpt:gpt-6.1-terra", stt="parakeet:v3"))


def type_in(play: Play, text: str) -> Play:
    play.panel.take_keyboard()
    play.wait(0.4)
    play.panel.typed(text)
    return play.wait(0.3)


def click(play: Play, name: str) -> Play:
    play.panel.do(name)
    return play.wait(0.4)


def hover(play: Play, name: str) -> Play:
    play.panel.hover = name
    play.panel.changed()
    return play.wait(0.1)


def keys(play: Play, *names: str) -> Play:
    for name in names:
        play.panel.key(name)
        play.wait(0.1)
    return play


REPORT = "Copy the totals from Paul’s report into the budget"
STATES = {
    "01-starting": lambda n: n().wait(0.8),
    "02-rest": lambda n: n().ready().wait(0.5),
    "03-typing": lambda n: type_in(n().ready(), ""),
    "04-typed": lambda n: type_in(n().ready(), "Open Notepad and type hello"),
    "05-listening": lambda n: n().ready().say(),
    "06-listening-words": lambda n: n().ready().say("Copy the totals from Paul’s report into the"),
    "07-listening-long": lambda n: n().ready().say(LONG + " and tell me when it is done, then open the calendar"),
    "08-thinking": lambda n: n().ready().task(REPORT),
    "09-working": lambda n: n().ready().task("Make a note called Milk", NOTE),
    "10-working-many": lambda n: n().ready().task(LONG, MANY, 1.3),
    "11-working-typed": lambda n: type_in(n().ready().task("Make a note called Milk", NOTE), "Call it Bread instead"),
    "12-asking": lambda n: (
        n().ready().task(REPORT, [("Open Excel", "done"), ("Press Send", "now")])
        .tell("ask", text="Press Send", reason="this sends the budget to 4 people", seconds=30).wait(7.2)
    ),
    "13-checking": lambda n: n().ready().task("Make a note called Milk", [*NOTE[:2], (NOTE[2][0], "done")]).tell("state", state="checking").wait(1.1),
    "14-done": lambda n: (
        n().ready().task("Make a note called Milk", [*NOTE[:2], (NOTE[2][0], "done")])
        .tell("ended", status="done", text="", seconds=4.2).wait(1)
    ),
    "15-answer": lambda n: (
        n().ready().task("What is the total of Paul’s report?", [("Open Excel", "done")])
        .tell("ended", status="done", text="The four regions add up to 48,210 €. North is the largest with 17,900 €.", seconds=6.8).wait(1)
    ),
    "16-stopped": lambda n: (
        n().ready().task("Make a note called Milk", NOTE).tell("ended", status="stopped", text="you pressed Esc twice", seconds=3.1).wait(1)
    ),
    "17-error": lambda n: (
        n().ready().task(REPORT, [("Open Excel", "done"), ("Press Budget 2027", "failed")])
        .tell("ended", status="error", text="Freefall cannot see the screen right now (is it locked, or showing an administrator prompt?)", seconds=12.4).wait(1)
    ),
    "18-notice": lambda n: n().ready().tell("notice", text="Voice is not ready: the speech model is missing. You can type.").wait(0.5),
    "19-consent": lambda n: n().tell("consent", text="", points=consent_points()).wait(0.5),
    "20-setup": lambda n: n().ready().tell("setup", items=SETUP).wait(0.5),
    "21-setup-ready": lambda n: n().ready().tell("setup", items=SETUP).tell("setup", items=[{**i, "ok": True, "text": ""} for i in SETUP]).wait(0.5),
    "22-settings": lambda n: click(n().ready(), "settings"),
    "23-settings-google": lambda n: click(n().tell("settings", provider="antigravity:", fast=None, early=False).tell("state", state="idle"), "settings"),
    "24-keyboard": lambda n: keys(type_in(n().ready(), "Open Notepad and type hello"), "tab"),
    "25-hover-stop": lambda n: hover(n().ready().task("Make a note called Milk", NOTE), "stop"),
    "27-running-settings": lambda n: click(n().ready().task("Make a note called Milk", NOTE), "settings"),
    "28-running-talk": lambda n: n().ready().task("Make a note called Milk", NOTE).say("Call it Bread"),
    "26-calm": lambda n: n(calm=True).ready().task("Make a note called Milk", NOTE),
}  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--scale", type=float, nargs="*", default=[1.0, 1.5])
    ap.add_argument("--dark", action="store_true")
    ap.add_argument("--light", action="store_true")
    ap.add_argument("--time", action="store_true", help="how long a frame takes to draw")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    aim(args.out)
    themes = [True] * args.dark + [False] * args.light or [True, False]
    for scale in args.scale:
        for dark in themes:
            shots = []
            for name, make in STATES.items():
                if args.only and not any(only in name for only in args.only):
                    continue
                play = make(lambda **k: Play(scale, dark, **k))  # noqa: B023
                picture = play.picture()
                picture.save(args.out / f"{name}-{'dark' if dark else 'light'}-{round(scale * 100)}.png")
                shots.append(picture)
                if args.time:
                    ms = sorted(1000 * s for s in play.spent)
                    print(f"{name:22} {scale:.2f}  median {statistics.median(ms):5.2f} ms  worst {ms[-1]:5.2f} ms  of {len(ms)}")
            if not args.only:
                together(shots, round(20 * scale)).save(args.out / f"all-{'dark' if dark else 'light'}-{round(scale * 100)}.png")
    return 0


def aim(out: Path) -> None:
    """The marker, from its first moment to its last."""
    ages = [0.02, 0.08, 0.16, 0.3, 0.5, 0.62]
    strip = desktop(130 * len(ages), 130, False)
    for i, age in enumerate(ages):
        picture, x, y = paint.aim_picture(1.5, age)
        strip.paste(picture, (130 * i + 2, 2), picture)
    strip.save(out / "aim.png")


def together(shots: list[Image.Image], gap: int) -> Image.Image:
    """All of them on one sheet."""
    columns = 5
    lanes: list[list[Image.Image]] = [[] for _ in range(columns)]
    for shot in shots:
        min(lanes, key=lambda lane: sum(s.height + gap for s in lane)).append(shot)
    wide = max(s.width for s in shots)
    out = Image.new("RGB", (columns * (wide + gap) + gap, max(sum(s.height + gap for s in lane) for lane in lanes) + gap), (128, 128, 128))
    for i, lane in enumerate(lanes):
        y = gap
        for shot in lane:
            out.paste(shot, (gap + i * (wide + gap), y))
            y += shot.height + gap
    return out


if __name__ == "__main__":
    raise SystemExit(main())
