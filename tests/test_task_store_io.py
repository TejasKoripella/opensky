"""Tests for single-transaction TaskStore mutations and on-disk notes index."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from freefall.tasks import TaskStore


class TaskStoreIOTests(unittest.TestCase):
    def test_on_disk_store_has_notes_index_and_uses_it(self):
        with tempfile.TemporaryDirectory() as td:
            store = TaskStore(Path(td) / "tasks.sqlite")
            try:
                plan = store.db.execute(
                    "EXPLAIN QUERY PLAN SELECT id, text FROM notes WHERE task_id=? ORDER BY id DESC LIMIT ?",
                    (1, 10),
                ).fetchall()
                plan_text = " ".join(str(row[-1]) for row in plan)
                self.assertIn("notes_by_task", plan_text)
            finally:
                store.close()

    def test_add_activate_done_commit_task_and_history_in_one_transaction(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "tasks.sqlite"
            store = TaskStore(db_path, session="s1")
            try:
                commits = 0
                store.db.set_trace_callback(lambda sql: None)

                def on_commit(sql: str) -> None:
                    nonlocal commits
                    if sql.strip().upper() == "COMMIT":
                        commits += 1

                store.db.set_trace_callback(on_commit)

                t1 = store.add("First task")
                self.assertEqual(commits, 1)
                self.assertEqual(t1.status, "active")

                t2 = store.add("Second task")
                self.assertEqual(commits, 2)
                self.assertEqual(t2.status, "queued")

                t2_act = store.activate(t2.id)
                self.assertEqual(commits, 3)
                self.assertIsNotNone(t2_act)
                self.assertEqual(t2_act.status, "active")
                self.assertEqual(store.get(t1.id).status, "queued")

                t2_done = store.done(t2.id)
                self.assertEqual(commits, 4)
                self.assertIsNotNone(t2_done)
                self.assertEqual(t2_done.status, "done")

                # Missing id returns None and performs no commit.
                self.assertIsNone(store.activate(99999))
                self.assertIsNone(store.done(99999))
                self.assertEqual(commits, 4)

                # All history rows were written atomically with their mutations.
                kinds = [r[0] for r in store.db.execute("SELECT kind FROM history ORDER BY id").fetchall()]
                self.assertEqual(kinds, ["task_add", "task_add", "task_activate", "task_done"])
            finally:
                store.close()

    def test_failed_next_id_leaves_active_task_unchanged(self):
        store = TaskStore()
        try:
            t1 = store.add("Keep active")
            store.next_id = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
            with self.assertRaises(RuntimeError):
                store.add("Should fail", activate=True)
            self.assertEqual(store.active().id, t1.id)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
