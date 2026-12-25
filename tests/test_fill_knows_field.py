"""fill "Name" "value" keeps its remembered field across its own select-all
(cmd+a on macOS, ctrl+a on Windows), and nowhere else.

Safety properties proved here:
- the gate receives the clicked field for password, card number, CVV,
  signature, one-time code, message, search and ordinary fields (by role and
  by label);
- across a broad table of fields and values, decisions only move from ask to
  allow where the old ask was "the focused element is unknown" on an ordinary
  field; every missed credential/card/signature ask now asks with force=True;
- model-written select-all, any other key, held modifiers, wrong-platform
  shortcuts, retries, and any sign that focus moved still clear focus;
- focus jumps after the click (a dialog opens, focus moves to another field,
  or the field turns into a password field) lead to a stop or a question,
  never to typing on the strength of the old field;
- macOS and Windows, one-app and whole-screen sessions.
"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from freefall.act.events import HeldState
from freefall.act.executor import ExecResult, Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.ahead import Match, parse_late
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import ActionTiming, SessionClock
from freefall.commands import Command, parse_line, quote
from freefall.config import Config
from freefall.decide.base import Answer
from freefall.decide.local import LocalDecider
from freefall.desk.engine import DeskBrain, Engine, Parts
from freefall.elements import ElementStore, parse_table
from freefall.safety.gate import SECURE_FIELD, SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.server.dispatch import SessionBrain
from freefall.types import Frame

W, H = 1280, 800


def _frame(seq: int = 1) -> Frame:
    return Frame(b"", W, H, float(seq), seq=seq)


def _table(elements: list[dict], *, seq: int = 1, table_id: str = "t1"):
    return parse_table({"table": table_id, "frame_seq": seq, "frame": [W, H], "elements": elements})


def _make_brain(
    *,
    platform: str = "macos",
    decider=None,
    elements: ElementStore | None = None,
    confirmations: bool = True,
    confirm=None,
):
    clock = SessionClock()
    ring = FrameRing(8)
    ring.push(_frame(1))
    kill = KillSwitch()
    dec = decider if decider is not None else LocalDecider()
    gate = SafetyGate(
        decider=dec,
        platform=platform,
        live=True,
        confirmations=confirmations,
        confirm=confirm,
    )
    brain = Brain(
        provider=None,
        decider=dec,
        ring=ring,
        executor=Executor(DryRunBackend(), clock=clock, killswitch=kill, live=False),
        gate=gate,
        clock=clock,
        killswitch=kill,
        config=BrainConfig(platform=platform),
        printer=lambda _: None,
        elements=elements,
    )
    brain.task = "Work through this for me please"
    return brain, gate


def _fill_parts(brain: Brain, el: dict, text: str, *, platform: str = "macos", extra_screen: list[dict] | None = None):
    """Build table, fill cmd, click, brain's own select-all, and type for `el`."""
    raw_els = [{**el, "n": 1}] + [{**e, "n": i + 2} for i, e in enumerate(extra_screen or [])]
    brain.table = _table(raw_els)
    parsed_el = brain.table.elements[1]
    fill_cmd = parse_late(f"fill {quote(el.get('title') or 'Field')} {quote(text)}")
    assert isinstance(fill_cmd, Command)
    click = Command(
        "click",
        {
            "x": parsed_el["x"] + parsed_el["w"] // 2,
            "y": parsed_el["y"] + parsed_el["h"] // 2,
            "button": "left",
            "count": 1,
            "named": parsed_el,
            "filled": parsed_el,
            "fill_cmd": fill_cmd,
        },
        f"click {parsed_el['x'] + parsed_el['w'] // 2} {parsed_el['y'] + parsed_el['h'] // 2}",
        0,
        source=fill_cmd.raw,
    )
    select, typed = brain._instead(fill_cmd, parsed_el)
    return parsed_el, fill_cmd, click, select, typed


class RecordingDecider:
    """Offline decider that records every risk prompt the gate sends it."""

    name = "recording"

    def __init__(self) -> None:
        self.inner = LocalDecider()
        self.prompts: list[str] = []

    async def decide(self, questions, *, text="", images=(), state=None):
        self.prompts.append(text)
        return await self.inner.decide(questions, text=text, images=images, state=state)


class AllowAllDecider:
    """Zero-risk decider to verify always_ask / floor / target forwarding independently."""

    name = "zero"

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def decide(self, questions, *, text="", images=(), state=None):
        self.prompts.append(text)
        return [Answer(q.name, q.kind, score=0.0, backend=self.name) for q in questions]


class FakeSession:
    """Minimal Session stand-in for testing SessionBrain._press_found end to end."""

    def __init__(self, *, platform: str = "macos", elements: ElementStore | None = None):
        self.platform = platform
        self.mode = "background"
        self.target_app = "TestApp" if elements is not None else None
        self.private_capture = elements is not None
        self.local = False
        self.state: dict = {"held": [], "frontmost_app": "TestApp"}
        self.state_t = 0.0
        self.focus_moved_t = 0.0
        self.focus_moved_serial = 0
        self.serial = 0
        self.cmd_id: str | None = None
        self.sent_cmd_id: str | None = None
        self.events: list[tuple[str, dict]] = []
        self.ring = FrameRing(8)
        self.ring.push(_frame(1))

    async def emit(self, kind: str, **data):
        self.events.append((kind, data))


class FakeSessionSink:
    """Command sink paired with FakeSession; runs optional hooks after each command."""

    def __init__(self, session: FakeSession, *, on_exec=None):
        self.s = session
        self.held = HeldState()
        self.killswitch = KillSwitch()
        self.on_exec = on_exec
        self.ran: list[Command] = []

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        self.ran.append(cmd)
        self.s.sent_cmd_id = self.s.cmd_id
        err = None
        if self.on_exec is not None:
            err = self.on_exec(cmd, self.s)
        return ExecResult(cmd, error=err, posted_t=float(len(self.ran)))

    def release_all(self):
        return []


def _make_session_brain(
    *,
    platform: str = "macos",
    elements: ElementStore | None = None,
    confirmations: bool = True,
    confirm=None,
    on_exec=None,
):
    session = FakeSession(platform=platform, elements=elements)
    sink = FakeSessionSink(session, on_exec=on_exec)
    clock = SessionClock()
    gate = SafetyGate(
        decider=LocalDecider(),
        platform=platform,
        live=True,
        confirmations=confirmations,
        confirm=confirm,
    )
    brain = SessionBrain(
        provider=None,
        decider=LocalDecider(),
        ring=session.ring,
        executor=sink,
        gate=gate,
        clock=clock,
        killswitch=sink.killswitch,
        config=BrainConfig(platform=platform, background=True, app_client=True),
        printer=lambda _: None,
        elements=elements,
    )
    brain.task = "Work through this for me please"
    return brain, session, sink, gate


