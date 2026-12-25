"""Hold to talk: the microphone is open only while the keys (or the panel's
button) are held, and speech becomes text on this computer when a speech
model is installed here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable

from ..audio.early import EarlyTranscriber, early_enabled
from ..audio.stt import make_stt
from ..audio.utterance import clean_transcript, heard_speech, is_stop
from ..config import Config
from ..redact import error_text
from .engine import Engine

RATE = 16000
MAX_S = 60
TAIL_S = 0.12  # people let go on the last syllable
# While they talk, what was said so far is made out now and then, for the
# first step (brain/guess.py). Only with a speech model on this computer. It
# does one recording at a time and cannot be interrupted, so the whole request
# waits for a listen that is still going: a quick one may come often, at a
# quarter of the time at most, a slow one or one with nothing more to find
# only now and then.
FIRST_LISTEN_S, LISTEN_AGAIN_S, MAX_LISTENS = 1.3, 1.6, 3
QUICK_S, QUICK_FIRST_S, QUICK_AGAIN_S = 0.35, 0.8, 0.3
PAUSE_S = 0.25  # quiet for this long: the last word is whole

Mic = Callable[[], AsyncIterator[tuple[bytes, int]]]


class Talk:
    def __init__(self, engine: Engine, cfg: Config, mic: Mic | None = None, stt=None):
        self.engine, self.cfg = engine, cfg
        self.mic = mic
        self._stt = stt
        self._audio = bytearray()
        self._early: EarlyTranscriber | None = None
        self._listening: asyncio.Task | None = None
        self._following: asyncio.Task | None = None
        self._takes = float("inf")  # seconds the last transcription took

    @property
    def stt(self):
        if self._stt is None:
            self._stt = make_stt(self.cfg.stt, self.cfg)
        return self._stt

    async def warm(self) -> None:
        """Load the speech model now, so the first request does not wait for it."""
        try:
            if early_enabled(self.cfg):
                await self.stt.transcribe(b"\0\0" * (RATE // 2), RATE)  # loads it
                await self._make_out(b"\0\0" * (RATE // 2))
        except Exception as exc:
            self.engine.tell("notice", text=f"Voice is not ready: {error_text(exc, limit=160)} You can type.")

    def press(self) -> None:
        if self._listening is not None and not self._listening.done():
            return
        self.engine.get_ready()
        self._audio = bytearray()
        try:
            self._early = EarlyTranscriber(self.stt, RATE) if early_enabled(self.cfg) else None
        except Exception:
            self._early = None
        self.engine.tell("state", state="listening")
        loop = asyncio.get_running_loop()
        self._listening = loop.create_task(self._listen(self._audio, self._early))
        if self._early is not None and self.cfg.guess_first:
            self._following = loop.create_task(self._follow())

    async def _listen(self, audio: bytearray, early: EarlyTranscriber | None) -> None:
        if self.mic is None:
            from ..audio import mic_chunks

            chunks = mic_chunks(RATE)
        else:
            chunks = self.mic()
        try:
            async for chunk, _ in chunks:
                audio.extend(chunk)
                if early is not None:
                    early.feed(chunk, audio)
                if len(audio) > RATE * 2 * MAX_S:
                    return
        finally:
            await chunks.aclose()

    async def _make_out(self, pcm: bytes) -> str:
        t0 = time.monotonic()
        text = clean_transcript(await self.stt.transcribe(pcm, RATE))
        self._takes = time.monotonic() - t0
        return text

    async def _follow(self) -> None:
        """Give the engine the words so far. Each run keeps the speech model
        busy, and the last words matter most."""
        at = QUICK_FIRST_S if self._takes <= QUICK_S else FIRST_LISTEN_S
        listens = 0
        while True:
            while len(self._audio) < at * RATE * 2:
                await asyncio.sleep(0.02)
            pcm, wanted = bytes(self._audio), True
            if heard_speech(pcm, RATE):
                paused = self._early is not None and self._early.quiet_s >= PAUSE_S
                try:
                    text = await self._make_out(pcm)
                except Exception:
                    return  # the whole recording will say what is wrong
                listens += 1
                # The last word may be cut in half.
                sure = text if paused else " ".join(text.split()[:-1])
                if sure:
                    self.engine.tell("heard", text=sure)
                    wanted = self.engine.hear(sure, spoken=True)
            quick = wanted and self._takes <= QUICK_S
            if not quick and listens >= MAX_LISTENS:
                return
            at = len(self._audio) / (RATE * 2) + (max(QUICK_AGAIN_S, 3 * self._takes) if quick else LISTEN_AGAIN_S)

    async def release(self) -> None:
        task, self._listening = self._listening, None
        if self._following is not None:
            self._following.cancel()
            self._following = None
        if task is None:
            return
        self.engine.let_go()
        # This recording's own: a new press() during the waits below starts others.
        audio, early = self._audio, self._early
        if not self.cfg.guess_first or early is None or early.quiet_s < PAUSE_S:
            await asyncio.sleep(TAIL_S)
        failed = task.exception() if task.done() and not task.cancelled() else None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        eng, pcm = self.engine, bytes(audio)
        if self._audio is audio:
            self._early, self._audio = None, bytearray()
        text = ""
        try:
            if failed is not None:
                raise failed
            eng.tell("state", state="thinking")
            text = (await early.take() if early is not None else None) or ""
            if not text and heard_speech(pcm, RATE):
                text = await self.stt.transcribe(pcm, RATE)
        except Exception as exc:
            eng.tell("notice", text=f"Could not hear you: {error_text(exc, limit=160)} You can type.")
        text = clean_transcript(text)
        if text and is_stop(text):
            eng.stop("you said stop")
        elif text:
            await eng.ask(text)  # it replaces the one that is running
            return
        eng.forget_guess()
        if not eng.busy:
            eng.tell("state", state="idle")
