"""A task whose lines come from an agent outside Freefall, a batch at a time.

`Brain.run` asks a model for lines, turn by turn. Here the agent
(agents/antigravity.py) runs its own loop and calls Freefall's tool; each call
is one `StepRun.step`. What a turn of `Brain.run` guarantees holds here too:
the safety gate, confirmations, the kill switch, the user taking over, the
repeat guard, and a `done` that is not believed when the last action changed
nothing.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Protocol

from ..redact import error_text
from .ahead import names_line

if TYPE_CHECKING:
    from ..types import Frame
    from .loop import Brain, RunResult

LET_GO_S = 2.0
MAX_LOOKS = 2
LOOK_FIRST = (
    "You wrote done together with the steps, before you could see what they led to. The screen after them is here. "
    "If the task is complete, call this tool once more with only the line done. If something is missing or wrong, "
    "send only the steps that put it right: do not repeat a step that worked."
)
OVER = "This task has ended. Stop here and do not call the tool again."


class Agent(Protocol):
    said: list[str]

    async def prompt(self, text: str, frame: Frame | None = None) -> str: ...
    async def cancel(self) -> None: ...


class StepRun:
    def __init__(self, brain: Brain, task: str):
        self.b, self.task = brain, task
        self.start = brain.clock.now()
        self.finished: asyncio.Future[RunResult] = asyncio.get_running_loop().create_future()
        self.steps = 0
        self.clean = True  # every line of the last step ran
        self.looks = 0  # how often the agent was asked to look before its done was believed
        self._lock = asyncio.Lock()
        self._acting: asyncio.Task | None = None  # whoever runs lines now: the agent's call, not the run's own task
        # Set while nobody has to be told to stop: from the start until the
        # agent is asked, and again once it was told, after the last step.
        self.let_go = asyncio.Event()
        self.let_go.set()

    def end(self, status: str, summary: str = "", error: str | None = None) -> None:
        from .loop import RunResult

        if not self.finished.done():
            self.finished.set_result(RunResult(status, summary=summary, error=error, turns=self.steps))

    async def step(self, lines: list[str], known: bool = False) -> dict:
        """Run the lines; what each did, and the screen after them. A
        ValueError is for the agent: why nothing (more) will run. `known`:
        lines Freefall had, whose `done` needs no second look."""
        async with self._lock:
            b = self.b
            await self._user_first()
            if self.finished.done():
                raise ValueError(OVER)
            self.steps += 1
            b.checking = ""
            before = len(b.confirmed)
            changes0 = getattr(b.ring, "changes", None)
            b._turn_no = self.steps
            b._done_summary = None
            b._refused_turn = b._turn_mutated = False
            b._turn_verbs, b._turn_actions, b._repeat_blocked = set(), [], []
            b._last_turn_verb = None
            b._turn_typed = b._turn_submits = False
            b._focus_at.clear()
            self.clean = False  # lines that cannot be read at all raise
            await self._raw(lines)
            did = b.confirmed[before:]
            self.clean = not b._late_failed and not b._refused_turn and not b.interrupted.is_set()
            if b.killswitch.stopped:
                self.end("stopped", b.killswitch.reason or "stopped")
                raise ValueError(OVER)
            await self._user_first()
            if self.finished.done():
                raise ValueError(OVER)
            unchanged = await b._settle()
            if b._done_summary is not None and self.clean:
                if b._blind_done and b.cfg.check_done and not known and not unchanged and self.looks < MAX_LOOKS:
                    self.looks += 1
                    b._believe.clear()
                    b.checking = b._done_summary
                    b.now_checking()
                    b.feedback.append(LOOK_FIRST)
                elif not unchanged:
                    self.end("done", b._done_summary)
                    # Stop the agent before it hears that the step worked:
                    # it would ask its model once more, only to say goodbye.
                    if not self.let_go.is_set():
                        try:
                            async with asyncio.timeout(LET_GO_S):
                                await self.let_go.wait()
                                await asyncio.sleep(0.1)
                        except TimeoutError:
                            pass
                    return {"did": did, "done": True}
                else:
                    b.feedback.append(
                        "You wrote done, but your last action changed nothing on screen, so it did not take effect. "
                        "Try another way."
                    )
            if b._done_summary is None and self.clean and b._asked():
                self.end("asked", b.said[-1])
                # Stop the agent before it hears the answer: it would ask its
                # model once more, only to repeat the question.
                if not self.let_go.is_set():
                    try:
                        async with asyncio.timeout(LET_GO_S):
                            await self.let_go.wait()
                            await asyncio.sleep(0.1)
                    except TimeoutError:
                        pass
                return {"did": did, "asked": True}
            from .loop import RunResult

            stuck = RunResult("stuck")
            if b._after_repeat(changes0, stuck):
                self.end(stuck.status, stuck.summary, stuck.error)
                raise ValueError(OVER)
            notes, b.feedback = b.feedback, []
            return {"did": did, "notes": notes, **await see(b)}

    async def lead(self, lines: list[str]) -> None:
        """The start of the request that needs no thinking, while the agent
        reads it. The agent's first step waits for it."""
        async with self._lock:
            await self._raw(lines)

    async def _raw(self, lines: list[str]) -> None:
        self._acting = asyncio.current_task()
        try:
            await self.b.raw(lines, task=self.task)
        finally:
            self._acting = None

    def close(self) -> None:
        """The run is over, however it ended: a step still at work stops too."""
        self.end("stopped", "stopped")
        if self._acting is not None:
            self._acting.cancel()

    async def _user_first(self) -> None:
        if self.b.killswitch.stopped:
            self.end("stopped", self.b.killswitch.reason or "stopped")
        elif self.b.interrupted.is_set():
            ended = await self.b._after_interrupt(self.start)
            if ended is not None:
                self.end(*ended)


