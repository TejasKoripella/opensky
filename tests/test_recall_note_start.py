"""Tests for skipping redundant starts.json writes in PlanMemory.note_start()."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from freefall.brain.recall import MAX_STARTS, STARTS_NAME, PlanMemory


class PlanMemoryNoteStartTests(unittest.TestCase):
    def test_first_two_calls_write_and_third_plus_identical_skip_write(self):
        with tempfile.TemporaryDirectory() as td:
            plans_path = Path(td) / "plans.json"
            mem = PlanMemory(plans_path)
            with patch.object(mem, "_write", wraps=mem._write) as mock_write:
                mem.note_start("open inbox", "Mail", 'open "Mail"')
                self.assertEqual(mock_write.call_count, 1)

                mem.note_start("open inbox", "Mail", 'open "Mail"')
                self.assertEqual(mock_write.call_count, 2)

                # 3rd+ identical calls must not trigger _write / disk rewrites.
                for _ in range(5):
                    mem.note_start("open inbox", "Mail", 'open "Mail"')
                self.assertEqual(mock_write.call_count, 2)

            self.assertTrue(plans_path.with_name(STARTS_NAME).exists())

    def test_unsafe_or_empty_steps_also_skip_write_after_two_calls(self):
        with tempfile.TemporaryDirectory() as td:
            mem = PlanMemory(Path(td) / "plans.json")
            with patch.object(mem, "_write", wraps=mem._write) as mock_write:
                mem.note_start("search weather", "Safari", 'open "https://example.com?q=rain"')
                self.assertEqual(mock_write.call_count, 1)

                mem.note_start("search weather", "Safari", "")
                self.assertEqual(mock_write.call_count, 2)

                for _ in range(3):
                    mem.note_start("search weather", "Safari", 'type "secret"')
                self.assertEqual(mock_write.call_count, 2)

    def test_different_safe_value_updates_and_writes(self):
        with tempfile.TemporaryDirectory() as td:
            plans_path = Path(td) / "plans.json"
            mem = PlanMemory(plans_path)
            with patch.object(mem, "_write", wraps=mem._write) as mock_write:
                mem.note_start("open inbox", "Mail", 'open "Mail"')
                mem.note_start("open inbox", "Mail", 'open "Mail"')
                self.assertEqual(mock_write.call_count, 2)

                # Different safe step must update starts[key] and write to disk.
                mem.note_start("open inbox", "Mail", 'tap "Inbox"')
                self.assertEqual(mock_write.call_count, 3)
                self.assertEqual(mem.starts["Mail|open inbox"], ['open "Mail"', 'tap "Inbox"'])

                # Second consecutive call with the new step updates to [new, new] and writes.
                mem.note_start("open inbox", "Mail", 'tap "Inbox"')
                self.assertEqual(mock_write.call_count, 4)
                self.assertEqual(mem.starts["Mail|open inbox"], ['tap "Inbox"', 'tap "Inbox"'])

                # Third consecutive call with the new step skips writing again.
                mem.note_start("open inbox", "Mail", 'tap "Inbox"')
                self.assertEqual(mock_write.call_count, 4)

    def test_start_for_preserved_across_reloads(self):
        with tempfile.TemporaryDirectory() as td:
            plans_path = Path(td) / "plans.json"
            mem = PlanMemory(plans_path)

            # After 1 call, not enough agreement yet.
            mem.note_start("open inbox", "Mail", 'open "Mail"')
            self.assertIsNone(mem.start_for("open inbox", "Mail"))
            self.assertIsNone(PlanMemory(plans_path).start_for("open inbox", "Mail"))

            # After 2nd identical call, start_for agrees both in-memory and after reload.
            mem.note_start("open inbox", "Mail", 'open "Mail"')
            self.assertEqual(mem.start_for("open inbox", "Mail"), 'open "Mail"')
            self.assertEqual(PlanMemory(plans_path).start_for("open inbox", "Mail"), 'open "Mail"')

            # After 3rd+ identical calls (skipped writes), reloaded store still agrees.
            for _ in range(3):
                mem.note_start("open inbox", "Mail", 'open "Mail"')
            self.assertEqual(PlanMemory(plans_path).start_for("open inbox", "Mail"), 'open "Mail"')

            # After a different step, agreement resets across reload.
            mem.note_start("open inbox", "Mail", 'tap "Inbox"')
            self.assertIsNone(mem.start_for("open inbox", "Mail"))
            self.assertIsNone(PlanMemory(plans_path).start_for("open inbox", "Mail"))

            # Two consecutive calls with the new step establish new agreement across reload.
            mem.note_start("open inbox", "Mail", 'tap "Inbox"')
            self.assertEqual(mem.start_for("open inbox", "Mail"), 'tap "Inbox"')
            self.assertEqual(PlanMemory(plans_path).start_for("open inbox", "Mail"), 'tap "Inbox"')

    def test_eviction_order_preserved_when_skipping_writes(self):
        with tempfile.TemporaryDirectory() as td:
            mem = PlanMemory(Path(td) / "plans.json")
            # Seed MAX_STARTS distinct keys in insertion order.
            words = [f"item{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(MAX_STARTS)]
            for w in words:
                mem.starts[f"App|open {w}"] = ['open "App"', 'open "App"']
            first_key = f"App|open {words[0]}"

            with patch.object(mem, "_write", wraps=mem._write) as mock_write:
                # Repeat call for the oldest key skips write and keeps insertion order intact.
                mem.note_start(f"open {words[0]}", "App", 'open "App"')
                self.assertEqual(mock_write.call_count, 0)
                self.assertEqual(len(mem.starts), MAX_STARTS)
                self.assertEqual(next(iter(mem.starts)), first_key)

                # Adding a brand-new key evicts the oldest key and writes.
                mem.note_start("open brandnew", "App", 'open "App"')
                self.assertEqual(mock_write.call_count, 1)
                self.assertEqual(len(mem.starts), MAX_STARTS)
                self.assertNotIn(first_key, mem.starts)
                self.assertIn("App|open brandnew", mem.starts)


if __name__ == "__main__":
    unittest.main()
