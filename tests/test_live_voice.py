"""Live mode's voice path, offline: no microphone, network or model.

.venv/bin/python -m unittest tests.test_live_voice
"""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest import mock

from PIL import Image
from websockets.exceptions import ConnectionClosedError

from freefall.capture.ring import FrameRing
from freefall.config import Config
from freefall.live import agent as agent_mod
from freefall.live import gemini, interactions, openai
from freefall.live.agent import BARGED_IN, HEARD_STOP, LiveAgent
from freefall.live.base import LiveEvent
from freefall.providers.base import ProviderError
from freefall.server.session import Session as ServerSession
from freefall.types import Frame

LOUD = b"\x00\x20" * 960  # 40 ms at 24 kHz
QUIET = bytes(1920)


async def until(check, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


def jpeg(color) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, "JPEG")
    return buf.getvalue()


class Backend:
    name = model = "test"
    max_fps = 50.0
    prefers_crops = False

    def __init__(self, duplex=False):
        self.full_duplex = duplex
        self.q = asyncio.Queue()
        self.audio, self.frames, self.results = [], [], []
        self.fail = []  # exceptions raised by the next sends
        self.refuse_frames = 0
        self.reply_gate = asyncio.Event()
        self.reply_gate.set()

    async def connect(self, system, tools):
        pass

    def _maybe_fail(self):
        if self.fail:
            raise self.fail.pop(0)

    async def send_audio(self, pcm, rate):
        self._maybe_fail()
        self.audio.append(pcm)

    async def send_frame(self, frame, note=""):
        self._maybe_fail()
        if self.refuse_frames:
            self.refuse_frames -= 1
            return False
        self.frames.append(frame)
        return True

    async def send_text(self, text):
        pass

    async def send_tool_result(self, call_id, name, result):
        await self.reply_gate.wait()
        self._maybe_fail()
        self.results.append((call_id, result))

    async def events(self):
        while True:
            ev = await self.q.get()
            if isinstance(ev, Exception):
                raise ev
            yield ev

    async def close(self):
        pass


class Session:
    def __init__(self):
        self.clock = SimpleNamespace(now=time.monotonic)
        self.ring = FrameRing()
        self.sent, self.voice = [], []
        self.live = None
        self.stops = self.live_stops = 0
        self.stop_gate = asyncio.Event()
        self.stop_gate.set()

    async def emit(self, kind, **data):
        self.sent.append((kind, data))

    async def emit_media(self, kind, payload):
        self.voice.append(payload)

    async def stop(self):
        self.stops += 1
        self.live.cancel_tools()
        await self.stop_gate.wait()

    async def live_stop(self, *, disconnected=False):
        self.live_stops += 1
        self.live = None

    def flushes(self):
        return sum(1 for k, d in self.sent if k == "live.activity" and d.get("interrupted"))


class AgentCase(unittest.IsolatedAsyncioTestCase):
    async def live(self, duplex=False, speak=True):
        self.s = Session()
        self.b = Backend(duplex)
        self.a = LiveAgent(self.s, self.b, SimpleNamespace(stats={}), None, speak=speak)
        self.s.live = self.a
        await self.a.start()
        self.addAsyncCleanup(self.a.close)

    async def feed(self, *events):
        for ev in events:
            self.b.q.put_nowait(ev)
        await until(self.b.q.empty)
        await asyncio.sleep(0.01)

    def say(self, call_id):
        return LiveEvent("tool_call", call_id=call_id, name="say", args={"text": "hi"})