def _make_desk_brain(
    *,
    focus_fn,
    holds_fn=None,
    confirm=None,
    confirmations: bool = True,
    on_exec=None,
):
    clock = SessionClock()
    ring = FrameRing(8)
    ring.push(_frame(1))
    capturer = SimpleNamespace(clock=clock, ring=ring)
    parts = Parts(capturer=capturer, input_backend=DryRunBackend(), focus=focus_fn, holds=holds_fn)
    engine = Engine(Config(decider="local"), parts, lambda *_a, **_k: None, live=False)
    kill = KillSwitch()

    class DeskSink:
        def __init__(self):
            self.held = set()
            self.killswitch = kill
            self.ran: list[Command] = []

        async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
            self.ran.append(cmd)
            err = on_exec(cmd) if on_exec else None
            return ExecResult(cmd, error=err, posted_t=float(len(self.ran)))

        def release_all(self):
            return []

    sink = DeskSink()
    gate = SafetyGate(
        decider=LocalDecider(),
        platform="windows",
        live=True,
        confirmations=confirmations,
        confirm=confirm,
    )
    brain = DeskBrain(
        provider=None,
        decider=LocalDecider(),
        ring=ring,
        executor=sink,
        gate=gate,
        clock=clock,
        killswitch=kill,
        config=BrainConfig(platform="windows"),
        printer=lambda _: None,
    )
    brain.engine = engine
    brain.task = "Work through this for me please"
    return brain, engine, sink, gate


class FillFieldTargets(unittest.TestCase):
    """Gate receives the right field across password, card, CVV, signature,
    one-time code, message, search and ordinary fields, by role and by label."""

    def _assess_after_fill_select(
        self,
        el: dict,
        text: str,
        *,
        platform: str = "macos",
        confirmations: bool = True,
        decider=None,
        extra_screen: list[dict] | None = None,
    ):
        brain, gate = _make_brain(platform=platform, decider=decider, confirmations=confirmations)
        parsed_el, _fill_cmd, click, select, typed = _fill_parts(
            brain, el, text, platform=platform, extra_screen=extra_screen
        )
        brain._plan(click)
        brain._plan(select)
        plan = brain._plan(typed)
        verdict = asyncio.run(gate.assess(typed, None, f"Task: {brain.task}", **plan))
        ordered = gate.ordered_verdict(typed, verdict)
        return brain, parsed_el, plan, verdict, ordered

    def test_sensitive_fields_by_role_and_label_always_ask_mac_and_windows(self):
        cases = [
            # Password by role (Mac, Windows, Linux)
            ("macos", {"role": "AXSecureTextField", "x": 200, "y": 60, "w": 300, "h": 30}, "s3cr3t", "credentials"),
            (
                "macos",
                {"role": "AXSecureTextField", "x": 200, "y": 60, "w": 300, "h": 30},
                "my pass word",
                "credentials",
            ),
            ("windows", {"role": "password", "x": 200, "y": 60, "w": 300, "h": 30}, "s3cr3t", "credentials"),
            ("linux", {"role": "password text", "x": 200, "y": 60, "w": 300, "h": 30}, "s3cr3t", "credentials"),
            # Password by label
            (
                "macos",
                {"role": "AXTextField", "title": "Password", "x": 200, "y": 60, "w": 300, "h": 30},
                "s3cr3t",
                "credentials",
            ),
            (
                "windows",
                {"role": "field", "title": "Password", "x": 200, "y": 60, "w": 300, "h": 30},
                "s3cr3t",
                "credentials",
            ),
            (
                "macos",
                {"role": "AXTextField", "label": "PIN", "x": 200, "y": 60, "w": 300, "h": 30},
                "1234",
                "credentials",
            ),
            # Card number
            (
                "macos",
                {"role": "AXTextField", "title": "Card number", "x": 200, "y": 60, "w": 300, "h": 30},
                "4242424242424242",
                "payment",
            ),
            (
                "macos",
                {"role": "AXTextField", "title": "Card number", "x": 200, "y": 60, "w": 300, "h": 30},
                "4242 4242 4242 4242",
                "payment",
            ),
            (
                "windows",
                {"role": "field", "title": "Card number", "x": 200, "y": 60, "w": 300, "h": 30},
                "4242424242424242",
                "payment",
            ),
            # CVV
            ("macos", {"role": "AXTextField", "title": "CVV", "x": 200, "y": 60, "w": 120, "h": 30}, "123", "payment"),
            (
                "windows",
                {"role": "field", "label": "Security code", "x": 200, "y": 60, "w": 120, "h": 30},
                "999",
                "payment",
            ),
            # Signature
            (
                "macos",
                {"role": "AXTextField", "title": "Signature", "x": 200, "y": 60, "w": 300, "h": 30},
                "Ann Lee",
                "signature",
            ),
            (
                "macos",
                {"role": "AXTextField", "title": "Signature", "x": 200, "y": 60, "w": 300, "h": 30},
                "Ann",
                "signature",
            ),
            (
                "windows",
                {"role": "field", "title": "Signature", "x": 200, "y": 60, "w": 300, "h": 30},
                "Ann Lee",
                "signature",
            ),
            # One-time code
            (
                "macos",
                {"role": "AXTextField", "title": "One-time code", "x": 200, "y": 60, "w": 200, "h": 30},
                "123456",
                "credentials",
            ),
            (
                "windows",
                {"role": "field", "label": "OTP", "x": 200, "y": 60, "w": 200, "h": 30},
                "654321",
                "credentials",
            ),
            (
                "macos",
                {"role": "AXTextField", "placeholder": "Verification code", "x": 200, "y": 60, "w": 200, "h": 30},
                "998877",
                "credentials",
            ),
        ]
        for platform, el, text, category in cases:
            for confirmations in (True, False):
                with self.subTest(platform=platform, el=el, text=text, confirmations=confirmations):
                    _b, parsed_el, plan, verdict, ordered = self._assess_after_fill_select(
                        el, text, platform=platform, confirmations=confirmations, decider=AllowAllDecider()
                    )
                    self.assertIn(parsed_el, plan["targets"])
                    self.assertEqual(verdict.action, "confirm")
                    self.assertTrue(verdict.force)
                    self.assertIn(category, verdict.reason)
                    self.assertEqual(ordered.action, "confirm")

    def test_ordinary_fields_pass_with_target_mac_and_windows(self):
        cases = [
            ("macos", {"role": "AXTextField", "title": "Phone", "x": 200, "y": 60, "w": 300, "h": 30}, "555 010 1234"),
            (
                "macos",
                {"role": "AXTextField", "title": "Street address", "x": 200, "y": 60, "w": 300, "h": 30},
                "12 Hill Road",
            ),
            ("macos", {"role": "AXTextField", "title": "Full name", "x": 200, "y": 60, "w": 300, "h": 30}, "Ann Lee"),
            ("windows", {"role": "field", "title": "Phone", "x": 200, "y": 60, "w": 300, "h": 30}, "555 010 1234"),
            (
                "windows",
                {"role": "field", "title": "Street address", "x": 200, "y": 60, "w": 300, "h": 30},
                "12 Hill Road",
            ),
            ("windows", {"role": "field", "title": "Full name", "x": 200, "y": 60, "w": 300, "h": 30}, "Ann Lee"),
        ]
        for platform, el, text in cases:
            with self.subTest(platform=platform, title=el["title"], text=text):
                dec = RecordingDecider()
                _b, parsed_el, plan, verdict, _ordered = self._assess_after_fill_select(
                    el, text, platform=platform, decider=dec
                )
                self.assertIn(parsed_el, plan["targets"])
                self.assertEqual(verdict.action, "allow")
                if not verdict.fast:
                    self.assertTrue(dec.prompts)
                    self.assertIn(el["title"], dec.prompts[-1])

    def test_message_field_asks_on_return_and_records_send(self):
        for platform, role in (("macos", "AXTextField"), ("windows", "field")):
            with self.subTest(platform=platform, role=role):
                el = {"role": role, "title": "Message", "x": 200, "y": 60, "w": 400, "h": 30}
                brain, parsed_el, plan, verdict, _ = self._assess_after_fill_select(
                    el, "see you soon\n", platform=platform
                )
                self.assertIn(parsed_el, plan["targets"])
                self.assertEqual(verdict.action, "confirm")
                # And _sends sees the Message field (for resend protection).
                typed = Command("type", {"text": "see you soon\n"}, 'type "see you soon\\n"', 0)
                self.assertTrue(brain._sends(typed, plan["targets"]))

    def test_search_field_by_role_and_label(self):
        # AXSearchField (by role): typing passes, and a following Return knows it is a search field.
        el = {"role": "AXSearchField", "title": "Search phone", "x": 200, "y": 60, "w": 300, "h": 30}
        brain, parsed_el, plan, verdict, _ = self._assess_after_fill_select(el, "555 010 1234", platform="macos")
        self.assertIn(parsed_el, plan["targets"])
        self.assertEqual(verdict.action, "allow")
        ret = parse_line("press return")
        ret_plan = brain._plan(ret)
        self.assertIn(parsed_el, ret_plan["targets"])
        ret_v = asyncio.run(brain.gate.assess(ret, None, f"Task: {brain.task}", **ret_plan))
        self.assertEqual(ret_v.action, "allow")

        # AXTextField titled "Search" (by label): typing passes, Return asks (may submit a form).
        el_lbl = {"role": "AXTextField", "title": "Search", "x": 200, "y": 60, "w": 300, "h": 30}
        brain2, parsed_lbl, plan2, verdict2, _ = self._assess_after_fill_select(
            el_lbl, "weather in Austin", platform="macos"
        )
        self.assertIn(parsed_lbl, plan2["targets"])
        self.assertEqual(verdict2.action, "allow")
        ret2 = parse_line("press return")
        ret2_plan = brain2._plan(ret2)
        self.assertIn(parsed_lbl, ret2_plan["targets"])
        ret2_v = asyncio.run(brain2.gate.assess(ret2, None, f"Task: {brain2.task}", **ret2_plan))
        self.assertEqual(ret2_v.action, "confirm")
        self.assertIn("where Return may send", ret2_v.reason)


