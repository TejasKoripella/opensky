"""A turn that acts and then asks the user should pause for their answer."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.loop import Brain, BrainConfig
from freefall.brain.steps import StepRun
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame


def _make_brain(script: str) -> Brain:
    clock = SessionClock()
    ring = FrameRing(size=4)
    ring.push(
        Frame(
            jpeg=b"\xff\xd8\xff\xd9",
            width=1280,
            height=800,
            t=1.0,
            seq=1,
            display=DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=1280.0, height_pt=800.0, scale=1.0),
        )
    )
    killswitch = KillSwitch()
    return Brain(
        provider=FakeProvider(script=script, chunk=64),
        decider=None,
        ring=ring,
        executor=Executor(DryRunBackend(), clock=clock, killswitch=killswitch, live=False),
        gate=SafetyGate(),
        clock=clock,
        killswitch=killswitch,
        config=BrainConfig(dry_run=True, platform="macos", replan_check=False, frames_per_turn=1),
        printer=lambda _message: None,
    )


class ActThenAskTests(unittest.TestCase):
    def test_pure_say_turn_is_asked_and_run_returns_question(self) -> None:
        brain = _make_brain('say "Who should I email?"\n')

        result = asyncio.run(brain.run("Send an email"))

        self.assertTrue(brain._asked())
        self.assertEqual(result.status, "asked")
        self.assertEqual(result.summary, "Who should I email?")

    def test_open_then_say_pauses_without_done(self) -> None:
        brain = _make_brain('open "Mail"\nsay "Who should I email?"\n')

        result = asyncio.run(brain.run("Send an email"))

        self.assertTrue(brain._asked())
        self.assertEqual(result.status, "asked")
        self.assertEqual(result.summary, "Who should I email?")

    def test_press_then_say_then_note_still_pauses(self) -> None:
        brain = _make_brain('press ctrl+n\nsay "What should the email say?"\nnote "compose window opened"\n')

        result = asyncio.run(brain.run("Draft an email"))

        self.assertTrue(brain._asked())
        self.assertEqual(result.status, "asked")
        self.assertEqual(result.summary, "What should the email say?")

    def test_progress_say_followed_by_action_does_not_ask(self) -> None:
        brain = _make_brain('say "Opening Mail"\nopen "Mail"\n')
        brain.said.append("Opening Mail")
        brain._turn_verbs = {"say", "open"}
        brain._last_turn_verb = "open"

        self.assertFalse(brain._asked())

    def test_action_say_done_finishes_as_done(self) -> None:
        brain = _make_brain('open "Mail"\nsay "Who should I email?"\ndone "Mail is ready"\n')

        result = asyncio.run(brain.run("Open Mail"))

        self.assertEqual(result.status, "done")
        self.assertNotEqual(result.status, "asked")

    def test_step_run_action_then_say_ends_as_asked(self) -> None:
        async def run_step() -> tuple[StepRun, dict]:
            brain = _make_brain("")
            brain._settle = AsyncMock(return_value=False)
            run = StepRun(brain, "Draft an email")
            result = await run.step(['open "Mail"', 'say "Who should I email?"'])
            return run, result

        run, result = asyncio.run(run_step())

        self.assertTrue(run.finished.done())
        self.assertEqual(run.finished.result().status, "asked")
        self.assertEqual(run.finished.result().summary, "Who should I email?")
        self.assertEqual(len(result["did"]), 2)
        self.assertTrue(result["asked"])

    def test_action_then_non_question_say_does_not_pause(self) -> None:
        cases = [
            ['open "Mail"', 'say "Opening Mail now"'],
            ["wait 10", 'say "Waiting for the page to load"'],
            ["inspect 0 0 100 100", 'say "Zooming in"'],
            ['type "Hello"', 'say "I have written the draft"'],
        ]
        for lines in cases:
            with self.subTest(lines=lines):
                async def run_step(lines: list[str] = lines) -> tuple[StepRun, dict]:
                    brain = _make_brain("")
                    brain._settle = AsyncMock(return_value=False)
                    run = StepRun(brain, "Draft an email")
                    result = await run.step(lines)
                    return run, result

                run, result = asyncio.run(run_step())
                self.assertFalse(run.finished.done())
                self.assertNotIn("asked", result)


if __name__ == "__main__":
    unittest.main()