class Pumps(AgentCase):
    async def test_audio_survives_a_dropped_socket_without_losing_words(self):
        await self.live()
        self.b.fail = [ConnectionClosedError(None, None), ProviderError("not connected")]
        self.a.feed_audio(b"\x01\x00")
        self.a.feed_audio(b"\x02\x00")
        await until(lambda: len(self.b.audio) == 2)
        self.assertEqual(self.b.audio, [b"\x01\x00", b"\x02\x00"])

    async def test_a_bad_chunk_is_skipped_at_once(self):
        await self.live()
        self.b.fail = [ValueError("bad")]
        self.a.feed_audio(b"\x01\x00")
        self.a.feed_audio(b"\x02\x00")
        await until(lambda: self.b.audio == [b"\x02\x00"])
        self.assertEqual(self.a.metrics.audio_dropped, 1)

    async def test_a_full_queue_keeps_the_newest_words(self):
        a = LiveAgent(Session(), Backend(), None, None)
        for i in range(503):
            a.feed_audio(i.to_bytes(2, "little"))
        got = [a.audio_q.get_nowait() for _ in range(a.audio_q.qsize())]
        self.assertEqual((got[0], got[-1], len(got)), ((3).to_bytes(2, "little"), (502).to_bytes(2, "little"), 500))

    async def test_frames_survive_an_error_and_a_refused_frame_is_retried(self):
        await self.live()
        self.a.idle_gap_s = 0
        self.b.refuse_frames = 1
        self.s.ring.push(Frame(jpeg("red"), 64, 48, 1.0))
        await until(lambda: len(self.b.frames) == 1)  # no second push needed
        self.b.fail = [ConnectionClosedError(None, None)]
        self.s.ring.push(Frame(jpeg("blue"), 64, 48, 2.0))
        await until(lambda: len(self.b.frames) == 2)

    async def test_a_hold_that_starts_while_decoding_keeps_the_frame_here(self):
        await self.live()
        held = []
        self.s.frame_hold = lambda f: held[0] if held else None
        decode = self.a._changed

        def decode_then_hold(f, prev):
            out = decode(f, prev)
            held.append("hold")
            return out

        self.a._changed = decode_then_hold
        self.s.ring.push(Frame(jpeg("red"), 64, 48, 1.0))
        await until(lambda: self.a.metrics.frames_skipped)
        self.assertEqual(self.b.frames, [])

    async def test_a_broken_event_stream_ends_live_visibly(self):
        await self.live()
        self.b.q.put_nowait(ValueError("not JSON"))
        await until(lambda: self.s.live_stops == 1)


class Stopping(AgentCase):
    async def test_final_stop_works_without_the_model(self):
        await self.live()
        await self.feed(LiveEvent("transcript_in", text="Stop.", final=True), self.say("c1"))
        self.assertEqual(self.s.stops, 1)
        self.assertEqual(self.b.results, [("c1", {"ok": False, "error": HEARD_STOP})])

    async def test_unfinished_stop_works_and_stops_once(self):
        await self.live()
        await self.feed(LiveEvent("transcript_in", text="st"), LiveEvent("transcript_in", text="op"))
        self.assertEqual(self.s.stops, 0)
        await until(lambda: self.s.stops == 1)
        await self.feed(LiveEvent("transcript_in", text="Stop.", final=True))
        self.assertEqual(self.s.stops, 1)

    async def test_stop_the_timer_is_a_task(self):
        await self.live()
        await self.feed(LiveEvent("transcript_in", text="stop"), LiveEvent("transcript_in", text=" the timer"))
        await asyncio.sleep(agent_mod.STOP_SETTLE_S + 0.1)
        self.assertEqual(self.s.stops, 0)

    async def test_stop_after_an_earlier_request_without_speech_events(self):
        await self.live()
        await self.feed(LiveEvent("transcript_in", text="open Safari"), self.say("c1"))
        await asyncio.sleep(agent_mod.UTTERANCE_GAP_ANSWERED_S + 0.05)
        await self.feed(LiveEvent("transcript_in", text="stop"))
        await until(lambda: self.s.stops == 1)

    async def test_follow_up_runs_after_a_slow_stop(self):
        await self.live()
        self.s.stop_gate.clear()
        await self.feed(
            LiveEvent("activity", active=True),
            LiveEvent("transcript_in", text="stop", final=True),
            LiveEvent("activity", active=False),
            LiveEvent("activity", active=True),  # heard although the stop is not over
            self.say("c1"),
        )
        self.assertEqual(self.b.results, [])
        self.s.stop_gate.set()
        await until(lambda: self.b.results == [("c1", {"ok": True})])

    async def test_late_stop_transcript_does_not_refuse_the_next_request(self):
        await self.live()
        await self.feed(
            LiveEvent("activity", active=True, utterance="a"),
            LiveEvent("activity", active=False),
            LiveEvent("activity", active=True, utterance="b"),
            LiveEvent("transcript_in", text="Stop", final=True, utterance="a"),
        )
        self.assertEqual(self.s.stops, 1)
        await self.feed(self.say("c1"))
        await until(lambda: self.b.results == [("c1", {"ok": True})])

    async def test_noise_does_not_release_stop_before_the_next_request(self):
        await self.live()
        await self.feed(LiveEvent("transcript_in", text="stop", final=True))
        for pcm in [LOUD] * 10:  # the tail of "stop" itself
            self.a.feed_audio(pcm)
        await until(lambda: len(self.b.audio) == 10)
        self.assertTrue(self.a.heard_stop)
        for pcm in [QUIET] * 10 + [LOUD] * 6:
            self.a.feed_audio(pcm)
        await until(lambda: len(self.b.audio) == 26)
        await self.feed(self.say("late"))
        self.assertTrue(self.a.heard_stop)
        self.assertEqual(self.b.results[-1][1]["error"], HEARD_STOP)
        await self.feed(LiveEvent("transcript_in", text="open Notes", final=True))
        self.assertFalse(self.a.heard_stop)

    def test_client_platform_controls_live_navigation(self):
        mac = agent_mod.live_prompt("macos")
        self.assertIn('open "Safari"', mac)
        self.assertIn("cmd+shift+g", mac)
        for platform in ("windows", "linux"):
            other = agent_mod.live_prompt(platform)
            self.assertNotIn("cmd+", other)
            self.assertIn("ctrl+a", other)