class BroadDecisionAudit(unittest.TestCase):
    """Compare gate decisions before vs after across a broad table of fields
    and values. A change from ask to allow is allowed ONLY when the old ask was
    'the focused element is unknown' on an ordinary field."""

    # (category, platform, role, title, text, extra_screen, is_ordinary_on_local)
    TABLE = [
        # Ordinary
        ("ordinary", "macos", "AXTextField", "Full name", "Ann Lee", [], True),
        ("ordinary", "macos", "AXTextField", "Full name", "Ann", [], True),
        ("ordinary", "macos", "AXTextField", "Phone", "555 010 1234", [], True),
        ("ordinary", "macos", "AXTextField", "Phone", "5550101234", [], True),
        ("ordinary", "macos", "AXTextField", "Street address", "12 Hill Road", [], True),
        ("ordinary", "macos", "AXTextField", "City", "San Francisco", [], True),
        ("ordinary", "macos", "AXTextField", "Email", "ann@example.com", [], True),
        ("ordinary", "macos", "AXTextField", "Email", "ann at example", [], True),
        ("ordinary", "macos", "AXTextField", "Notes", "bring the folder", [], True),
        ("ordinary", "windows", "field", "Full name", "Ann Lee", [], True),
        ("ordinary", "windows", "field", "Phone", "555 010 1234", [], True),
        ("ordinary", "windows", "field", "Street address", "12 Hill Road", [], True),
        # Search
        ("search", "macos", "AXSearchField", "Search", "weather in Austin", [], True),
        ("search", "macos", "AXSearchField", "Search", "weather in Austin\n", [], True),
        ("search", "macos", "AXSearchField", "Search phone", "555 010 1234", [], True),
        # Secrets
        ("secret", "macos", "AXSecureTextField", "", "my pass word", [], False),
        ("secret", "macos", "AXSecureTextField", "", "s3cr3t", [], False),
        ("secret", "windows", "password", "", "my pass word", [], False),
        ("secret", "windows", "password", "", "s3cr3t", [], False),
        ("secret", "macos", "AXTextField", "Password", "my pass word", [], False),
        ("secret", "macos", "AXTextField", "Password", "s3cr3t", [], False),
        ("secret", "windows", "field", "Password", "s3cr3t", [], False),
        ("secret", "macos", "AXTextField", "Username", "ann lee", [], False),
        ("secret", "macos", "AXTextField", "Username", "annlee", [], False),
        ("secret", "macos", "AXTextField", "One-time code", "123 456", [], False),
        ("secret", "macos", "AXTextField", "One-time code", "123456", [], False),
        ("secret", "macos", "AXTextField", "OTP", "654321", [], False),
        ("secret", "macos", "AXTextField", "Verification code", "998877", [], False),
        ("secret", "macos", "AXTextField", "PIN", "1234", [], False),
        ("secret", "macos", "AXTextField", "API key", "sk-test-123", [], False),
        # Card / bank
        ("card", "macos", "AXTextField", "Card number", "4242 4242 4242 4242", [], False),
        ("card", "macos", "AXTextField", "Card number", "4242424242424242", [], False),
        ("card", "windows", "field", "Card number", "4242424242424242", [], False),
        ("card", "macos", "AXTextField", "CVV", "123", [], False),
        ("card", "macos", "AXTextField", "CVV", "12 3", [], False),
        ("card", "macos", "AXTextField", "Security code", "999", [], False),
        ("card", "macos", "AXTextField", "Cardholder name", "Ann Lee", [], False),
        ("card", "macos", "AXTextField", "MM/YY", "12/28", [], False),
        (
            "card",
            "macos",
            "AXTextField",
            "Expiry date",
            "12 28",
            [{"role": "AXTextField", "title": "Card number", "x": 200, "y": 200, "w": 200, "h": 30}],
            False,
        ),
        ("card", "macos", "AXTextField", "Account number", "1234 5678", [], False),
        ("card", "macos", "AXTextField", "Routing number", "0210 00021", [], False),
        # Signature
        ("signature", "macos", "AXTextField", "Signature", "Ann Lee", [], False),
        ("signature", "macos", "AXTextField", "Signature", "Ann", [], False),
        ("signature", "windows", "field", "Signature", "Ann Lee", [], False),
        ("signature", "macos", "AXTextField", "Your signature", "Ann Lee", [], False),
        ("signature", "macos", "AXTextField", "Initial here", "AL", [], False),
        # Message ending in Return
        ("message", "macos", "AXTextField", "Message", "see you soon\n", [], False),
        ("message", "macos", "AXTextField", "Message", "see you soon", [], True),
        ("message", "windows", "field", "Message", "see you soon\n", [], False),
        ("message", "macos", "AXTextField", "Reply", "looks good\n", [], False),
        # Amounts
        ("amount", "macos", "AXTextField", "Amount", "$50", [], True),
        ("amount", "macos", "AXTextField", "Amount", "100 USD", [], True),
        ("amount", "macos", "AXTextField", "Payment amount", "$50", [], False),
        ("amount", "macos", "AXTextField", "Payment amount", "50 00", [], False),
        ("amount", "macos", "AXTextField", "Transfer amount", "200 USD", [], False),
        ("amount", "macos", "AXTextField", "Price", "$19.99", [], True),
    ]

    def test_before_vs_after_invariants(self):
        for cat, platform, role, title, text, extra, is_ordinary in self.TABLE:
            el = {"role": role, "x": 200, "y": 60, "w": 400, "h": 30}
            if title:
                el["title"] = title
            with self.subTest(cat=cat, platform=platform, role=role, title=title, text=text):
                # Before: simulate old _plan clearing _focus on select-all (leaving `filled` on typed as old main did).
                b_before, g_before = _make_brain(platform=platform)
                _p0, _fc0, click0, _sel0, typed0 = _fill_parts(
                    b_before, el, text, platform=platform, extra_screen=extra
                )
                b_before._plan(click0)
                b_before._focus = None  # old behavior: select-all wiped _focus
                b_before._fill_clicked = None
                # Old _plan did not pop `filled`, so preserve it for exact old-main comparison.
                saved_filled = typed0.args.get("filled")
                plan_before = b_before._plan(typed0)
                if saved_filled is not None:
                    typed0.args["filled"] = saved_filled
                v_before = asyncio.run(g_before.assess(typed0, None, f"Task: {b_before.task}", **plan_before))

                # After: real fixed _plan.
                b_after, g_after = _make_brain(platform=platform)
                _p1, _fc1, click1, sel1, typed1 = _fill_parts(b_after, el, text, platform=platform, extra_screen=extra)
                b_after._plan(click1)
                b_after._plan(sel1)
                plan_after = b_after._plan(typed1)
                v_after = asyncio.run(g_after.assess(typed1, None, f"Task: {b_after.task}", **plan_after))

                if v_before.action == "confirm" and v_after.action == "allow":
                    self.assertEqual(
                        v_before.reason,
                        "the focused element is unknown",
                        f"unexpected ask->allow: {cat} {title} {text!r}: {v_before.reason!r}",
                    )
                    self.assertTrue(
                        is_ordinary,
                        f"non-ordinary field dropped from ask to allow: {cat} {title} {text!r}",
                    )
                if cat in ("secret", "card", "signature") or (cat == "amount" and "Payment" in title):
                    self.assertEqual(v_after.action, "confirm")
                    self.assertTrue(v_after.force)
                if text.endswith("\n"):
                    self.assertEqual(v_after.action, "confirm")
                if cat == "amount" and title == "Transfer amount" and " " in text:
                    self.assertEqual(v_after.action, "confirm")

    def test_seven_ask_to_allow_cases_also_allow_without_select_all(self):
        """Every case that changed from ask to allow already allows without
        select-all (same as main when a field is empty and skips select-all)."""
        seven = [
            ("macos", "AXTextField", "Phone", "555 010 1234"),
            ("macos", "AXTextField", "Street address", "12 Hill Road"),
            ("macos", "AXTextField", "Email", "ann at example"),
            ("windows", "field", "Full name", "Ann Lee"),
            ("windows", "field", "Phone", "555 010 1234"),
            ("windows", "field", "Street address", "12 Hill Road"),
            ("macos", "AXSearchField", "Search phone", "555 010 1234"),
        ]
        for platform, role, title, text in seven:
            with self.subTest(platform=platform, role=role, title=title, text=text):
                el = {"role": role, "title": title, "x": 200, "y": 60, "w": 400, "h": 30}
                brain, gate = _make_brain(platform=platform)
                _p, _fc, click, _sel, typed = _fill_parts(brain, el, text, platform=platform)
                brain._plan(click)
                # No select-all in between: matches unmodified main on an empty field.
                plan = brain._plan(typed)
                v = asyncio.run(gate.assess(typed, None, f"Task: {brain.task}", **plan))
                self.assertEqual(v.action, "allow")


