"""Unit tests for proactive task-handling and drafting guidance in prompts."""

from __future__ import annotations

import unittest

from freefall.agents import antigravity
from freefall.brain.ahead import planning_prompt
from freefall.brain.prompt import GUIDE_PROMPT, GUIDE_PROMPT_V1, _TEMPLATE, system_prompt


class TestPlannerProactivePrompts(unittest.TestCase):
    def test_acting_prompt_includes_proactive_and_drafting_guidance_across_platforms(self) -> None:
        for plat in ("macos", "windows", "linux"):
            prompt = system_prompt(platform=plat)
            lower = prompt.lower()
            # Act first on obvious preparatory step, then ask briefly via say without done.
            self.assertIn("high-level or underspecified", lower)
            self.assertIn("obvious preparatory step", lower)
            self.assertIn('say "..." without done', prompt)
            self.assertIn("invent fake recipients or content", lower)

            # Drafting quality + never-send-without-asking rule.
            self.assertIn("natural, complete, well-structured text", lower)
            self.assertIn("subject, greeting, body, and sign-off", lower)
            self.assertIn("stop at the draft", lower)
            self.assertIn("never send, post, or submit unless clearly asked", lower)
            self.assertIn("Never send, delete, buy, post or submit anything the user did not clearly ask for.", prompt)

    def test_acting_prompt_preserves_guidance_with_planning_ahead_and_options(self) -> None:
        base = system_prompt(platform="macos", app_client=True, elements=True, pointer=True)
        ahead = planning_prompt(base)
        for prompt in (base, ahead):
            self.assertIn('say "..." without done', prompt)
            self.assertIn("natural, complete, well-structured text", prompt.lower())
            self.assertIn("stop at the draft", prompt.lower())

    def test_guide_mode_unchanged(self) -> None:
        for plat in ("macos", "windows", "linux"):
            guide = system_prompt(platform=plat, guide=True, elements=True)
            self.assertIn("Guide mode", guide)
            self.assertNotIn("high-level or underspecified", guide.lower())
            self.assertNotIn("stop at the draft", guide.lower())
            if plat == "macos":
                self.assertTrue(guide.startswith(GUIDE_PROMPT))

            guide_v1 = system_prompt(platform=plat, guide=True, draw=False)
            self.assertNotIn("high-level or underspecified", guide_v1.lower())
            if plat == "macos":
                self.assertTrue(guide_v1.startswith(GUIDE_PROMPT_V1))

    def test_planner_prompt_remains_concise(self) -> None:
        # Keep the system prompt overhead tight across all platforms.
        self.assertLess(len(_TEMPLATE), 3200)
        for plat in ("macos", "windows", "linux"):
            prompt = system_prompt(platform=plat)
            self.assertLess(len(prompt), 5800, f"system_prompt too long for {plat}: {len(prompt)}")


class TestAntigravityFirstMessage(unittest.TestCase):
    def test_first_message_includes_proactive_act_then_ask_without_done(self) -> None:
        for plat in ("macos", "windows", "linux", None):
            msg = antigravity.first_message(plat)
            lower = msg.lower()
            self.assertIn("obvious preparatory steps", lower)
            self.assertIn('say "your concise question" WITHOUT done', msg)
            self.assertIn("pauses and waits for the user's answer", lower)
            self.assertNotIn('say "your question" and then done', msg)

            # Drafting guidance and safety boundary.
            self.assertIn("natural, complete, well-structured text", lower)
            self.assertIn("leave drafts unsent unless the user explicitly asked to send", lower)
            self.assertIn("never invent fake recipients or content", lower)

    def test_first_message_keeps_platform_modifier_and_remains_concise(self) -> None:
        mac_msg = antigravity.first_message("macos")
        win_msg = antigravity.first_message("windows")
        self.assertIn("cmd+n", mac_msg)
        self.assertIn("ctrl+n", win_msg)
        self.assertLess(len(antigravity.FIRST), 1600)
        self.assertLess(len(mac_msg), 3100)


if __name__ == "__main__":
    unittest.main()
