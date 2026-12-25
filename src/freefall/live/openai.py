"""OpenAI Realtime backend for the always-on session (gpt-realtime-2.1).

One persistent WebSocket with server VAD (barge-in cancels the reply), audio
in at 24 kHz, screen frames as still `input_image` conversation items, and
function calling. Realtime has no video input, so every frame is a separate
image item that stays in the context: we send changed regions when they are
small and delete old image items so the 128K context does not fill up.
"""

from __future__ import annotations

import asyncio
import base64
import json
import ssl
from contextlib import suppress
from typing import Any, AsyncIterator, Sequence
from urllib.parse import urlencode

import certifi
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from ..config import ws_proxy
from ..providers.base import ProviderError
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage
from .link import LiveConnection


# After the user stops talking the server starts the reply itself. If none has
# begun this long after, a waiting tool result asks for one.
AUTO_REPLY_WAIT_S = 2.0


def usage_from(u: dict[str, Any]) -> Usage:
    i = u.get("input_token_details") or {}
    o = u.get("output_token_details") or {}
    out = Usage(
        in_text=int(i.get("text_tokens") or 0),
        in_audio=int(i.get("audio_tokens") or 0),
        in_image=int(i.get("image_tokens") or 0),
        out_text=int(o.get("text_tokens") or 0),
        out_audio=int(o.get("audio_tokens") or 0),
    )
    if not i and u.get("input_tokens"):
        out.in_text = int(u["input_tokens"])
    if not o and u.get("output_tokens"):
        out.out_text = int(u["output_tokens"])
    return out