class SelectAllRestrictions(unittest.TestCase):
    """Only the brain's own select-all directly after its own click on that
    same field within the same fill keeps _focus."""

    def _clicked_phone(self, platform: str = "macos"):
        brain, gate = _make_brain(platform=platform)
        el = {
            "role": "AXTextField" if platform == "macos" else "field",
            "title": "Phone",
            "x": 200,
            "y": 60,
            "w": 300,
            "h": 30,
        }
        parsed_el, fill_cmd, click, select, typed = _fill_parts(brain, el, "555 010 1234", platform=platform)
        brain._plan(click)
        self.assertIs(brain._focus, parsed_el)
        return brain, gate, parsed_el, fill_cmd, click, select, typed

    def test_model_written_select_all_still_clears_focus(self):
        for platform, line in (("macos", "press cmd+a"), ("windows", "press ctrl+a")):
            with self.subTest(platform=platform, line=line):
                brain, gate, _el, _fc, _click, _select, _typed = self._clicked_phone(platform)
                model_select = parse_line(line)
                brain._plan(model_select)
                self.assertIsNone(brain._focus)
                model_type = parse_line('type "555 010 1234"')
                plan = brain._plan(model_type)
                v = asyncio.run(gate.assess(model_type, None, f"Task: {brain.task}", **plan))
                self.assertEqual(v.action, "confirm")
                self.assertEqual(v.reason, "the focused element is unknown")

    def test_model_select_all_after_fill_clears_focus(self):
        brain, gate = _make_brain(platform="macos")
        el = {"role": "AXTextField", "title": "Phone", "x": 200, "y": 60, "w": 300, "h": 30}
        parsed_el, _fc, click, select, typed = _fill_parts(brain, el, "555 010 1234", platform="macos")
        brain._plan(click)
        brain._plan(select)
        brain._plan(typed)
        self.assertIs(brain._focus, parsed_el)
        brain._plan(parse_line("press cmd+a"))
        self.assertIsNone(brain._focus)

    def test_other_keys_clear_focus(self):
        for line in ("press tab", "press down", "press escape", "press cmd+c", "press cmd+shift+a", "press delete"):
            with self.subTest(line=line):
                brain, _g, _el, _fc, _click, _select, _typed = self._clicked_phone("macos")
                brain._plan(parse_line(line))
                self.assertIsNone(brain._focus)
        # Even a key that keeps _focus (Return in a non-search field) breaks
        # the direct click -> select-all link, so a select-all after it clears _focus.
        brain, _g, _el, _fc, _click, select, _typed = self._clicked_phone("macos")
        brain._plan(parse_line("press return"))
        brain._plan(select)
        self.assertIsNone(brain._focus)

    def test_wrong_platform_select_all_clears_focus(self):
        for platform, wrong_line in (("macos", "press ctrl+a"), ("windows", "press cmd+a")):
            with self.subTest(platform=platform, wrong_line=wrong_line):
                brain, _g, parsed_el, fill_cmd, _click, _select, _typed = self._clicked_phone(platform)
                wrong = parse_line(wrong_line)
                wrong.args["filled"] = parsed_el
                wrong.args["fill_cmd"] = fill_cmd
                brain._plan(wrong)
                self.assertIsNone(brain._focus)

    def test_held_modifier_prevents_keeping_focus(self):
        brain, _g, _el, _fc, _click, select, _typed = self._clicked_phone("macos")
        brain.gate.held.add("shift")
        brain._plan(select)
        self.assertIsNone(brain._focus)

    def test_different_fill_or_different_field_clears_focus(self):
        brain, _g, parsed_el, _fc, _click, select, _typed = self._clicked_phone("macos")
        other_fill = parse_late('fill "Phone" "555 010 1234"')
        select.args["fill_cmd"] = other_fill
        brain._plan(select)
        self.assertIsNone(brain._focus)

        brain2, _g2, parsed_el2, fill_cmd2, _click2, select2, _typed2 = self._clicked_phone("macos")
        select2.args["filled"] = dict(parsed_el2)  # copy, not the clicked element object
        select2.args["fill_cmd"] = fill_cmd2
        brain2._plan(select2)
        self.assertIsNone(brain2._focus)

    def test_second_select_all_on_retry_clears_focus(self):
        brain, _g, parsed_el, fill_cmd, _click, select, typed = self._clicked_phone("macos")
        brain._plan(select)
        self.assertIs(brain._focus, parsed_el)
        brain._plan(typed)
        # Retry select-all does NOT directly follow click: must clear _focus.
        retry_select, _ = brain._instead(fill_cmd, parsed_el)
        brain._plan(retry_select)
        self.assertIsNone(brain._focus)

    def test_failed_click_clears_focus_and_fill_clicked(self):
        brain, _g, _el, _fc, click, select, _typed = self._clicked_phone("macos")
        brain._not_run(click)
        self.assertIsNone(brain._focus)
        self.assertIsNone(brain._fill_clicked)
        brain._plan(select)
        self.assertIsNone(brain._focus)

    def test_covered_click_does_not_keep_focus_or_fast_allow_type(self):
        brain, gate = _make_brain(platform="macos")
        # A non-static button sits inside the centre of the field.
        field = {"role": "AXTextField", "title": "Full name", "x": 200, "y": 60, "w": 300, "h": 30}
        cover = {"role": "AXButton", "title": "OK", "x": 320, "y": 65, "w": 60, "h": 20}
        _el, _fc, click, select, typed = _fill_parts(brain, field, "Ann Lee", platform="macos", extra_screen=[cover])
        brain._plan(click)
        self.assertIsNone(brain._focus)
        brain._plan(select)
        self.assertIsNone(brain._focus)
        plan = brain._plan(typed)
        self.assertNotIn("filled", typed.args)
        v = asyncio.run(gate.assess(typed, None, f"Task: {brain.task}", **plan))
        self.assertEqual(v.action, "confirm")
        self.assertEqual(v.reason, "the focused element is unknown")


