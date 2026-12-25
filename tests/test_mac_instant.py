"""Only exact, unambiguous Mac requests take the model-free path."""

import unittest

from freefall import instant
from freefall.commands import Command, parse_line


class MacInstantTests(unittest.TestCase):
    def test_single_command_uses_supported_mac_actions(self):
        for words, app, line in (
            ("Please switch to Safari.", None, 'open "Safari"'),
            ("launch Chrome", "Finder", 'open "Google Chrome"'),
            ("open chrome", None, 'open "Google Chrome"'),
            ("Go to my Downloads folder", None, 'open "Downloads"'),
            ("go to Applications", None, 'open "Applications"'),
            ("switch to System Settings", None, 'open "System Settings"'),
            ("go up one folder", "Finder", "press cmd+up"),
            ("go to folder", "Finder", "press cmd+shift+g"),
            ("new Finder window", "com.apple.finder", "press cmd+n"),
            ("focus the address bar", "Safari", "press cmd+l"),
            ("select the URL bar", "Google Chrome", "press cmd+l"),
        ):
            with self.subTest(words=words):
                intent = instant.match(words, platform="macos", app=app)
                self.assertIsNotNone(intent)
                self.assertEqual(instant.plan(intent, 800, 600), [line])
                self.assertIsInstance(parse_line(line), Command)

    def test_unclear_or_wrong_context_uses_planner(self):
        for words, app in (
            ("focus the address bar", None),
            ("focus the address bar", "Mail"),
            ("go up one folder", "Safari"),
            ("new Finder window", "Terminal"),
            ("go to folder", "Notes"),
            ("switch to the last window", "Finder"),
            ("switch to Safari then log in", "Safari"),
            ("go to Documents and delete everything", "Finder"),
            ("launch an app", "Finder"),
            ("don't launch Chrome", "Finder"),
            ("go to the next meeting", "Calendar"),
        ):
            with self.subTest(words=words):
                self.assertIsNone(instant.match(words, platform="macos", app=app))

    def test_other_platforms_are_unchanged(self):
        for platform in ("linux", "windows"):
            self.assertIsNone(instant.match("go up one folder", platform=platform, app="Finder"))
            self.assertIsNone(instant.match("switch to Safari", platform=platform))
            self.assertIsNone(instant.match("focus the address bar", platform=platform, app="Firefox"))
            self.assertEqual(instant.match("open Chrome", platform=platform).text, "Chrome")