class RealSession(unittest.IsolatedAsyncioTestCase):
    async def test_openai_audio_output_requires_explicit_opt_in(self):
        for speak in (False, True):
            s = ServerSession(Config(live_provider="openai-realtime:test", decider="local"))
            self.addAsyncCleanup(s.close)
            with mock.patch("freefall.live.make_backend", return_value=Backend()) as make:
                await s.live_start(speak=speak)
                self.assertIs(make.call_args.kwargs["speak"], speak)

    async def test_spoken_stop_ends_the_job_and_an_act_then_takes_a_follow_up(self):
        s, b = ServerSession(Config()), Backend()
        a = s.live = LiveAgent(s, b, SimpleNamespace(stats={}), None)
        await a.start()
        self.addAsyncCleanup(s.close)
        holding = asyncio.Event()

        async def act(lines=()):
            with s.live_turn() as held:
                self.assertTrue(held)
                holding.set()
                await asyncio.sleep(60)

        a.tool_act = act
        b.q.put_nowait(LiveEvent("tool_call", call_id="c1", name="act", args={"lines": ["wait 1"]}))
        await holding.wait()
        s.job = asyncio.create_task(asyncio.sleep(60))
        b.q.put_nowait(LiveEvent("transcript_in", text="Stop!", final=True))
        b.q.put_nowait(LiveEvent("activity", active=True))
        b.q.put_nowait(LiveEvent("tool_call", call_id="c2", name="task", args={"op": "add", "text": "next"}))
        await until(lambda: len(b.results) == 2)
        self.assertEqual(b.results[0], ("c1", {"ok": False, "error": "stopped by the user"}))
        self.assertTrue(b.results[1][1]["ok"])
        self.assertTrue(s.job.cancelled())
        self.assertFalse(s.turn_busy())