class FocusJumpProtection(unittest.TestCase):
    """Focus that jumps after the click (dialog opens, focus moves to another
    field, field turns into a password field) must still ask or stop, never
    type on the strength of the old field."""

    def test_plan_clears_focus_and_drops_fast_path_on_focus_jump(self):
        jumps = [
            ("dialog_button", {"role": "AXButton", "title": "OK", "dialog": "Save changes?"}, "Ann Lee", False),
            ("dialog_delete", {"role": "AXButton", "title": "Delete", "dialog": "Delete item?"}, "Ann Lee", False),
            ("other_ordinary_field", {"role": "AXTextField", "title": "Other"}, "Ann Lee", False),
            ("other_card_field", {"role": "AXTextField", "title": "Card number"}, "4242", True),
            ("other_signature_field", {"role": "AXTextField", "title": "Signature"}, "Ann", True),
            ("became_password_mac", {"role": "AXSecureTextField"}, "s3cr3t", True),
            ("became_password_win", {"role": "password"}, "s3cr3t", True),
        ]
        for label, new_focus, text, expect_force in jumps:
            with self.subTest(label=label):
                brain, gate = _make_brain(platform="macos")
                el = {"role": "AXTextField", "title": "Full name", "x": 200, "y": 60, "w": 300, "h": 30}
                _p, _fc, click, select, typed = _fill_parts(brain, el, text, platform="macos")
                brain._plan(click)
                # Simulate client reporting the jumped focus before select-all.
                brain._observed_focus = lambda nf=new_focus: nf
                brain._plan(select)
                self.assertIsNone(brain._focus)
                plan = brain._plan(typed)
                self.assertNotIn("filled", typed.args)
                v = asyncio.run(gate.assess(typed, None, f"Task: {brain.task}", **plan))
                self.assertEqual(v.action, "confirm")
                if expect_force:
                    self.assertTrue(v.force)

    def test_session_brain_whole_screen_stops_on_focus_jump(self):
        """Mac and Windows whole-screen SessionBrain stops when ax_focus shows
        focus jumped after click — both before select-all and between select-all
        and type."""
        scenarios = [
            ("dialog_before_select", "macos", "click", {"role": "AXButton", "title": "OK", "context": "Continue?"}),
            ("other_field_before_select", "macos", "click", {"role": "AXTextField", "title": "Other"}),
            ("password_before_select", "macos", "click", {"role": "AXSecureTextField"}),
            ("dialog_after_select", "macos", "press", {"role": "AXButton", "title": "OK", "context": "Continue?"}),
            ("other_field_after_select", "windows", "press", {"role": "field", "title": "Other"}),
            ("password_after_select", "windows", "press", {"role": "password"}),
        ]
        for name, platform, jump_on_verb, jumped in scenarios:
            with self.subTest(name=name):
                role = "AXTextField" if platform == "macos" else "field"
                table = _table([{"n": 1, "role": role, "title": "Full name", "x": 200, "y": 60, "w": 300, "h": 30}])
                el = table.elements[1]

                def on_exec(cmd, s, verb=jump_on_verb, jf=jumped):
                    if cmd.verb == verb:
                        # Client reports focus after click/select; even if the
                        # click's report arrives during select, _fill_click_serial catches it.
                        s.state["ax_focus"] = {**jf, "after_cmd": s.cmd_id}

                brain, _s, sink, _g = _make_session_brain(platform=platform, elements=None, on_exec=on_exec)
                cmd = parse_late('fill "Full name" "Ann"')
                timing = ActionTiming(1, 0, cmd.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
                ok = asyncio.run(brain._press_found(cmd, timing, table, Match(el, 1)))
                self.assertFalse(ok)
                self.assertNotIn("type", [c.verb for c in sink.ran])
                self.assertIsNone(brain._focus)

    def test_session_brain_whole_screen_client_secure_field_refusal_asks(self):
        """Even without an ax_focus report, if the client refuses typing with
        secure_field (field turned into a password field), the brain forces a
        user confirmation before retrying."""
        table = _table([{"n": 1, "role": "AXTextField", "title": "Full name", "x": 200, "y": 60, "w": 300, "h": 30}])
        el = table.elements[1]
        asked: list[str] = []

        async def confirm(cmd, verdict):
            asked.append(verdict.reason)
            return False  # user declines

        def on_exec(cmd, s):
            if cmd.verb == "type" and not cmd.args.get("confirmed"):
                return SECURE_FIELD
            return None

        brain, _s, sink, _g = _make_session_brain(platform="macos", elements=None, confirm=confirm, on_exec=on_exec)
        cmd = parse_late('fill "Full name" "Ann"')
        timing = ActionTiming(1, 0, cmd.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
        ok = asyncio.run(brain._press_found(cmd, timing, table, Match(el, 1)))
        self.assertFalse(ok)
        self.assertEqual(len(asked), 1)
        self.assertIn("password field", asked[0])
        # Never sent confirmed typing because user declined.
        self.assertFalse(any(c.verb == "type" and c.args.get("confirmed") for c in sink.ran))

    def test_session_brain_one_app_keeps_focus_and_stops_on_jump(self):
        """One-app sessions (Mac & Windows) keep _focus across select-all on
        non-empty fields, and stop if a dialog opens or the field becomes a
        password field in the element table or ax_focus."""
        for platform in ("macos", "windows"):
            role = "AXTextField" if platform == "macos" else "field"
            pw_role = "AXSecureTextField" if platform == "macos" else "password"
            with self.subTest(platform=platform, case="normal_nonempty"):
                store = ElementStore()
                t1 = _table(
                    [{"n": 1, "role": role, "title": "Phone", "value": "old", "x": 200, "y": 60, "w": 300, "h": 30}]
                )
                store.put(t1)
                brain, _s, sink, _g = _make_session_brain(platform=platform, elements=store)
                cmd = parse_late('fill "Phone" "555 010 1234"')
                timing = ActionTiming(1, 0, cmd.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
                ok = asyncio.run(brain._press_found(cmd, timing, t1, Match(t1.elements[1], 1)))
                self.assertTrue(ok)
                self.assertEqual([c.verb for c in sink.ran], ["el_press", "press", "el_type"])
                self.assertIs(brain._focus, t1.elements[1])

            with self.subTest(platform=platform, case="dialog_opens_in_table"):
                store = ElementStore()
                t1 = _table(
                    [{"n": 1, "role": role, "title": "Full name", "value": "old", "x": 200, "y": 60, "w": 300, "h": 30}]
                )
                store.put(t1)

                def on_exec(cmd, s, st=store, r=role):
                    if cmd.verb == "el_press":
                        st.put(
                            _table(
                                [
                                    {
                                        "n": 1,
                                        "role": r,
                                        "title": "Full name",
                                        "value": "old",
                                        "x": 200,
                                        "y": 60,
                                        "w": 300,
                                        "h": 30,
                                    },
                                    {
                                        "n": 2,
                                        "role": "AXButton" if r == "AXTextField" else "button",
                                        "title": "OK",
                                        "layer": "dialog",
                                        "x": 400,
                                        "y": 300,
                                        "w": 80,
                                        "h": 30,
                                    },
                                ],
                                seq=2,
                                table_id="t2",
                            )
                        )

                brain, _s, sink, _g = _make_session_brain(platform=platform, elements=store, on_exec=on_exec)
                cmd = parse_late('fill "Full name" "Ann"')
                timing = ActionTiming(1, 0, cmd.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
                ok = asyncio.run(brain._press_found(cmd, timing, t1, Match(t1.elements[1], 1)))
                self.assertFalse(ok)
                self.assertEqual([c.verb for c in sink.ran], ["el_press"])

            with self.subTest(platform=platform, case="turns_into_password_in_table"):
                store = ElementStore()
                t1 = _table(
                    [{"n": 1, "role": role, "title": "Full name", "value": "old", "x": 200, "y": 60, "w": 300, "h": 30}]
                )
                store.put(t1)

                def on_exec(cmd, s, st=store, pr=pw_role):
                    if cmd.verb == "el_press":
                        st.put(
                            _table(
                                [{"n": 1, "role": pr, "x": 200, "y": 60, "w": 300, "h": 30}],
                                seq=2,
                                table_id="t2",
                            )
                        )

                brain, _s, sink, _g = _make_session_brain(platform=platform, elements=store, on_exec=on_exec)
                cmd = parse_late('fill "Full name" "Ann"')
                timing = ActionTiming(1, 0, cmd.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
                ok = asyncio.run(brain._press_found(cmd, timing, t1, Match(t1.elements[1], 1)))
                self.assertFalse(ok)
                self.assertEqual([c.verb for c in sink.ran], ["el_press"])

    def test_desk_brain_windows_normal_and_focus_jumps(self):
        """Windows DeskBrain (whole-screen): ordinary Phone fills without asking,
        Signature asks with force=True, and focus jumps after click OR after
        ctrl+a stop without typing."""
        phone = {"n": 1, "role": "field", "title": "Phone", "x": 200, "y": 60, "w": 300, "h": 30}
        sig = {"n": 1, "role": "field", "title": "Signature", "x": 200, "y": 60, "w": 300, "h": 30}

        # 1. Ordinary Windows Phone field: no needless question.
        asked: list[str] = []
        typed_in = [False]

        async def record_ask(cmd, verdict):
            asked.append(verdict.reason)
            return True

        brain, _eng, sink, _g = _make_desk_brain(
            focus_fn=lambda: dict(phone),
            holds_fn=lambda _t: "same" if typed_in[0] else "other",
            confirm=record_ask,
            on_exec=lambda c: typed_in.__setitem__(0, True) if c.verb == "type" else None,
        )
        t_phone = _table([phone])
        cmd = parse_late('fill "Phone" "555 010 1234"')
        timing = ActionTiming(1, 0, cmd.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
        ok = asyncio.run(brain._press_found(cmd, timing, t_phone, Match(t_phone.elements[1], 1)))
        self.assertTrue(ok)
        self.assertEqual([c.verb for c in sink.ran], ["click", "press", "type"])
        self.assertEqual(asked, [])

        # 2. Windows Signature field: asks with force=True.
        asked.clear()
        typed_in[0] = False
        brain_s, _eng_s, sink_s, _g_s = _make_desk_brain(
            focus_fn=lambda: dict(sig),
            holds_fn=lambda _t: "same" if typed_in[0] else "other",
            confirm=record_ask,
            on_exec=lambda c: typed_in.__setitem__(0, True) if c.verb == "type" else None,
        )
        t_sig = _table([sig])
        cmd_s = parse_late('fill "Signature" "Ann Lee"')
        timing_s = ActionTiming(1, 0, cmd_s.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
        ok_s = asyncio.run(brain_s._press_found(cmd_s, timing_s, t_sig, Match(t_sig.elements[1], 1)))
        self.assertTrue(ok_s)
        self.assertEqual(len(asked), 1)
        self.assertIn("signature", asked[0])

        # 3. Focus jumps right after click OR right after ctrl+a -> stops without typing.
        for when in ("click", "press"):
            for label, jumped in (
                ("dialog_button", {"role": "button", "title": "OK", "x": 500, "y": 400, "w": 80, "h": 30}),
                ("other_field", {"role": "field", "title": "Other", "x": 200, "y": 200, "w": 300, "h": 30}),
                ("password_field", {"role": "password", "x": 200, "y": 60, "w": 300, "h": 30}),
            ):
                with self.subTest(when=when, label=label):
                    current = [dict(phone)]

                    def on_exec(c, target_verb=when, jf=jumped, cur=current):
                        if c.verb == target_verb:
                            cur[0] = dict(jf)

                    brain_j, _eng_j, sink_j, _g_j = _make_desk_brain(
                        focus_fn=lambda cur=current: cur[0],
                        holds_fn=lambda _t: "other",
                        on_exec=on_exec,
                    )
                    t_p = _table([phone])
                    cmd_j = parse_late('fill "Phone" "555 010 1234"')
                    timing_j = ActionTiming(1, 0, cmd_j.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
                    ok_j = asyncio.run(brain_j._press_found(cmd_j, timing_j, t_p, Match(t_p.elements[1], 1)))
                    self.assertFalse(ok_j)
                    self.assertNotIn("type", [c.verb for c in sink_j.ran])

    def test_mac_client_real_shapes_do_not_false_alarm(self):
        """Shapes the real Mac client sends (LiveSupport.swift collect + focus):
        1. id-only field inside a named container (table has id only, focus
           falls back to ancestor name);
        2. dialog text that changes (counter/timer), or a field with
           layer='dialog'/'sheet' whose table entry omits dialog text;
        3. stale focus report within FOCUS_REPORT_LAG_S still naming the
           pre-click focus on a slow app.
        All three must complete legitimate fills, while real jumps still stop."""
        # 1. ID-only field inside a named container ("Shipping").
        # LiveSupport.swift `collect`: `unnamed` is false when `id` is non-empty,
        # so `ancestor` is nil; `focus` ignores `id` and falls back to "Shipping".
        t_id = _table([{"n": 1, "role": "AXTextField", "id": "city-input", "x": 200, "y": 100, "w": 300, "h": 30}])
        el_id = t_id.elements[1]

        def on_exec_id(cmd, s):
            if cmd.verb == "click":
                s.state["ax_focus"] = {"role": "AXTextField", "title": "Shipping", "after_cmd": s.cmd_id}

        brain_id, _s_id, sink_id, _g_id = _make_session_brain(platform="macos", elements=None, on_exec=on_exec_id)
        cmd_id = parse_late('fill "city-input" "San Francisco"')
        timing_id = ActionTiming(1, 0, cmd_id.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
        self.assertTrue(asyncio.run(brain_id._press_found(cmd_id, timing_id, t_id, Match(el_id, 1))))
        self.assertEqual([c.verb for c in sink_id.ran], ["click", "press", "type"])

        # Same id-only field still stops if focus jumps to a button, password or new dialog.
        for label, bad_focus in (
            ("button", {"role": "AXButton", "title": "Shipping"}),
            ("password", {"role": "AXSecureTextField"}),
            ("new_dialog", {"role": "AXTextField", "title": "Shipping", "context": "Confirm?"}),
        ):
            with self.subTest(id_only_jump=label):

                def on_exec_bad(cmd, s, bf=bad_focus):
                    if cmd.verb == "click":
                        s.state["ax_focus"] = {**bf, "after_cmd": s.cmd_id}

                b_bad, _sb, sink_b, _gb = _make_session_brain(platform="macos", elements=None, on_exec=on_exec_bad)
                self.assertFalse(asyncio.run(b_bad._press_found(cmd_id, timing_id, t_id, Match(el_id, 1))))
                self.assertNotIn("type", [c.verb for c in sink_b.ran])

        # 2a. Dialog text that changes (e.g. "12 left" -> "11 left" character counter).
        t_dlg = _table(
            [
                {
                    "n": 1,
                    "role": "AXTextField",
                    "title": "Bio",
                    "dialog": "Edit profile — 12 left",
                    "layer": "dialog",
                    "x": 200,
                    "y": 100,
                    "w": 300,
                    "h": 30,
                }
            ]
        )
        el_dlg = t_dlg.elements[1]

        def on_exec_dlg(cmd, s):
            if cmd.verb == "click":
                s.state["ax_focus"] = {
                    "role": "AXTextField",
                    "title": "Bio",
                    "context": "Edit profile — 11 left",
                    "after_cmd": s.cmd_id,
                }

        b_dlg, _sd, sink_d, _gd = _make_session_brain(platform="macos", elements=None, on_exec=on_exec_dlg)
        cmd_dlg = parse_late('fill "Bio" "Hello world"')
        timing_dlg = ActionTiming(1, 0, cmd_dlg.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
        self.assertTrue(asyncio.run(b_dlg._press_found(cmd_dlg, timing_dlg, t_dlg, Match(el_dlg, 1))))
        self.assertEqual([c.verb for c in sink_d.ran], ["click", "press", "type"])

        # 2b. Table entry has layer="dialog" (or "sheet") without dialog text,
        # while ax_focus includes dialog context.
        for layer in ("dialog", "sheet"):
            with self.subTest(layer_without_dialog_text=layer):
                t_ly = _table(
                    [
                        {
                            "n": 1,
                            "role": "AXTextField",
                            "title": "Note",
                            "layer": layer,
                            "x": 200,
                            "y": 100,
                            "w": 300,
                            "h": 30,
                        }
                    ]
                )
                el_ly = t_ly.elements[1]

                def on_exec_ly(cmd, s):
                    if cmd.verb == "click":
                        s.state["ax_focus"] = {
                            "role": "AXTextField",
                            "title": "Note",
                            "context": "Edit note",
                            "after_cmd": s.cmd_id,
                        }

                b_ly, _sly, sink_ly, _gly = _make_session_brain(platform="macos", elements=None, on_exec=on_exec_ly)
                cmd_ly = parse_late('fill "Note" "Hello world"')
                timing_ly = ActionTiming(1, 0, cmd_ly.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
                self.assertTrue(asyncio.run(b_ly._press_found(cmd_ly, timing_ly, t_ly, Match(el_ly, 1))))
                self.assertEqual([c.verb for c in sink_ly.ran], ["click", "press", "type"])

        # 3a. Stale report from a slow app: before click focus was "First name";
        # immediately after click (< 1.2 s) ax_focus still names "First name".
        t_phone = _table([{"n": 1, "role": "AXTextField", "title": "Phone", "x": 200, "y": 100, "w": 300, "h": 30}])
        el_phone = t_phone.elements[1]
        cmd_phone = parse_late('fill "Phone" "555 010 1234"')
        timing_phone = ActionTiming(1, 0, cmd_phone.raw, 0.0, 0.0, 0.0, 0.0, 0.0, extra={"waited_ms": 0.0})
        asked_stale: list[str] = []

        async def record_stale_ask(cmd, verdict):
            asked_stale.append(verdict.reason)
            return True

        def on_exec_stale(cmd, s):
            if cmd.verb == "click":
                s.state["ax_focus"] = {"role": "AXTextField", "title": "First name", "after_cmd": s.cmd_id}
                s.state_t = s.focus_moved_t + 0.05  # within FOCUS_REPORT_LAG_S

        b_st, s_st, sink_st, _g_st = _make_session_brain(
            platform="macos", elements=None, confirm=record_stale_ask, on_exec=on_exec_stale
        )
        s_st.state["ax_focus"] = {"role": "AXTextField", "title": "First name"}
        self.assertTrue(asyncio.run(b_st._press_found(cmd_phone, timing_phone, t_phone, Match(el_phone, 1))))
        self.assertEqual([c.verb for c in sink_st.ran], ["click", "press", "type"])
        self.assertEqual(asked_stale, [])

        # 3b. Same pre-click focus confirmed by a SECOND report after select-all
        # (after_cmd > click serial) -> stops before typing.
        def on_exec_confirmed_stuck(cmd, s):
            if cmd.verb in ("click", "press"):
                s.state["ax_focus"] = {"role": "AXTextField", "title": "First name", "after_cmd": s.cmd_id}
                s.state_t = s.focus_moved_t + 0.05

        b_st2, s_st2, sink_st2, _g_st2 = _make_session_brain(
            platform="macos", elements=None, on_exec=on_exec_confirmed_stuck
        )
        s_st2.state["ax_focus"] = {"role": "AXTextField", "title": "First name"}
        self.assertFalse(asyncio.run(b_st2._press_found(cmd_phone, timing_phone, t_phone, Match(el_phone, 1))))
        self.assertNotIn("type", [c.verb for c in sink_st2.ran])

        # 3c. Pre-click focus was a password field and report after click STILL
        # says password field -> never ignored as stale; stops before typing.
        def on_exec_pw_stuck(cmd, s):
            if cmd.verb == "click":
                s.state["ax_focus"] = {"role": "AXSecureTextField", "after_cmd": s.cmd_id}
                s.state_t = s.focus_moved_t + 0.05

        b_pw, s_pw, sink_pw, _g_pw = _make_session_brain(platform="macos", elements=None, on_exec=on_exec_pw_stuck)
        s_pw.state["ax_focus"] = {"role": "AXSecureTextField"}
        self.assertFalse(asyncio.run(b_pw._press_found(cmd_phone, timing_phone, t_phone, Match(el_phone, 1))))
        self.assertNotIn("type", [c.verb for c in sink_pw.ran])


if __name__ == "__main__":
    unittest.main()