class OpenAIRealtimeBackend:
    max_fps = 0.5  # every image is a separate item billed on each reply
    # For about 2 s after an act, changed frames (mostly small crops) go out
    # faster so the model sees the result; keep_images bounds what stays billed.
    burst_fps = 2.5
    audio_rate = 24_000
    prefers_crops = True
    keep_images = 2
    vendor = "openai"
    function_call_event = "response.output_item.done"

    def __init__(
        self,
        model: str = "gpt-realtime-2.1",
        *,
        api_key: str | None,
        base_url: str = "https://api.openai.com/v1",
        silence_ms: int = 300,
        speak: bool = False,
        transcribe: str | None = "gpt-4o-mini-transcribe",
    ):
        if not api_key:
            raise ProviderError(f"no {self.vendor} API key")
        self.model = model
        self.name = f"{self.vendor}-realtime:{model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.silence_ms = silence_ms
        self.speak = speak
        self.transcribe = transcribe
        self._ws = None
        self._cm = None
        self._lock = asyncio.Lock()
        self._images: list[str] = []
        self._crops_since_full = 0
        self._seq = 0
        self.frames_sent = 0
        self.reconnects = 0
        self._last_audio = 0
        self._reset_replies()

    def _reset_replies(self) -> None:
        # Only one reply can run at a time, and the server rejects
        # `response.create` while one does. A tool often finishes before the
        # reply that called it is done, so what still needs an answer waits
        # here until the server is free.
        self._owed: set[str] = set()  # call ids (or "text") the model has not answered
        self._acked: set[str] = set()  # the owed ones the server has in the conversation
        self._replying = False
        self._user_speaking = False
        self._auto_reply = False  # the user stopped talking: the server starts a reply
        self._auto_timer: asyncio.Task | None = None
        self._creates = 0

    def url(self) -> str:
        return self.base_url.replace("https://", "wss://", 1) + "/realtime?" + urlencode({"model": self.model})

    def session_update(self, system: str, tools: Sequence[ToolSpec]) -> dict:
        audio_in: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": 24000},
            "turn_detection": {
                "type": "server_vad",
                "silence_duration_ms": self.silence_ms,
                "create_response": True,
                "interrupt_response": True,
            },
        }
        if self.transcribe:
            audio_in["transcription"] = {"model": self.transcribe}
        session: dict[str, Any] = {
            "type": "realtime",
            "instructions": system,
            "output_modalities": ["audio"] if self.speak else ["text"],
            "audio": {"input": audio_in},
            "tools": [
                {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
                for t in tools
            ],
            "tool_choice": "auto",
        }
        return {"type": "session.update", "session": session}

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        url = self.url()
        self._cm = connect(
            url,
            ssl=ssl.create_default_context(cafile=certifi.where()),
            additional_headers={"Authorization": f"Bearer {self._key}"},
            max_size=16 << 20,
            proxy=ws_proxy(url),
            create_connection=LiveConnection,
        )
        self._ws = await self._cm.__aenter__()
        self._reset_replies()
        await self._send(self.session_update(system, tools))
        self._images.clear()
        self._crops_since_full = 0
        self.prefers_crops = False  # no full screen in the new conversation yet

    async def _send(self, payload: dict) -> None:
        if self._ws is None:
            raise ProviderError("Realtime WebSocket is not connected")
        async with self._lock:
            await self._ws.send(json.dumps(payload))

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        from .base import resample_pcm16

        await self._send(
            {"type": "input_audio_buffer.append", "audio": base64.b64encode(resample_pcm16(pcm, rate, 24000)).decode()}
        )

    def image_content(self, frame: Frame) -> dict:
        return {"type": "input_image", "image_url": f"data:{frame.mime};base64,{frame.b64()}"}

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        crop = "crop" in frame.meta
        if crop and (not self._images or not self.prefers_crops):
            return False
        self._seq += 1
        item_id = f"img_{self._seq:06d}"
        content = [self.image_content(frame)]
        if note:
            content.insert(0, {"type": "input_text", "text": note})
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {"id": item_id, "type": "message", "role": "user", "content": content},
            }
        )
        # Crops are relative to the previous update. Keep the whole chain
        # from its full screen, then replace it with a fresh full screen.
        rebase = self._crops_since_full > 0 and not crop
        while self._images and (rebase or len(self._images) >= self.keep_images):
            index = -1 if rebase else 0  # retire dependent crops before their base
            await self._send({"type": "conversation.item.delete", "item_id": self._images[index]})
            self._images.pop(index)
        self._images.append(item_id)
        self._crops_since_full = self._crops_since_full + 1 if crop else 0
        self.prefers_crops = self._crops_since_full + 1 < self.keep_images
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]},
            }
        )
        await self._ask_reply("text")

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        await self._send(
            {
                "type": "conversation.item.create",
                "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps(result)},
            }
        )
        await self._ask_reply(call_id)

    async def _ask_reply(self, owed: str) -> None:
        self._acked.discard(owed)
        self._owed.add(owed)
        await self._create_reply()

    async def _create_reply(self) -> None:
        """Ask for the reply that is owed, once nothing else is replying."""
        if not self._owed or self._replying or self._user_speaking or self._auto_reply:
            return
        owed, self._owed = self._owed, set()
        self._acked.clear()
        self._replying = True
        self._creates += 1
        try:
            await self._send({"type": "response.create", "event_id": f"reply_{self._creates}"})
        except BaseException:
            self._owed |= owed
            self._replying = False
            raise

    async def _auto_reply_missing(self) -> None:
        await asyncio.sleep(AUTO_REPLY_WAIT_S)
        self._auto_reply = False
        with suppress(ConnectionClosed, ProviderError):
            await self._create_reply()

    def _expect_auto_reply(self, on: bool) -> None:
        self._auto_reply = on
        timer, self._auto_timer = self._auto_timer, None
        if timer is not None:
            timer.cancel()
        if on:
            self._auto_timer = asyncio.create_task(self._auto_reply_missing())

    async def _track_replies(self, kind: str, ev: dict) -> None:
        """Follow the server's replies, and send the owed one when it is free."""
        if kind == "input_audio_buffer.speech_started":
            self._user_speaking = True
            self._expect_auto_reply(False)
        elif kind == "input_audio_buffer.speech_stopped":
            self._user_speaking = False
            self._expect_auto_reply(True)
        elif kind in ("conversation.item.added", "conversation.item.created"):
            call_id = (ev.get("item") or {}).get("call_id")
            if call_id in self._owed:
                self._acked.add(call_id)
        elif kind == "response.created":
            self._replying = True
            self._expect_auto_reply(False)
            self._owed -= self._acked  # already in the conversation this reply reads
            self._acked.clear()
        elif kind == "response.done":
            self._replying = False
        elif kind == "error":
            err = ev.get("error") or {}
            if err.get("code") == "conversation_already_has_active_response":
                self._replying = True
                self._owed.add("retry")
            elif str(err.get("event_id") or "").startswith("reply_"):
                self._replying = False  # refused for another reason: not asked again
        else:
            return
        with suppress(ConnectionClosed, ProviderError):  # recv reports a closed socket
            await self._create_reply()

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            try:
                ev = json.loads(await self._ws.recv())
            except ConnectionClosed as exc:
                yield LiveEvent("error", text=f"closed ({exc.code})")
                yield LiveEvent("closed")
                return
            kind = ev.get("type", "")
            await self._track_replies(kind, ev)
            item = str(ev.get("item_id") or "")
            if kind in ("response.output_text.delta", "response.output_audio_transcript.delta"):
                yield LiveEvent("transcript_out", text=ev.get("delta", ""))
            elif kind == "response.output_audio.delta":
                yield LiveEvent("audio_out", audio=base64.b64decode(ev.get("delta", "")))
            elif kind == "conversation.item.input_audio_transcription.delta":
                yield LiveEvent("transcript_in", text=ev.get("delta", ""), utterance=item)
            elif kind == "conversation.item.input_audio_transcription.completed":
                yield LiveEvent("transcript_in", text=ev.get("transcript", ""), final=True, utterance=item)
            elif kind == "input_audio_buffer.speech_started":
                yield LiveEvent("activity", active=True, utterance=item)
            elif kind == "input_audio_buffer.speech_stopped":
                yield LiveEvent("activity", active=False)
            elif kind == self.function_call_event:
                if kind == "response.output_item.done":
                    # The argument stream can end even when the call is interrupted.
                    ev = ev.get("item") or {}
                    if ev.get("type") != "function_call" or ev.get("status") != "completed":
                        continue
                try:
                    args = json.loads(ev.get("arguments") or "{}")
                except ValueError:
                    args = {"_raw": ev.get("arguments")}
                yield LiveEvent("tool_call", call_id=ev.get("call_id", ""), name=ev.get("name", ""), args=args)
            elif kind == "response.done":
                resp = ev.get("response") or {}
                if resp.get("status") == "cancelled":
                    yield LiveEvent("interrupted")
                if resp.get("usage"):
                    yield LiveEvent("usage", usage=usage_from(resp["usage"]))
                yield LiveEvent("turn_complete")
            elif kind == "error":
                err = ev.get("error") or {}
                yield LiveEvent("error", text=str(err.get("code") or err.get("message") or "error"))

    async def close(self) -> None:
        self._expect_auto_reply(False)
        cm, self._cm, self._ws = self._cm, None, None
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                pass


def create(model: str, config, **kw) -> OpenAIRealtimeBackend:
    return OpenAIRealtimeBackend(
        model or "gpt-realtime-2.1",
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
        **kw,
    )
