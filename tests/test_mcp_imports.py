"""The MCP helper only passes requests on: it must not load the brain to do so."""

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"


class McpImportTests(unittest.TestCase):
    def test_the_helper_does_not_load_the_brain(self):
        code = (
            "import sys, freefall.mcp as m; m.build()\n"
            "print(sorted(n for n in sys.modules if n.startswith(('freefall.server', 'freefall.brain', 'PIL'))))"
        )
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)

    def test_one_place_for_the_control_path(self):
        from freefall import control_path, mcp, server

        self.assertIs(server.socket_path, control_path.socket_path)
        self.assertIs(mcp.socket_path, control_path.socket_path)

    def test_without_a_brain_a_session_of_its_own_answers(self):
        from freefall.mcp import Bridge

        async def ask():
            bridge = Bridge()
            try:
                return await bridge.call("tasks"), type(bridge.local).__name__
            finally:
                await bridge.close()

        with tempfile.TemporaryDirectory() as home:
            with mock.patch.object(Path, "home", return_value=Path(home)):
                self.assertEqual(asyncio.run(ask()), ([], "Session"))

    def test_a_running_brain_is_still_found(self):
        from freefall.mcp import Bridge
        from freefall.server import open_control

        class Session:
            async def call(self, op, **args):
                return {"op": op, **args}

        async def ask():
            from freefall.server import Hub

            hub = Hub.__new__(Hub)
            hub.sessions, hub._control_tasks, hub.control_port = {Session()}, set(), 0
            async with open_control(hub, 8765):
                bridge = Bridge()
                return await bridge.call("act", lines=["x"]), bridge.local

        env = {k: v for k, v in os.environ.items() if k != "FREEFALL_PORT"}
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.object(Path, "home", return_value=Path(home)), mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(asyncio.run(ask()), ({"op": "act", "lines": ["x"]}, None))


if __name__ == "__main__":
    unittest.main()