class Interrupting(AgentCase):
    async def test_talking_over_a_finished_reply_drops_its_queued_voice(self):
        await self.live()
        await self.feed(
            LiveEvent("audio_out", audio=bytes(48_000 * 5)),
            LiveEvent("turn_complete"),
            LiveEvent("activity", active=True),
        )
        self.assertEqual(self.s.flushes(), 1)
        await self.feed(LiveEvent("audio_out", audio=b"\x01\x00"))  # the next reply is heard
        self.assertEqual(self.s.voice[-1], b"\x01\x00")

    async def test_the_rest_of_an_interrupted_reply_is_not_played(self):
        await self.live()
        await self.feed(
            LiveEvent("audio_out", audio=bytes(48_000)),
            LiveEvent("activity", active=True),
            LiveEvent("audio_out", audio=b"\x01\x00"),
        )
        self.assertEqual(len(self.s.voice), 1)
        await self.feed(LiveEvent("interrupted"), LiveEvent("audio_out", audio=b"\x02\x00"))
        self.assertEqual(self.s.voice[-1], b"\x02\x00")
        self.assertEqual(self.a.metrics.interrupts, 1)

    async def test_talking_keeps_a_running_tool_unless_duplex(self):
        for duplex in (False, True):
            with self.subTest(duplex=duplex):
                await self.live(duplex)
                go = asyncio.Event()

                async def slow(text="", go=go):
                    await go.wait()
                    return {"ok": True}

                self.a.tool_say = slow
                await self.feed(self.say("c1"), LiveEvent("activity", active=True))
                go.set()
                want = {"ok": False, "error": BARGED_IN} if duplex else {"ok": True}
                await until(lambda want=want: self.b.results == [("c1", want)])

    async def test_a_call_cancelled_before_it_ran_or_twice_still_answers(self):
        await self.live(duplex=True)
        self.b.reply_gate.clear()
        await self.a._on_event(self.say("c1"))
        await self.a._on_event(LiveEvent("activity", active=True))  # before the tool's first step
        await self.a._on_event(self.say("c2"))
        await asyncio.sleep(0.01)  # c2 ran and is sending its result
        self.a.cancel_tools()
        await asyncio.sleep(0.01)
        self.b.reply_gate.set()
        await until(lambda: len(self.b.results) == 2)
        self.assertEqual(dict(self.b.results), {"c1": {"ok": False, "error": BARGED_IN}, "c2": {"ok": True}})

    async def test_a_tool_result_survives_a_dropped_socket(self):
        await self.live()
        self.b.fail = [ConnectionClosedError(None, None)]
        await self.feed(self.say("c1"))
        await until(lambda: self.b.results == [("c1", {"ok": True})])


class Socket:
    """A provider socket: `sent` payloads, `recv` from a queue."""

    def __init__(self):
        self.sent, self.q = [], asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def recv(self):
        item = await self.q.get()
        if isinstance(item, Exception):
            raise item
        return json.dumps(item)

    def got(self, **item):
        self.q.put_nowait(item)


