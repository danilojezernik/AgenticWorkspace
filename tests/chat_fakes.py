"""Fake chat backend for tests: it never starts the real `claude`.

Like `SdkBackend`: `send` sends and messages flow through `messages` while the "process" lives. `replies` is a list of
replies (one list per `send`); a reply element is an SDK message (comes through `messages`), an `ImageError` (thrown
by `send`, as with the real backend), another `Exception` (the process ends with it), `WAIT` (waits until
`interrupt()`/`close()`) or a callable `async (ask) -> None` (e.g. `PermissionAsk`). A reply without a `ResultMessage`
ends the process (a crash). With no prepared replies `send` answers with a short text and a result with session
"s1". `auto_turn` plays a reply without `send` (Claude Code starts a turn itself when a background task ends). The
reply `[ACCEPTED]`: a message during work that Claude Code inserts into the running work — nothing is played, the
running reply goes on. `usage` is what `context_usage` returns (an exception is thrown); `usage_waits` holds
measurements back (each waits for its own event).
"""
from __future__ import annotations

import asyncio
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolPermissionContext,
    ToolUseBlock,
)

from agenticworkspace.chat.backend import Aside, Ask, BackendConfig, BackendFactory, ImageError

WAIT = object()
ACCEPTED = object()
_END = object()


def init(session_id: str = "s1", model: str = "claude-haiku-5-5") -> SystemMessage:
    return SystemMessage(subtype="init", data={"session_id": session_id, "model": model})


def text(body: str) -> AssistantMessage:
    return AssistantMessage(content=[TextBlock(body)], model="claude-haiku-5-5")


def tool(tool_id: str, name: str, inp: dict[str, Any]) -> AssistantMessage:
    return AssistantMessage(content=[ToolUseBlock(tool_id, name, inp)], model="claude-haiku-5-5")


def result(session_id: str = "s1", **kw: Any) -> ResultMessage:
    d: dict[str, Any] = {"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False,
                         "num_turns": 1, "session_id": session_id, "terminal_reason": "completed"}
    d.update(kw)
    return ResultMessage(**d)


class PermissionAsk:
    """A reply element: the backend asks for permission (like `can_use_tool`) and remembers the decision."""

    def __init__(self, tool: str, inp: dict[str, Any], *, title: str | None = None,
                 suggestions: list | None = None) -> None:
        self.tool = tool
        self.inp = inp
        self.ctx = ToolPermissionContext(tool_use_id=f"tu-{tool}", title=title, suggestions=list(suggestions or []))
        self.outcome: Any = None

    async def __call__(self, ask: Ask) -> None:
        self.outcome = await ask(self.tool, self.inp, self.ctx)


class FakeBackend:
    def __init__(self, replies: list[list[object]] | None = None) -> None:
        self.replies: list[list[object]] = list(replies or [])
        self.received: list[str] = []
        self.images: list[list[str]] = []        # pasted images of every `turn`
        self.interrupted = False
        self.closed = False
        self.cfg: BackendConfig | None = None
        self.cfgs: list[BackendConfig] = []
        self.ask: Ask | None = None
        self.mode: str | None = None
        self.model: str | None = None
        self.asides: list[tuple[str, list[tuple[str, str]]]] = []    # side questions with their history
        self.aside_replies: list[object] = []
        self.aside_go = asyncio.Event()
        self.usage: object = None        # `context_usage`: ContextUsage, None or an exception
        self.usage_waits: list[asyncio.Event] = []    # every measurement takes the first and waits for it
        self.measures = 0
        self._stop = asyncio.Event()
        self._queue: asyncio.Queue[object] = asyncio.Queue()
        self._playing: set[asyncio.Task[None]] = set()

    def bind(self, cfg: BackendConfig, ask: Ask) -> FakeBackend:
        """A new "process": a new message queue."""
        self.cfg = cfg
        self.cfgs.append(cfg)
        self.ask = ask
        self.closed = False
        self._queue = asyncio.Queue()
        return self

    async def send(self, prompt: str, images=()) -> bool:
        self.received.append(prompt)
        self.images.append(list(images))
        reply = self.replies.pop(0) if self.replies else [init(), text("V redu."), result()]
        if reply and isinstance(reply[0], ImageError):
            raise reply[0]
        if reply == [ACCEPTED]:
            return True
        self.auto_turn(reply)
        return True

    def auto_turn(self, reply: list[object]) -> None:
        """Plays a reply through `messages` (without `send`: an automatic turn)."""
        self._stop = asyncio.Event()
        t = asyncio.ensure_future(self._play(self._queue, self._stop, reply))
        self._playing.add(t)
        t.add_done_callback(self._playing.discard)

    async def _play(self, queue: asyncio.Queue[object], stop: asyncio.Event, reply: list[object]) -> None:
        for m in reply:
            if stop.is_set():
                break
            if isinstance(m, Exception):
                queue.put_nowait(m)
                return
            if m is WAIT:
                await stop.wait()
                break
            if callable(m):
                await m(self.ask)
                continue
            queue.put_nowait(m)
        if stop.is_set():
            queue.put_nowait(result(is_error=True, subtype="error_during_execution", terminal_reason="aborted_tools"))
        elif not any(isinstance(m, ResultMessage) for m in reply):
            queue.put_nowait(_END)

    async def messages(self):
        queue = self._queue
        while True:
            m = await queue.get()
            if m is _END:
                return
            if isinstance(m, Exception):
                raise m
            yield m

    async def side_question(self, question: str, history) -> Aside:
        """A side question: `aside_replies` is a list of answers (`Aside`, an exception or `WAIT` = waits for
        `aside_go`); without them a canned answer that repeats the question."""
        self.asides.append((question, list(history)))
        reply = self.aside_replies.pop(0) if self.aside_replies else Aside(f"Ob strani: {question}")
        if reply is WAIT:
            await self.aside_go.wait()
            return Aside(f"Ob strani: {question}")
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def context_usage(self):
        self.measures += 1
        value = self.usage                # the state at the call (as with the real process)
        if self.usage_waits:
            await self.usage_waits.pop(0).wait()
        if isinstance(value, Exception):
            raise value
        return value

    async def interrupt(self) -> None:
        self.interrupted = True
        self._stop.set()

    async def set_mode(self, mode: str) -> None:
        self.mode = mode

    async def set_model(self, model: str | None) -> None:
        self.model = model

    async def close(self) -> None:
        self.closed = True
        self._stop.set()
        self._queue.put_nowait(_END)


def fake_factory(backend: FakeBackend) -> BackendFactory:
    return backend.bind