async def see(b: Brain) -> dict:
    """The newest frame and the names of what is on it."""
    frame = b.ring.newest()
    table = await b.controls_for(frame) if frame is not None else None
    names = names_line(table)
    return {"names": f"On screen by name: {names}" if names else "", "frame": frame}


def sendable(reply: dict) -> dict:
    """A step's reply as JSON: the frame as base64."""
    frame = reply.pop("frame", None)
    return {**reply, "jpeg": frame.b64()} if frame is not None else reply


async def run_with_agent(b: Brain, run: StepRun, agent: Agent, earlier: str = "") -> RunResult:
    """One request, from the user's words to a result."""
    try:
        return await _run_with_agent(b, run, agent, earlier)
    finally:
        run.close()


async def _run_with_agent(b: Brain, run: StepRun, agent: Agent, earlier: str) -> RunResult:
    from ..agents.antigravity import request_text
    from .loop import RunResult

    first = await b.ring.wait_first(timeout=5.0)
    if first is None:
        return RunResult("error", error="no frames captured (is Screen Recording allowed?)")
    b.task = run.task
    b._app_at_start = b.notes_app() or ""
    if b.tasks.active() is None:
        b.tasks.add(run.task, activate=True)
    b.table = await b.controls_for(b.ring.newest() or first)
    done_so_far = ""
    known = b._recall()
    if known is None and (lead := b._lead_in()) is not None and not lead.rest:
        known = [*lead.lines, 'done "finished"']
    if known is not None:
        try:
            await run.step(known, known=True)
        except ValueError:
            pass
        done_so_far = "Already tried, from memory: " + "; ".join(b.confirmed[-12:]) if not run.finished.done() else ""
    if not run.finished.done():
        await _ask(b, run, agent, request_text, "\n".join(x for x in (earlier, done_so_far) if x))
    result = await run.finished
    result.commands = len(b.timings)
    result.timings = b.timings
    b._keep_plan(result)
    b._log("run_done", status=result.status, summary=result.summary, turns=result.turns, error=result.error)
    return result


async def _ask(b: Brain, run: StepRun, agent: Agent, request_text: Any, earlier: str) -> None:
    from .loop import lead_note

    now = await see(b)
    text = request_text(run.task, now["names"], b._app_at_start, earlier)
    leading = None
    if not run.steps and (lead := b._lead_in()) is not None:
        leading = asyncio.create_task(run.lead(lead.lines))
        text += "\n" + lead_note(lead.lines)
    run.let_go.clear()
    asking = asyncio.create_task(agent.prompt(text, now["frame"]))
    stopped = asyncio.create_task(_until_stopped(b))
    believed = asyncio.create_task(b._believe.wait())
    try:
        await asyncio.wait([asking, stopped, believed, run.finished], return_when=asyncio.FIRST_COMPLETED)
        if believed.done() and b.checking:
            run.end("done", b.checking)
        elif believed.done():  # called off, and the agent had just begun to act again
            b.killswitch.trigger("stopped")
            run.end("stopped", "stopped")
        elif stopped.done():
            run.end("stopped", b.killswitch.reason or "stopped")
        elif asking.done() and not run.finished.done():
            _agent_stopped(run, asking, "".join(agent.said).strip())
    finally:
        stopped.cancel()
        believed.cancel()
        if not asking.done():
            await agent.cancel()
            asking.add_done_callback(lambda t: t.cancelled() or t.exception())
        run.let_go.set()
        await asyncio.gather(stopped, believed, *([leading] if leading else []), return_exceptions=True)


def _agent_stopped(run: StepRun, asking: asyncio.Task, said: str) -> None:
    """The agent ended its turn without a `done` line."""
    if asking.cancelled():
        return run.end("stopped", "stopped")
    if (exc := asking.exception()) is not None:
        return run.end("error", error=error_text(exc, limit=300))
    why = asking.result()
    if why == "cancelled":
        return run.end("stopped", "Antigravity stopped")
    if why == "refusal":
        return run.end("error", error="Antigravity declined this request")
    if run.steps == 0:
        # It answered or asked instead of acting: the user goes on from there.
        return run.end("asked" if said else "error", said[:500], None if said else "Antigravity did nothing")
    if run.clean:
        return run.end("done", said[:500] or "finished")
    return run.end("unverified", said[:500], "Antigravity stopped before the task was finished")


async def _until_stopped(b: Brain) -> None:
    while not b.killswitch.stopped:
        await asyncio.sleep(0.05)
