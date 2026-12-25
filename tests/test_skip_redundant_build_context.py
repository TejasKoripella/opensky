"""Tests that Brain._turn() skips redundant build_context() calls for telemetry."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import freefall.brain.loop as loop_mod
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.elements import ElementStore, ElementTable
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.telemetry import Telemetry, read_run
from freefall.types import DisplayGeometry, Frame


class _StubAppNotes:
    def __init__(self, notes: tuple[str, list[str]] | None) -> None:
        self._notes = notes

    def for_app(self, _name: str | None) -> tuple[str, list[str]] | None:
        return self._notes


def _make_brain(
    *,
    telemetry: Telemetry | None = None,
    hints: list[str] | None = None,
    private_hints: list[str] | None = None,
    app_notes: tuple[str, list[str]] | None = None,
) -> tuple[Brain, FakeProvider]:
    clock = SessionClock()
    ring = FrameRing(size=4)
    ring.push(
        Frame(
            jpeg=b"\xff\xd8\xff\xd9",
            width=1280,
            height=800,
            t=1.0,
            seq=1,
            display=DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=1440.0, height_pt=900.0, scale=2.0),
        )
    )
    store = ElementStore()
    store.put(
        ElementTable(
            table="t1",
            frame_seq=1,
            width=1280,
            height=800,
            elements={
                1: {"role": "button", "title": "Submit", "x": 100, "y": 100, "w": 80, "h": 30, "enabled": True},
            },
        )
    )
    ks = KillSwitch()
    executor = Executor(DryRunBackend(), clock=clock, killswitch=ks, live=False)
    gate = SafetyGate()
    provider = FakeProvider(script='done "ok"\n', chunk=64)
    cfg = BrainConfig(dry_run=True, platform="macos", replan_check=False, frames_per_turn=1)
    brain = Brain(
        provider=provider,
        decider=None,
        ring=ring,
        executor=executor,
        gate=gate,
        clock=clock,
        telemetry=telemetry,
        killswitch=ks,
        config=cfg,
        printer=lambda _s: None,
        elements=store,
        app_notes=_StubAppNotes(app_notes) if app_notes is not None else None,
    )
    brain.task = "Click Submit"
    brain._look_twice = False
    if hints:
        brain.hints.extend(hints)
    if private_hints:
        brain.private_hints.extend(private_hints)
    return brain, provider


class TestSkipRedundantBuildContext(unittest.TestCase):
    def test_telemetry_none_calls_build_context_once(self) -> None:
        brain, _provider = _make_brain(telemetry=None)
        with patch.object(loop_mod, "build_context", wraps=loop_mod.build_context) as spy:
            asyncio.run(brain._turn(1))
        self.assertEqual(spy.call_count, 1)

    def test_telemetry_disabled_calls_build_context_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tele = Telemetry(Path(tmp), SessionClock(), enabled=False)
            brain, _provider = _make_brain(
                telemetry=tele,
                hints=["public hint", "secret memory"],
                private_hints=["secret memory"],
                app_notes=("Safari", ["private note"]),
            )
            with patch.object(loop_mod, "build_context", wraps=loop_mod.build_context) as spy:
                asyncio.run(brain._turn(1))
            tele.close()
        self.assertEqual(spy.call_count, 1)

    def test_telemetry_enabled_without_private_data_reuses_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tele = Telemetry(Path(tmp), SessionClock(), enabled=True)
            brain, provider = _make_brain(telemetry=tele, hints=["public hint"])
            with patch.object(loop_mod, "build_context", wraps=loop_mod.build_context) as spy:
                asyncio.run(brain._turn(1))
            tele.close()

            self.assertEqual(spy.call_count, 1)
            turn_events = [e for e in read_run(tele.path) if e["type"] == "turn"]
            self.assertEqual(len(turn_events), 1)
            model_context = provider.calls[0]["messages"][1].content
            self.assertEqual(turn_events[0]["context"], model_context)
            self.assertIn("public hint", turn_events[0]["context"])

    def test_telemetry_enabled_with_private_hints_omits_them_from_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tele = Telemetry(Path(tmp), SessionClock(), enabled=True)
            brain, provider = _make_brain(
                telemetry=tele,
                hints=["public hint", "secret user memory"],
                private_hints=["secret user memory"],
            )
            with patch.object(loop_mod, "build_context", wraps=loop_mod.build_context) as spy:
                asyncio.run(brain._turn(1))
            tele.close()

            self.assertEqual(spy.call_count, 2)
            model_context = provider.calls[0]["messages"][1].content
            self.assertIn("secret user memory", model_context)
            self.assertIn("public hint", model_context)

            turn_events = [e for e in read_run(tele.path) if e["type"] == "turn"]
            self.assertEqual(len(turn_events), 1)
            self.assertNotIn("secret user memory", turn_events[0]["context"])
            self.assertIn("public hint", turn_events[0]["context"])

    def test_telemetry_enabled_with_app_notes_omits_them_from_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tele = Telemetry(Path(tmp), SessionClock(), enabled=True)
            brain, provider = _make_brain(
                telemetry=tele,
                app_notes=("Safari", ["prefer reader mode"]),
            )
            with patch.object(loop_mod, "build_context", wraps=loop_mod.build_context) as spy:
                asyncio.run(brain._turn(1))
            tele.close()

            self.assertEqual(spy.call_count, 2)
            model_context = provider.calls[0]["messages"][1].content
            self.assertIn("prefer reader mode", model_context)

            turn_events = [e for e in read_run(tele.path) if e["type"] == "turn"]
            self.assertEqual(len(turn_events), 1)
            self.assertNotIn("prefer reader mode", turn_events[0]["context"])
