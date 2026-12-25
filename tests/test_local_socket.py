"""The app's socket to the brain, offline: loopback only, no model.

.venv/bin/python -m unittest tests.test_local_socket
"""

from __future__ import annotations

import asyncio
import contextlib
import unittest
from unittest import mock

from websockets.asyncio.client import connect

from freefall import server
from freefall.config import Config


class NoCompression(unittest.IsolatedAsyncioTestCase):
    async def test_the_brain_declines_compression(self):
        """A client that offers permessage-deflate, as URLSession does, still
        connects, and the brain does not take the offer up."""
        listening = asyncio.get_running_loop().create_future()
        real = server.listen

        @contextlib.asynccontextmanager
        async def listen(*args, **kwargs):
            async with real(*args, **kwargs) as ws_server:
                listening.set_result(ws_server.sockets[0].getsockname()[1])
                yield ws_server

        # No control socket: it would be made in the user's ~/.freefall.
        with (
            mock.patch.object(server, "listen", listen),
            mock.patch.object(server, "open_control", lambda hub, port: contextlib.nullcontext(hub)),
        ):
            brain = asyncio.create_task(server.serve("127.0.0.1", 0, Config()))
            try:
                async with asyncio.timeout(10):
                    port = await listening
                    async with connect(f"ws://127.0.0.1:{port}/v1/session", compression="deflate", proxy=None) as ws:
                        self.assertIn("permessage-deflate", ws.request.headers["Sec-WebSocket-Extensions"])
                        self.assertNotIn("Sec-WebSocket-Extensions", ws.response.headers)
            finally:
                brain.cancel()
                await asyncio.gather(brain, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