class OpenAIReplies(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ws = Socket()
        with mock.patch.object(openai, "connect", lambda *a, **k: self.ws):
            self.b = openai.OpenAIRealtimeBackend(api_key="x")
            await self.b.connect("", [])
        self.out = []

        async def read():
            async for ev in self.b.events():
                self.out.append(ev)

        task = asyncio.create_task(read())

        async def end():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self.b.close()

        self.addAsyncCleanup(end)

    async def server(self, *events):
        for kind, extra in events:
            self.ws.got(type=kind, **extra)
        await until(self.ws.q.empty)
        await asyncio.sleep(0.01)

    def creates(self):
        return sum(1 for m in self.ws.sent if m["type"] == "response.create")

    async def test_result_of_a_fast_tool_waits_for_the_reply_to_end(self):
        await self.server(("response.created", {}))
        await self.b.send_tool_result("c1", "say", {"ok": True})
        await self.b.send_tool_result("c2", "say", {"ok": True})
        self.assertEqual(self.creates(), 0)
        await self.server(("response.done", {"response": {"status": "completed"}}))
        self.assertEqual(self.creates(), 1)
        await self.server(("response.created", {}), ("response.done", {}))
        self.assertEqual(self.creates(), 1)

    async def test_idle_result_is_asked_about_at_once(self):
        await self.b.send_tool_result("c1", "say", {"ok": True})
        self.assertEqual(self.creates(), 1)

    async def test_the_servers_own_reply_covers_a_result_it_has(self):
        await self.server(("input_audio_buffer.speech_started", {"item_id": "u1"}))
        await self.b.send_tool_result("c1", "say", {"ok": True})
        await self.server(
            ("conversation.item.added", {"item": {"type": "function_call_output", "call_id": "c1"}}),
            ("input_audio_buffer.speech_stopped", {"item_id": "u1"}),
            ("response.created", {}),
            ("response.done", {}),
        )
        self.assertEqual(self.creates(), 0)
        self.assertEqual(self.out[0].utterance, "u1")

    async def test_no_automatic_reply_or_a_rejected_one_does_not_stall(self):
        with mock.patch.object(openai, "AUTO_REPLY_WAIT_S", 0.02):
            await self.server(("input_audio_buffer.speech_started", {}), ("input_audio_buffer.speech_stopped", {}))
            await self.b.send_tool_result("c1", "say", {"ok": True})
            await until(lambda: self.creates() == 1)
        active = {"error": {"code": "conversation_already_has_active_response", "event_id": "reply_1"}}
        await self.server(("error", active), ("response.done", {}))
        self.assertEqual(self.creates(), 2)
        await self.server(("error", {"error": {"code": "other", "event_id": "reply_2"}}))
        await self.b.send_tool_result("c2", "say", {"ok": True})
        self.assertEqual(self.creates(), 3)


class Reconnecting(unittest.IsolatedAsyncioTestCase):
    async def test_duplex_waits_for_the_handshake_and_retries(self):
        first, second = Socket(), Socket()
        broken = mock.Mock(side_effect=OSError("network down"))
        opens = iter([lambda: first, broken, lambda: second])
        b = interactions.GeminiInteractionsBackend(api_key="x", connector=lambda *a, **k: next(opens)())
        first.got(event_type="interaction.created", interaction_id="i1")
        with mock.patch.object(interactions, "RECONNECT_DELAYS_S", (0, 0.01)):
            await b.connect("", [])
            self.addAsyncCleanup(b.close)
            events = b.events()
            nxt = asyncio.create_task(anext(events))
            first.got(event_type="interaction.requires_reconnection")
            await until(lambda: second.sent)
            audio = asyncio.create_task(b.send_audio(b"\x01\x00" * 160, 16_000))
            await asyncio.sleep(0.15)  # longer than the silence keepalive
            self.assertEqual([m["event_type"] for m in second.sent], ["interaction.connect"])
            second.got(event_type="interaction.connected", interaction_id="i1")
            await audio
            self.assertEqual(second.sent[1]["event_type"], "input.audio.append")
            second.got(event_type="output.transcript.start", transcript_id="t", source="user")
            self.assertEqual((await nxt).kind, "activity")
            await events.aclose()

    async def test_gemini_waits_for_setup_and_retries(self):
        first, second = Socket(), Socket()
        broken = mock.Mock(side_effect=OSError("network down"))
        opens = iter([lambda: first, broken, lambda: second])
        b = gemini.GeminiLiveBackend(api_key="x")
        first.got(setupComplete={})
        with (
            mock.patch("freefall.providers.gemini_live.connect", lambda *a, **k: next(opens)()),
            mock.patch.object(gemini, "RECONNECT_DELAYS_S", (0, 0.01)),
        ):
            await b.connect("", [])
            self.addAsyncCleanup(b.close)
            events = b.events()
            nxt = asyncio.create_task(anext(events))
            first.got(sessionResumptionUpdate={"newHandle": "h", "resumable": True})
            first.q.put_nowait(ConnectionClosedError(None, None))
            await until(lambda: second.sent)
            audio = asyncio.create_task(b.send_audio(b"\x01\x00" * 160, 16_000))
            await asyncio.sleep(0.02)
            self.assertEqual([list(m) for m in second.sent], [["setup"]])
            second.got(setupComplete={})
            await audio
            self.assertIn("audio", second.sent[1]["realtimeInput"])
            tail = {"parts": [{"inlineData": {"data": "AAAA"}}]}
            second.got(serverContent={"interrupted": True, "modelTurn": tail, "turnComplete": True})
            self.assertEqual((await nxt).kind, "interrupted")
            self.assertEqual((await anext(events)).kind, "turn_complete")  # not the cut-off voice
            await events.aclose()


if __name__ == "__main__":
    unittest.main()
