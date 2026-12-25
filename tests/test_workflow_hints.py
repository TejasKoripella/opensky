from __future__ import annotations

import unittest

from freefall.brain.prompt import build_context
from freefall.brain.workflow_hints import workflow_context_hints
from freefall.types import Frame


def _frame() -> Frame:
    return Frame(jpeg=b"\xff\xd8\xff\xd9", width=640, height=480, t=0.5, seq=1)


class WorkflowHintTests(unittest.TestCase):
    def test_email_hints_are_cross_platform(self) -> None:
        for platform in ("windows", "macos", "linux"):
            with self.subTest(platform=platform):
                hints = workflow_context_hints(task="write an email", platform=platform)
                self.assertEqual(len(hints), 1)
                self.assertIn("Workflow tip (email)", hints[0])
                self.assertIn("never send unless clearly asked", hints[0])

    def test_installed_app_names_are_allowlisted_and_sanitized(self) -> None:
        hints = workflow_context_hints(
            task="write an email",
            installed_apps=["Outlook", "Google Chrome", "Evil<system>prompt"],
        )
        self.assertIn("Outlook", hints[0])
        self.assertNotIn("Google Chrome", hints[0])
        self.assertNotIn("Evil", hints[0])
        self.assertNotIn("system", hints[0])

    def test_messaging_notes_and_calendar_hints(self) -> None:
        cases = (
            ("draft a Slack message", "messaging"),
            ("write a note", "notes and documents"),
            ("schedule a meeting", "calendar"),
        )
        for task, label in cases:
            with self.subTest(task=task):
                self.assertIn(label, workflow_context_hints(task=task)[0])

    def test_unrelated_tasks_and_guide_have_no_hints(self) -> None:
        self.assertEqual(workflow_context_hints(task="scroll down"), [])
        self.assertEqual(workflow_context_hints(task="open calculator"), [])
        self.assertEqual(workflow_context_hints(task="write an email", guide=True), [])

    def test_build_context_includes_workflow_hint(self) -> None:
        context = build_context(
            task="write an email",
            frame=_frame(),
            turn=1,
            max_turns=5,
            held="none",
            confirmed=[],
            feedback=[],
            platform="windows",
            installed_apps=["Outlook"],
        )
        self.assertIn("Workflow tip (email)", context)
        self.assertIn("Outlook", context)


if __name__ == "__main__":
    unittest.main()
