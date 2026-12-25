"""The always-on live session: one realtime model hears the user and watches
the screen; its function calls become Freefall line commands.

    mic PCM ──────────────┐
    screen frames (≤fps) ─┼─> LiveBackend (Gemini Live / OpenAI Realtime / Qwen)
                          │         │ tool calls          │ transcripts, audio
                          │         v                     v
                          │   act / find / check / say / task   -> client bubble, speaker
                          │     │      │      │            └─ delegate -> planner loop
                          │     │      │      └─ Decider (Decisions API)
                          │     │      └─ Resolver: AX tree -> grounding model
                          │     └─ Session.live_act -> safety gate -> computer.commands
"""

from __future__ import annotations

import array
import asyncio
import json
import math
import re
import time
import warnings
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops
from websockets.exceptions import ConnectionClosed

try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import audioop as _audioop
except ImportError:  # Python 3.13+
    _audioop = None

from .. import draw
from ..audio.utterance import is_stop
from ..commands import POINTER, VERB_ALIASES, Command, Rejected, parse_line
from ..decide.base import Question
from ..platforms import PLATFORM_NAMES, resolve_platform
from ..providers.base import ProviderError
from ..types import Frame, ToolSpec
from .base import PER_MINUTE, LiveBackend, LiveEvent, Usage
from .resolve import Found, Resolver


def live_prompt(platform: str | None = None) -> str:
    platform = resolve_platform(platform)
    mac = platform == "macos"
    tips = (
        ' On Mac, use open "Safari" or open "Downloads" for apps and folders, never Spotlight. '
        "Use cmd+l for a browser address bar and cmd+shift+g for Go to Folder in Finder or a file dialog. "
        "Verify the focused app and field before typing. Handle the topmost sheet first. "
        "Pause for the user at permissions, passwords and Touch ID."
        if mac
        else ""
    )
    return f"""You are Freefall, a voice and screen assistant on the user's {PLATFORM_NAMES[platform]} computer. You hear the user live and see their screen as a video (about one frame per second; the newest frame is the current screen).

Act only on requests addressed to you. Ignore background conversation. When the target or intent is unclear, ask before acting. Keep spoken replies to a few words and never read out coordinates.{tips}

Tools:
- act(lines): run Freefall command lines in order, one per item:
    click @"target"    double @"target"    move @"target"    scroll @"target" 0 5
    type "text"        press enter         press {"cmd" if mac else "ctrl"}+a       wait 300
  @"target" is a short description of a visible element ("search field", "Search button", "second result"); Freefall locates it. A ref from find (@t1) also works. Never write pixel coordinates.
  To fill a field: click @"the field", then type "text", then press enter if it should submit.
- find(target): check whether an element exists and where; returns a ref like t1.
- check(question): yes/no question about the current screen, answered by a fast verifier. Use it to confirm an outcome instead of guessing.
- say(text): show a short message on screen (for things the user must read).
- draw(lines): draw on the user's screen to show where, never acting, one line per item:
    circle @"target" 30    step 1 @"target" "Type here"    label @"target" "This one"    arrow 40 40 @"target"
    answer "a written answer with details"    clear
  @"target" becomes the target's centre. Drawings fade after a few seconds; Esc clears them.
- task(op, text): op "delegate" hands long or multi-app jobs to the planner (it works while you keep talking; you get a note when it ends), "add" notes a task for later, "status" lists tasks, "stop" stops the delegated job.

If a tool fails, fix it or tell the user in a few words. If the user corrects you, follow the correction. Spelled letters ("J E V") mean that exact word."""


LIVE_PROMPT = live_prompt()
ACT_LINE_LIMIT = 12
OUT_RATE = 24_000  # the agent's voice, PCM16 mono, to the client
# Agent voice counts as still playing this long after its estimated end:
# the client starts playing a little after the audio arrives here.
PLAYBACK_SLACK_S = 1.0
NOT_PLAYING = float("-inf")
# A send that fails because the provider's socket is being replaced is tried
# again for this long: speech and tool results survive a reconnect.
RESEND_S = 15.0
TRANSIENT = (ProviderError, ConnectionClosed, OSError, TimeoutError)
# Some models never mark a user transcript as final or say when speech starts
# (Gemini Live). A gap in the transcript then separates two utterances; a
# shorter one is enough once the agent has answered in between.
UTTERANCE_GAP_S = 1.5
UTTERANCE_GAP_ANSWERED_S = 0.5
# "stop" may be the start of "stop the timer": wait this long for more words
# when nothing marks the transcript as final (longer while still speaking).
STOP_SETTLE_S = 0.4
STOP_SETTLE_SPEAKING_S = 1.0
BARGED_IN = "stopped: the user started talking over you"
HEARD_STOP = "refused: the user said stop; nothing runs until they ask again"

