"""Mouse moves and keys while no task runs must not wake the engine."""

import asyncio
import time
import unittest
from types import SimpleNamespace

from freefall.config import Config
from freefall.desk.engine import Engine
from freefall.safety import KillSwitch


class Loop:
    def __init__(self):
        self.calls = []

    def call_soon_threadsafe(self, call, *args):
        self.calls.append((call, args))


class Brain:
    early, steps_left = None, 0

    def __init__(self):
        self.interrupts = []

    def interrupt(self, reason, keycode=None, at=None):
        self.interrupts.append((reason, keycode, at))


class IdleInputTests(unittest.TestCase):
    def setUp(self):
        capturer = SimpleNamespace(clock=None, ring=SimpleNamespace(newest=lambda: None))
        self.engine = Engine(Config(), SimpleNamespace(capturer=capturer), lambda *a, **k: None)
        self.addCleanup(self.engine.tasks.close)
        self.addCleanup(self.engine.chaser.shutdown)
        self.loop = self.engine.loop = Loop()

    def run_queued(self):
        calls, self.loop.calls = self.loop.calls, []
        for call, args in calls:
            call(*args)

    def test_no_task_no_wakeup(self):
        for _ in range(1000):
            self.engine._user_input("mouse_move", None, time.monotonic())
        self.engine._user_input("key_down", 65)
        self.assertEqual(self.loop.calls, [])

    def test_a_running_task_is_paused(self):
        self.engine._begin()
        self.engine.brain = brain = Brain()
        self.engine._user_input("mouse_move", None, 12.5)
        self.engine._user_input("key_down", 65, 13.0)
        self.run_queued()
        self.assertEqual(brain.interrupts, [("user mouse_move", None, 12.5), ("user key_down", 65, 13.0)])

    def test_input_while_the_task_is_set_up_still_counts(self):
        """The brain is made on the loop's thread: what the user does in that
        moment waits in the queue and reaches the task."""
        self.engine._begin()
        self.engine._user_input("mouse_down", None, 7.0)
        self.engine.brain = brain = Brain()
        self.run_queued()
        self.assertEqual(brain.interrupts, [("user mouse_down", None, 7.0)])

    def test_quiet_again_after_the_task(self):
        self.engine._begin()
        self.engine._task_over()
        self.engine._user_input("mouse_move", None, 1.0)
        self.assertIsNone(self.engine.brain)
        self.assertEqual(self.loop.calls, [])

    def test_outside_setup_failure_clears_task_gate(self):
        def boom(_killswitch):
            raise RuntimeError("no provider")

        self.engine._make_brain = boom
        with self.assertRaisesRegex(RuntimeError, "no provider"):
            asyncio.run(self.engine._outside(["wait 1"]))
        self.assertFalse(self.engine._task_on)
        self.assertIsNone(self.engine.brain)
        for _ in range(100):
            self.engine._user_input("mouse_move", None, 1.0)
        self.assertEqual(self.loop.calls, [])

    def test_esc_twice_does_not_go_this_way(self):
        from freefall.act.interrupt import ESC_KEYCODE, UserInputMonitor

        kill = KillSwitch()
        monitor = UserInputMonitor(kill, on_user_input=self.engine._user_input)
        monitor.handle("key_down", ESC_KEYCODE, False, now=1.0)
        monitor.handle("key_down", ESC_KEYCODE, False, now=1.1)
        self.assertTrue(kill.stopped)
        self.assertEqual(monitor.last_user_input, 1.1)


if __name__ == "__main__":
    unittest.main()