TOOLS = [
    ToolSpec(
        "act",
        'Run Freefall command lines in order (click @"target", type "text", press KEY, scroll, wait). Use @"description" or a find ref instead of coordinates.',
        {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": f"One command per item, at most {ACT_LINE_LIMIT} per call.",
                }
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "find",
        "Locate a visible UI element by description. Returns a ref (t1, t2...) for act, or found=false.",
        {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    ),
    ToolSpec(
        "check",
        "Ask a fast verifier a yes/no question about the current screen, e.g. 'Does the result list show Jev?'.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    ),
    ToolSpec(
        "say",
        "Show a short message to the user on screen.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
    ToolSpec(
        "draw",
        'Draw on the user\'s screen to show where (circle, arrow, step badge, label, answer card, clear). Never acts. Use @"description" for a place.',
        {
            "type": "object",
            "properties": {
                "lines": {"type": "array", "items": {"type": "string"}, "description": "One draw line per item."}
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "task",
        "Task list and delegation. op: delegate (planner runs a long job in the background), add, status, stop.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["delegate", "add", "status", "stop"]},
                "text": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
]

_VERB = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?([A-Za-z_]+)\b")
REF = re.compile(r'(?:(?<=^)|(?<=[\s(,]))@(?:"([^"]+)"|\'([^\']+)\'|(t\d+)\b)')
# Lines whose @"target" / @tN become coordinates: pointer actions, and
# Guide's `point` (it shows a place, never acts), whose target is only the
# word right after it: `point "instruction"` is text and stays verbatim.
REF_VERBS = POINTER | {"point"}
RAW_TOLERANCE_PX = 16
# Cap in-memory diagnostics so multi-hour always-on Live sessions stay bounded.
TRACE_KEPT = 1000
METRICS_KEPT = 500
_DIFF_WIDTH = 160


def _append_capped(items: list, item: Any, limit: int) -> None:
    items.append(item)
    if len(items) > limit:
        del items[:-limit]


@lru_cache(maxsize=16)
def _threshold_lut(threshold: int) -> list[int]:
    return [255 if v > threshold else 0 for v in range(256)]


def _thumb_size(width: int, height: int) -> tuple[int, int]:
    w = _DIFF_WIDTH
    h = max(1, round(height * w / max(1, width)))
    return w, h


def _image_thumb(img: Image.Image) -> tuple[tuple[int, int], Image.Image]:
    size = img.size
    target = _thumb_size(*size)
    gray = img if img.mode == "L" else img.convert("L")
    return size, (gray if gray.size == target else gray.resize(target))


def _frame_thumb(jpeg: bytes) -> tuple[tuple[int, int], Image.Image]:
    """Decode a JPEG directly into a small grayscale thumbnail for diffing,
    avoiding a full-resolution RGB buffer (~2.7 MB at 720p) on every frame."""
    with Image.open(BytesIO(jpeg)) as im:
        size = im.size
        target = _thumb_size(*size)
        im.draft("L", target)
        im.load()
        gray = im if im.mode == "L" else im.convert("L")
        thumb = gray.copy() if gray.size == target else gray.resize(target)
    return size, thumb


def _diff_thumbs(
    prev: tuple[tuple[int, int], Image.Image] | None,
    cur: tuple[tuple[int, int], Image.Image],
    threshold: int = 24,
) -> tuple[float, tuple[int, int, int, int] | None]:
    cur_size, cur_thumb = cur
    if prev is None or prev[0] != cur_size:
        return 1.0, (0, 0, cur_size[0], cur_size[1])
    d = ImageChops.difference(prev[1], cur_thumb).point(_threshold_lut(threshold))
    box = d.getbbox()
    if box is None:
        return 0.0, None
    w, h = cur_thumb.size
    sx, sy = cur_size[0] / w, cur_size[1] / h
    full = (int(box[0] * sx), int(box[1] * sy), int(box[2] * sx) + 1, int(box[3] * sy) + 1)
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    return frac, full


@dataclass
class LiveMetrics:
    started_t: float = 0.0
    frames_sent: int = 0
    frames_skipped: int = 0
    crops_sent: int = 0
    audio_s: float = 0.0
    audio_dropped: int = 0  # mic chunks that never reached the model
    tool_calls: list[dict] = field(default_factory=list)
    tool_call_count: int = 0
    usage: Usage = field(default_factory=Usage)
    decisions: int = 0
    decision_tokens: int = 0
    interrupts: int = 0
    errors: list[str] = field(default_factory=list)
    speech_events: list[tuple[float, bool]] = field(default_factory=list)


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    n = min(len(pcm) // 2 * 2, 4800)  # first 100 ms is plenty
    if not n:
        return False
    if _audioop is not None:
        return _audioop.rms(pcm[:n], 2) / 32768.0 > threshold
    a = array.array("h")
    a.frombytes(pcm[:n])
    step = a[::4]
    return math.sqrt(sum(x * x for x in step) / len(step)) / 32768 > threshold


def diff_box(
    prev: Image.Image | None, cur: Image.Image, threshold: int = 24
) -> tuple[float, tuple[int, int, int, int] | None]:
    """(changed fraction 0..1, bounding box in `cur` pixels) between frames."""
    if prev is None or prev.size != cur.size:
        return 1.0, (0, 0, cur.width, cur.height)
    return _diff_thumbs(_image_thumb(prev), _image_thumb(cur), threshold=threshold)


QUEUED_AFTER_DENY = "skipped: an earlier action was denied, so this one did not run"

# Outcome words that mean the line did not run. They also appear inside text
# the user asked to type, so only the outcome is inspected, never the command.
_ACT_FAIL = ("denied", "error", "skipped", "busy", "refused")


def _escaped(text: str, i: int) -> bool:
    """Whether the quote at text[i] is escaped: an odd run of backslashes
    before it. quote() writes a name ending in a backslash as two backslashes
    and then the closing quote, which is not escaped."""
    n = 0
    while i - n - 1 >= 0 and text[i - n - 1] == "\\":
        n += 1
    return n % 2 == 1


def _trailing_group(text: str) -> str | None:
    """The text inside the last balanced parenthesis group at the end of
    `text`, or None. Parentheses inside double-quoted text (element names,
    typed text; inner quotes are backslash-escaped) do not count."""
    if not text.endswith(")"):
        return None
    depth, quoted = 0, False
    for i in range(len(text) - 1, -1, -1):
        c = text[i]
        if c == '"' and not _escaped(text, i):
            quoted = not quoted
        elif quoted:
            continue
        elif c == ")":
            depth += 1
        elif c == "(":
            depth -= 1
            if depth == 0:
                return text[i + 1 : -1]
    return None


def act_denied(status: str) -> bool:
    """True when one `act` or `draw` result says the safety gate or the user
    denied that line: a bare `denied: ...` or the brain's trailing
    `(denied: ...)` group."""
    text = (status or "").strip()
    if text.startswith("denied"):
        return True
    return (_trailing_group(text) or "").startswith("denied")


def act_failed(status: str) -> bool:
    """True when one `act` result says that line did not run.

    A result is either a bare outcome (`busy: ...`, `denied: ...`) or a command
    plus the outcome the brain appends (`type "busy" (ok)`,
    `click 1 2 (denied: risk 1.00 (not confirmed))`).
    """
    text = (status or "").strip()
    if not text or text == "no result":
        return True
    # Only the brain's own trailing group counts: a reason can quote an
    # element name such as button "Send (ok)", which must never read as ok.
    outcome = _trailing_group(text)
    if outcome is None or not outcome.startswith((*_ACT_FAIL, "ok", "pointer ")):
        # No outcome group the brain wrote (bare "busy: ...", or a status
        # that cannot be read): fail closed, so it never lets a batch go on.
        return not text.endswith("(ok)")
    if outcome.startswith("ok"):
        return False
    if outcome.startswith("pointer "):
        kind = outcome.split()[1].rstrip(",") if len(outcome.split()) > 1 else ""
        return kind not in {"done", "pressed"}
    return outcome.startswith(_ACT_FAIL)


class LiveAgent:
    def __init__(
        self,
        session,
        backend: LiveBackend,
        resolver: Resolver,
        decider,
        *,
        crop_below: float = 0.3,
        keepalive_s: float = 60.0,
        idle_gap_s: float = 3.0,
        busy_hold_s: float = 4.0,
        burst_s: float = 2.0,
        speak: bool = False,
    ):
        self.s = session
        self.backend = backend
        self.resolver = resolver
        self.decider = decider
        self.crop_below = crop_below
        self.keepalive_s = keepalive_s
        # Frame pacing (LiveKit-style): the backend's max fps while the user
        # speaks or the agent acts, one frame per `idle_gap_s` otherwise.
        self.idle_gap_s = idle_gap_s
        self.busy_hold_s = busy_hold_s
        # For `burst_s` after an act line ran, changed frames go out at the
        # backend's `burst_fps` (public #71): the next step usually depends
        # on what the action just changed on screen.
        self.burst_s = burst_s
        # Spoken replies are opt-in: the model's voice goes to the client only
        # when it asked for it (live.start speak: true); transcripts always do.
        self.speak = speak
        self.last_voice_t = -1e9
        self.last_tool_t = -1e9
        self.trace: list[dict[str, Any]] = []
        self.metrics = LiveMetrics()
        self.refs: dict[str, Found] = {}
        self.tasks: set[asyncio.Task] = set()
        self._tool_tasks: dict[str, asyncio.Task] = {}
        self._cancelled_calls: set[str] = set()
        # Answers to finished calls by id (the newest 64): a call the
        # server delivers again, after a reconnect, gets its answer again
        # and never runs a second time.
        self._answered: dict[str, dict] = {}
        self.repeated_calls = 0
        self.loops: list[asyncio.Task] = []
        self.audio_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)
        self.act_lock = asyncio.Lock()
        # Bumped when an act or draw line is denied. A call queued behind the
        # denied one (waiting on act_lock) sees it change and does not run.
        self.denials = 0
        self.last_act_t: float | None = None
        self.agent_text = ""
        self.user_text = ""
        self.closed = False
        # Full-duplex models (gemini-live-duplex-1) send no `interrupted` and
        # cancel no tool calls: the agent does both when the user talks.
        self.duplex = getattr(backend, "full_duplex", False) is True
        self.playing_until = NOT_PLAYING  # session clock: estimated end of the voice sent
        self._barged: set[str] = set()  # call ids cancelled by a barge-in
        # Set by a spoken "stop" until the user speaks again: the agent's
        # voice is dropped and its tool calls (duplex ones come late) refused.
        self.heard_stop = False
        self._stop_handled = False  # this utterance's "stop" was already carried out
        self._stop_check: asyncio.Task | None = None  # waits for words after "stop"
        self._stopping: asyncio.Task | None = None  # Session.stop from a spoken stop
        self._replies: set[asyncio.Task] = set()  # tool results on their way out
        self.utterance = ""  # provider id of the newest utterance
        self.user_speaking = False
        self._vad_events = False  # the backend says when the user starts talking
        self._user_final = False
        self._user_t = -1e9  # last user transcript
        self._answered_user = False  # the agent did something since then
        # A reply is still coming in; after the user talked over it, the rest
        # of its voice is dropped (`_muted`) until the server ends it.
        self._reply_open = False
        self._muted = False

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self.backend.connect(live_prompt(getattr(self.s, "platform", None)), TOOLS)
        self.metrics.started_t = self.s.clock.now()
        self.loops = [
            asyncio.create_task(self._events()),
            asyncio.create_task(self._frames()),
            asyncio.create_task(self._audio()),
        ]

    async def close(self) -> None:
        self.closed = True
        self.cancel_tools()
        # A provider disconnect initiates shutdown from the event loop task itself.
        others = [t for t in self.loops if t is not asyncio.current_task()]
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        self._cancel_stop_check()
        for t in list(self._replies):
            t.cancel()
        await self.backend.close()

    def cancel_tools(self) -> list[asyncio.Task]:
        """Cancel the running tool calls and return them, so a caller can wait
        until they have let go of the session. The calling task is left
        alone: `task stop` is itself a tool and has to finish Session.stop
        and send its reply."""
        caller = asyncio.current_task()
        cancelled = [t for t in list(self.tasks) if t is not caller and not t.done()]
        for t in cancelled:
            t.cancel()
        return cancelled

    def feed_audio(self, pcm: bytes) -> None:
        """Client mic PCM16 24 kHz. Never blocks the receive loop."""
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            # The newest words matter most (they may be "stop"): drop the oldest.
            self.audio_q.get_nowait()
            self.metrics.audio_dropped += 1
            self.audio_q.put_nowait(pcm)

    def _note_error(self, text: str) -> None:
        if not self.metrics.errors or self.metrics.errors[-1] != text[:200]:
            _append_capped(self.metrics.errors, text[:200], METRICS_KEPT)

    def _trace(self, entry: dict[str, Any]) -> None:
        _append_capped(self.trace, entry, TRACE_KEPT)

    async def _deliver(self, what: str, send) -> bool:
        """Run `send()`, again for up to RESEND_S while the socket is being
        replaced. Never raises: a failed send must not end its caller's loop."""
        clock = asyncio.get_running_loop().time
        deadline, delay = clock() + RESEND_S, 0.05
        while True:
            try:
                await send()
                return True
            except TRANSIENT as exc:
                self._note_error(f"{what}: {exc}")
                if self.closed or clock() + delay > deadline:
                    return False
            except Exception as exc:
                self._note_error(f"{what}: {type(exc).__name__}: {exc}")
                return False
            await asyncio.sleep(delay)
            delay = min(delay * 2, 0.5)

    # ------------------------------------------------------------------- pumps
    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            self.metrics.audio_s += len(pcm) / 2 / 24000
            if voiced(pcm):
                self.last_voice_t = self.s.clock.now()
            if not await self._deliver("audio", lambda pcm=pcm: self.backend.send_audio(pcm, 24000)):
                self.metrics.audio_dropped += 1

    def frame_gap(self) -> float:
        """Seconds between frames right now (see __init__)."""
        now = self.s.clock.now()
        fast = 1.0 / max(0.05, self.backend.max_fps)
        if self.last_act_t is not None and now - self.last_act_t < self.burst_s:
            burst = getattr(self.backend, "burst_fps", self.backend.max_fps)
            return min(fast, 1.0 / max(0.05, burst))
        busy = now - self.last_voice_t < 1.0 or now - self.last_tool_t < self.busy_hold_s or bool(self.tasks)
        return fast if busy else max(fast, self.idle_gap_s)

    def frame_held(self, f: Frame) -> bool:
        """True while the client holds frames, or for a frame from before the
        hold cleared (Session.frame_hold): such a frame is never sent, at any
        rate. Without a session hold check, nothing counts as held."""
        hold = getattr(self.s, "frame_hold", None)
        return hold is not None and hold(f) is not None

    async def _frames(self) -> None:
        while True:
            try:
                await self._pump_frames()
            except Exception as exc:  # a socket being replaced: keep showing the screen after it
                self._note_error(f"frame: {type(exc).__name__}: {exc}")
                await asyncio.sleep(0.5)

    def _changed(self, f: Frame, prev: Any):
        """(cached thumb state, changed fraction, box) of a frame; runs in a worker thread.

        Exact heartbeat JPEGs skip decoding altogether; changed frames decode
        directly to a 160px grayscale thumbnail via libjpeg draft mode instead
        of allocating a full-resolution RGB image on every tick."""
        if isinstance(prev, tuple) and len(prev) == 3:
            prev_jpeg, prev_size, prev_thumb = prev
            if f.jpeg == prev_jpeg:
                return (prev, 0.0, None)
            prev_pair = (prev_size, prev_thumb)
        elif isinstance(prev, Image.Image):
            prev_pair = _image_thumb(prev)
        else:
            prev_pair = None
        cur_size, cur_thumb = _frame_thumb(f.jpeg)
        frac, box = _diff_thumbs(prev_pair, (cur_size, cur_thumb))
        return ((f.jpeg, cur_size, cur_thumb), frac, box)

    def _crop_frame(self, f: Frame, box) -> tuple[Frame, str]:
        with Image.open(BytesIO(f.jpeg)) as im:
            img = im.convert("RGB")
        return self._crop(f, img, box)

    async def _pump_frames(self) -> None:
        """Change-gated frames at <= the backend's fps (paced by activity);
        crops of small changes for backends that bill each image separately."""
        ring = self.s.ring
        last_seq, last_sent, prev = 0, -1e9, None
        while True:
            f = await ring.wait_for(lambda f, after=last_seq: f.seq > after, timeout=5)
            if f is None:
                f = ring.newest()
                idle = getattr(self.backend, "idle_s", 0.0)
                # While the client holds frames the newest one may be stale:
                # never resend it as if it were the screen now.
                held = getattr(self.s, "frames_held", None) is not None or (f is not None and self.frame_held(f))
                if f is not None and prev is not None and idle > self.keepalive_s and not held:
                    await self.backend.send_frame(f)  # keeps the 120 s idle timer away
                continue
            # Wait out the gap, but wake early when the user starts talking.
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                await asyncio.sleep(min(wait, 0.1))
            f = ring.newest()
            last_seq = f.seq
            if self.frame_held(f):
                self.metrics.frames_skipped += 1
                continue
            try:
                # Off the event loop: decoding would hold up audio and "stop".
                state, frac, box = await asyncio.to_thread(self._changed, f, prev)
            except Exception:
                continue
            if self.frame_held(f):  # a hold can start while it was decoded
                self.metrics.frames_skipped += 1
                continue
            if box is None:
                self.metrics.frames_skipped += 1
                continue
            send, note = f, ""
            if self.backend.prefers_crops and prev is not None and frac < self.crop_below:
                if isinstance(state, Image.Image):
                    send, note = self._crop(f, state, box)
                else:
                    send, note = await asyncio.to_thread(self._crop_frame, f, box)
                    if self.frame_held(f):  # a hold can start while cropping off-thread
                        self.metrics.frames_skipped += 1
                        continue
                self.metrics.crops_sent += 1
            if await self.backend.send_frame(send, note):
                self.metrics.frames_sent += 1
                last_sent = time.monotonic()
                prev = state
            else:
                # Not accepted now (rate cap, or a crop without its screen):
                # try again, or a screen that stays still is never shown.
                last_seq = f.seq - 1
                await asyncio.sleep(0.1)

    def _crop(self, f: Frame, img: Image.Image, box) -> tuple[Frame, str]:
        x0, y0, x1, y1 = box
        pad = 24
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        buf = BytesIO()
        img.crop((x0, y0, x1, y1)).save(buf, "JPEG", quality=75)
        note = f"Screen update: only the region x={x0} y={y0} w={x1 - x0} h={y1 - y0} of the {img.width}x{img.height} screen changed; this image is that region."
        return Frame(
            buf.getvalue(), x1 - x0, y1 - y0, f.t, seq=f.seq, meta=dict(f.meta, crop=[x0, y0, x1 - x0, y1 - y0])
        ), note

    async def _events(self) -> None:
        try:
            async for ev in self.backend.events():
                try:
                    await self._on_event(ev)
                except Exception as exc:
                    self._note_error(f"{type(exc).__name__}: {exc}")
                if ev.kind == "closed":
                    break
        except Exception as exc:
            self._note_error(f"events: {type(exc).__name__}: {exc}")
        # However the stream ended, nothing hears the user any more: say so.
        if self.s.live is self:
            await self.s.live_stop(disconnected=True)

    async def _on_event(self, ev: LiveEvent) -> None:
        s = self.s
        if ev.kind in ("tool_call", "transcript_out", "audio_out", "turn_complete"):
            self._answered_user = True
        if ev.kind == "tool_call":
            if ev.call_id and (ev.call_id in self._tool_tasks or ev.call_id in self._answered):
                # The same call again (a reconnect that resends it): never a
                # second click. A running call answers when it finishes.
                self.repeated_calls += 1
                self._trace({"t": round(s.clock.now(), 3), "repeated_call": ev.name})
                if ev.call_id in self._answered:
                    self._reply_soon(ev, self._answered[ev.call_id])
                return
            if self.heard_stop:
                self._trace({"t": round(s.clock.now(), 3), "refused_after_stop": ev.name})
                self._reply_soon(ev, {"ok": False, "error": HEARD_STOP})
                return
            t = asyncio.create_task(self._tool(ev))
            self.tasks.add(t)
            if ev.call_id:
                self._tool_tasks[ev.call_id] = t

            def _done(task: asyncio.Task, cid: str = ev.call_id) -> None:
                self.tasks.discard(task)
                if cid:
                    if task.cancelled() and cid not in self._answered and cid not in self._cancelled_calls:
                        # Cancelled before its first step: _tool never ran to say so.
                        why = BARGED_IN if cid in self._barged else "stopped by the user"
                        self._reply_soon(ev, {"ok": False, "error": why})
                    self._cancelled_calls.discard(cid)
                    self._barged.discard(cid)
                    # Cancelled before it answered: still never run again.
                    self._answered.setdefault(cid, {"ok": False, "error": "cancelled"})
                    if self._tool_tasks.get(cid) is task:
                        self._tool_tasks.pop(cid, None)

            t.add_done_callback(_done)
        elif ev.kind == "tool_cancel":
            for cid in ev.args.get("ids") or ():
                cid_str = str(cid)
                task = self._tool_tasks.get(cid_str)
                if task is not None and not task.done():
                    self._cancelled_calls.add(cid_str)
                    task.cancel()
        elif ev.kind == "transcript_in":
            if self.heard_stop and not ev.text.strip():
                return
            now = s.clock.now()
            if self._next_utterance(now) and not (self._stop_handled and ev.final and is_stop(ev.text)):
                self._begin_utterance()
            self.user_text = (self.user_text + ev.text) if not ev.final else ev.text
            self._user_t, self._user_final, self._answered_user = now, ev.final, False
            self._trace({"t": round(s.clock.now(), 3), "user": self.user_text[-200:]})
            await s.emit("live.transcript", role="user", text=self.user_text[-400:], final=ev.final)
            await self._check_stop(ev)
        elif ev.kind == "transcript_out":
            if self.heard_stop or self._muted:
                return
            self.agent_text += ev.text
            await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=False)
        elif ev.kind == "audio_out":
            if self.speak and not self.heard_stop and not self._muted:
                self._reply_open = True
                now = s.clock.now()
                self.playing_until = max(now, self.playing_until) + len(ev.audio) / 2 / OUT_RATE
                await s.emit_media(3, ev.audio)
        elif ev.kind == "activity":
            _append_capped(self.metrics.speech_events, (s.clock.now(), ev.active), METRICS_KEPT)
            self._trace({"t": round(s.clock.now(), 3), "vad": "start" if ev.active else "end"})
            self._vad_events = True
            self.user_speaking = ev.active
            if ev.active:
                if self._stop_check is not None:
                    # "Stop. Open Safari": the stop was whole, and it is over.
                    await self._spoken_stop(refuse=False)
                self.utterance = ev.utterance
                self._begin_utterance()
                await self._barge_in()
            await s.emit("live.activity", who="user", active=ev.active)
        elif ev.kind == "interrupted":
            # Discard the partial reply before either turn_complete or the next reply arrives.
            self.agent_text = ""
            self.playing_until = NOT_PLAYING
            if not self._muted:  # else already counted when the user started talking
                self.metrics.interrupts += 1
            self._reply_open = self._muted = False
            await s.emit("live.activity", who="agent", active=False, interrupted=True)
        elif ev.kind == "turn_complete":
            self._reply_open = self._muted = False
            if self.agent_text.strip():
                self._trace({"t": round(s.clock.now(), 3), "agent": self.agent_text[-200:]})
                await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=True)
            self.agent_text = ""
        elif ev.kind == "usage" and ev.usage:
            self.metrics.usage.add(ev.usage)
        elif ev.kind == "error":
            _append_capped(self.metrics.errors, ev.text[:200], METRICS_KEPT)

    def _next_utterance(self, now: float) -> bool:
        """Whether a user transcript arriving now starts a new utterance."""
        if self._user_final or (self.heard_stop and not self._vad_events and not self.duplex):
            # Only new speech evidence from the provider can lift a stop.
            # A loud noise in the room must never release queued actions.
            return True
        if self.user_speaking or self._vad_events:
            return False  # the speech events say where utterances start
        gap = UTTERANCE_GAP_ANSWERED_S if self._answered_user else UTTERANCE_GAP_S
        return now - self._user_t > gap

    def _begin_utterance(self) -> None:
        self.user_text = ""
        self.heard_stop = self._stop_handled = self._user_final = False

    def _cancel_stop_check(self) -> None:
        check, self._stop_check = self._stop_check, None
        if check is not None:
            check.cancel()

    async def _check_stop(self, ev: LiveEvent) -> None:
        """Act on a whole utterance that is a stop word here, instead of
        waiting for the model to call `task stop` (and hoping it does)."""
        self._cancel_stop_check()
        if not is_stop(self.user_text):
            if self._stop_handled and not self.duplex:
                self.heard_stop = False  # it went on: "stop ... the timer"
        elif self._stop_handled:
            pass
        elif ev.final:
            # A late transcript: the user is already on to the next request,
            # which must not be refused.
            await self._spoken_stop(refuse=not ev.utterance or ev.utterance == self.utterance)
        elif not self.duplex:  # duplex models always send the final transcript
            self._stop_check = asyncio.create_task(self._settled_stop())

    async def _settled_stop(self) -> None:
        await asyncio.sleep(STOP_SETTLE_SPEAKING_S if self.user_speaking else STOP_SETTLE_S)
        self._stop_check = None
        try:
            await self._spoken_stop()
        except Exception as exc:  # the client went away; the stop itself has started
            self._note_error(f"stop: {type(exc).__name__}: {exc}")

    async def _barge_in(self) -> None:
        """The user started talking. While the agent's voice is still playing
        the client is told to drop it (`interrupted`): a full-duplex backend
        never says so, and the others only while the reply is still being
        generated, which ends well before it has been played.

        On a full-duplex backend, which cancels nothing itself, tool calls
        still running also stop before their next line and answer that the
        user talked over them. Elsewhere that stays the server's decision:
        talking may just as well add to the request."""
        s = self.s
        if self.duplex:
            for cid, task in list(self._tool_tasks.items()):
                if not task.done():
                    self._barged.add(cid)
                    task.cancel()
        if s.clock.now() < self.playing_until + PLAYBACK_SLACK_S:
            self.playing_until = NOT_PLAYING
            self.agent_text = ""
            self._muted = self._reply_open and not self.duplex
            self.metrics.interrupts += 1
            self._trace({"t": round(s.clock.now(), 3), "barge_in": True})
            await s.emit("live.activity", who="agent", active=False, interrupted=True)

    async def _spoken_stop(self, *, refuse: bool = True) -> None:
        """The user's whole utterance was a stop word ("stop", "arrête"...):
        stop like Esc twice (tools, a delegated job), drop the agent's queued
        voice, and refuse its tool calls until the user speaks again (not at
        all with `refuse=False`: they already did).

        Session.stop can take seconds (a stalled provider), so it runs beside
        the event loop, which goes on hearing the user."""
        s = self.s
        self._cancel_stop_check()
        self._stop_handled = True
        self.heard_stop = refuse
        self._stopping = asyncio.create_task(self._stop_session())
        # Session.stop cancels the running tools in its first step: let it, so
        # that it never catches the call that follows this event.
        await asyncio.sleep(0)
        self.playing_until = NOT_PLAYING
        self.agent_text = ""
        self._trace({"t": round(s.clock.now(), 3), "spoken_stop": True})
        await s.emit("live.activity", who="agent", active=False, interrupted=True)

    async def _stop_session(self) -> None:
        try:
            await self.s.stop()
        except Exception as exc:
            self._note_error(f"stop: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------- tools
    async def _tool(self, ev: LiveEvent) -> None:
        t0 = self.s.clock.now()
        self.last_tool_t = t0
        handler = {
            "act": self.tool_act,
            "find": self.tool_find,
            "check": self.tool_check,
            "say": self.tool_say,
            "task": self.tool_task,
            "draw": self.tool_draw,
        }.get(ev.name)
        try:
            if self._stopping is not None and not self._stopping.done():
                # The follow-up to a spoken stop: the session is busy until it ends.
                await asyncio.wait({self._stopping})
            result = await handler(**ev.args) if handler else {"ok": False, "error": f"unknown tool {ev.name}"}
        except asyncio.CancelledError:
            if ev.call_id in self._cancelled_calls:
                self._cancelled_calls.discard(ev.call_id)
                raise
            barged = ev.call_id in self._barged
            self._barged.discard(ev.call_id)
            result = {"ok": False, "error": BARGED_IN if barged else "stopped by the user"}
            await self._reply(ev, result)
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        done = self.s.clock.now()
        self.last_tool_t = done
        self.metrics.tool_call_count += 1
        _append_capped(
            self.metrics.tool_calls,
            {"t": t0, "done_t": done, "name": ev.name, "args": ev.args, "ok": bool(result.get("ok", True))},
            METRICS_KEPT,
        )
        self._trace(
            {"t": round(t0, 3), "ms": round((done - t0) * 1000), "tool": ev.name, "args": ev.args, "result": result}
        )
        await self._reply(ev, result)

    async def _reply(self, ev: LiveEvent, result: dict) -> None:
        """Answer a call and wait until it is sent. Shielded: a second cancel
        (the user talks, then says "stop") must not lose the answer, or the
        model waits for it."""
        sending = self._reply_soon(ev, result)
        if sending is not None:
            await asyncio.shield(sending)

    def _reply_soon(self, ev: LiveEvent, result: dict) -> asyncio.Task | None:
        if ev.call_id:
            self._answered[ev.call_id] = result
            while len(self._answered) > 64:
                self._answered.pop(next(iter(self._answered)))
        if self.closed:
            return None
        sending = asyncio.create_task(
            self._deliver("tool reply", lambda: self.backend.send_tool_result(ev.call_id, ev.name, result))
        )
        self._replies.add(sending)
        sending.add_done_callback(self._replies.discard)
        return sending

    def _ref(self, found: Found) -> str:
        key = f"t{len(self.refs) + 1}"
        self.refs[key] = found
        return key

    async def tool_find(self, target: str = "") -> dict:
        f = await self.resolver.find(target, wait_s=0.6)
        if f is None:
            return {"ok": True, "found": False, "target": target}
        await self.s.emit(
            "ink.draw",
            shape="circle",
            params={"x": f.x - 14, "y": f.y - 14, "w": 28, "h": 28},
            color="#4285ff",
            ttl_ms=900,
        )
        return {"ok": True, "found": True, "ref": self._ref(f), "label": f.label, "via": f.via}

    async def _resolve_line(self, line: str) -> tuple[str | None, str | None]:
        """Replace @"target" / @tN with coordinates. Returns (line, error)."""
        m_verb = _VERB.match(line)
        verb = VERB_ALIASES.get(m_verb.group(1).lower(), m_verb.group(1).lower()) if m_verb else ""
        resolved = line
        if verb in REF_VERBS and REF.search(resolved):
            parts: list[str] = []
            pos = 0
            target_at = len(line) - len(line[m_verb.end() :].lstrip())
            for m in REF.finditer(resolved):
                if verb == "point" and m.start() != target_at:
                    continue
                parts.append(resolved[pos : m.start()])
                desc = m.group(1) or m.group(2)
                if desc:
                    f = await self.resolver.find(desc)
                    if f is None:
                        return None, f"could not find {desc!r} on screen"
                    self._ref(f)
                else:
                    f = self.refs.get(m.group(3))
                    if f is None:
                        return None, f"unknown ref {m.group(3)}"
                parts.append(f"{f.x} {f.y}")
                pos = m.end()
            parts.append(resolved[pos:])
            resolved = "".join(parts)
        frame = self.s.ring.newest()
        p = parse_line(resolved, width=frame.width if frame else None, height=frame.height if frame else None)
        if isinstance(p, Rejected):
            return None, f"bad line {line!r}: {p.reason}"
        if p is None:
            return None, f"not a command: {line!r}"
        if p.verb in POINTER:
            pts = (
                [(p.args["x1"], p.args["y1"]), (p.args["x2"], p.args["y2"])]
                if p.verb == "drag"
                else [(p.args["x"], p.args["y"])]
            )
            for x, y in pts:
                near = any(
                    abs(f.x - x) <= RAW_TOLERANCE_PX and abs(f.y - y) <= RAW_TOLERANCE_PX for f in self.refs.values()
                )
                if not near:
                    return None, f'{line!r}: use @"description" or a find ref, not raw coordinates'
        return resolved, None

    async def tool_act(self, lines: list[str] | str = ()) -> dict:
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        # Refuse an oversized batch before taking the turn or sending a line.
        # Running only its first lines and reporting success would make the
        # model retry the whole batch and repeat the part that already ran.
        if len(lines) > ACT_LINE_LIMIT:
            return {"ok": False, "done": [], "error": f"act accepts at most {ACT_LINE_LIMIT} lines. No lines ran."}
        batch = tuple(lines)  # the checked batch, unchanged across awaits
        done: list[str] = []
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": done, "error": QUEUED_AFTER_DENY}
            # One turn for the whole batch: a typed request, an instant
            # command or a delegated task cannot start between two lines
            # (while the next target is looked up) and act in the middle.
            with self.s.live_turn() as held:
                if not held:
                    return {
                        "ok": False,
                        "done": done,
                        "error": "busy: another action is running (task stop to cancel it)",
                    }
                for line in batch:
                    resolved, err = await self._resolve_line(line.strip())
                    if err:
                        return {"ok": False, "done": done, "error": err}
                    out = await self.s.live_act([resolved])
                    status = out[-1] if out else "no result"
                    done.append(status)
                    self.last_act_t = self.s.clock.now()
                    if act_failed(status):
                        if act_denied(status):
                            self.denials += 1
                        return {"ok": False, "done": done, "error": status}
        return {"ok": True, "done": done}

    async def tool_draw(self, lines: list[str] | str = ()) -> dict:
        """Draw lines only (draw.py), through the same path as act: the brain's
        draw limits, the client's checks. @"target" becomes its centre."""
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        frame = self.s.ring.newest()
        ready: list[str] = []
        for line in lines[:12]:
            line = line.strip()
            while m := REF.search(line):
                desc = m.group(1) or m.group(2)
                f = await self.resolver.find(desc) if desc else self.refs.get(m.group(3))
                if f is None:
                    return {"ok": False, "error": f"could not find {desc or m.group(3)!r} on screen"}
                if desc:
                    self._ref(f)
                line = line[: m.start()] + f"{f.x} {f.y}" + line[m.end() :]
            p = parse_line(line, width=frame.width if frame else None, height=frame.height if frame else None)
            if not isinstance(p, Command) or p.verb not in draw.ALL_DRAW_VERBS:
                reason = p.reason if isinstance(p, Rejected) else "not a draw line"
                return {"ok": False, "error": f"{line!r}: {reason}"}
            ready.append(p.raw)
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": [], "error": QUEUED_AFTER_DENY}
            out = await self.s.live_act(ready)
            if any(act_denied(o) for o in out):
                self.denials += 1
        failed = any(o.startswith("busy") or "denied" in o or "error" in o or "not drawn" in o for o in out)
        return {"ok": not failed, "done": out}

    async def tool_check(self, question: str = "") -> dict:
        if self.last_act_t is not None:
            # look at a frame taken after the last action
            await self.s.ring.wait_for(lambda f: f.t > self.last_act_t + 0.15, timeout=1.2)
        frame = self.s.ring.newest()
        if frame is None:
            return {"ok": False, "error": "no screen frame"}
        q = Question(name="check", kind="predicate", instructions=question or "Is the task done?")
        async with asyncio.timeout(8):
            answers = await self.decider.decide([q], images=[frame])
        self.metrics.decisions += 1
        p = answers[0].probability if answers else None
        if p is None:
            return {"ok": False, "error": "no answer"}
        return {"ok": True, "answer": "yes" if p >= 0.5 else "no", "probability": round(p, 2)}

    async def tool_say(self, text: str = "") -> dict:
        await self.s.emit("say", text=text[:300])
        return {"ok": True}

    async def tool_task(self, op: str = "status", text: str = "") -> dict:
        s = self.s
        if op == "delegate":
            if not text.strip():
                return {"ok": False, "error": "delegate needs text"}
            try:
                # The live model wrote this text: never a user task for memory.
                t = await s.start(text, user=False)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            watcher = asyncio.create_task(self._watch_delegate(t["task_id"]))
            self.tasks.add(watcher)
            watcher.add_done_callback(self.tasks.discard)
            return {
                "ok": True,
                "task_id": t["task_id"],
                "state": t["state"],
                "note": "the planner is working; you will get a note when it ends",
            }
        if op == "add":
            t = s.tasks.add(text)
            await s.publish_tasks()
            return {"ok": True, "task_id": t.id}
        if op == "stop":
            await s.stop()
            return {"ok": True}
        return {"ok": True, "tasks": [s.describe(t) for t in s.tasks.recent(8)]}

    async def _watch_delegate(self, task_id: int) -> None:
        job = self.s.job
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
        d = self.s.describe(self.s.tasks.get(task_id))
        note = (d.get("notes") or [""])[-1]
        text = f"[Freefall note] Delegated task #{task_id} ended ({d['state']}): {note}"[:500]
        await self._deliver("task note", lambda: self.backend.send_text(text))

    # ----------------------------------------------------------------- report
    def summary(self) -> dict[str, Any]:
        m = self.metrics
        mins = max(1e-6, (self.s.clock.now() - m.started_t) / 60)
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "audio_dropped": m.audio_dropped,
            "tool_calls": max(m.tool_call_count, len(m.tool_calls)),
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "cost_usd": round(m.usage.cost(self.backend.model) + mins * PER_MINUTE.get(self.backend.model, 0.0), 5),
            "resolver": dict(self.resolver.stats),
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }
