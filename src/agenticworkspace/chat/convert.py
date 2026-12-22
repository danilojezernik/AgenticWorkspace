"""Converting Agent SDK messages into chat items.

`Converter.feed` takes one message and returns which items changed. Subagent messages (`parent_tool_use_id` is not
`None`) are ignored — except a tool result that closes an action of the main thread.

Claude Code tasks (background command, subagent, monitor) are tracked by `Converter.tasks` from the system messages
`task_started`/`task_progress`/`task_notification`/`task_updated` and `background_tasks_changed` (the full list of
running background tasks). The action that started a background task gets its status in `Item.bg`.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TaskNotificationMessage,
    TaskProgressMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from agenticworkspace.chat.model import OUTPUT_MAX, Conversation, Item
from agenticworkspace.i18n import t

# `AssistantMessage.error` → text key of the note (other: "Error: <code>").
ERROR_TEXT: dict[str, str] = {
    "authentication_failed": "chat.error.not_signed_in",
    "rate_limit": "chat.error.rate_limit",
}
# Tools the chat shows differently from an action (the session draws a question from the permission callback).
_NOT_ACTIONS = {"AskUserQuestion"}
# final task status (`task_notification` or `task_updated`) → `BgTask.status`; any other status is not final
TASK_END = {"completed": "ok", "failed": "error", "stopped": "stopped", "killed": "stopped"}
_TASK_MESSAGES = (TaskStartedMessage, TaskProgressMessage, TaskNotificationMessage, TaskUpdatedMessage)


@dataclass
class BgTask:
    """A Claude Code task: `kind` = `task_type` ("local_bash", "local_agent", "monitor_mcp" …); `background` = runs in
    the background (a foreground subagent the main turn waits for is not in the background). `status`:
    `running|ok|error|stopped`."""

    id: str
    description: str = ""
    kind: str = ""
    tool_use_id: str | None = None
    background: bool = False
    started: float = 0.0
    status: str = "running"
    ended: float | None = None
    last_tool: str = ""         # the subagent's last tool (`task_progress`)
    tool_uses: int = 0
    summary: str = ""
    inferred: bool = False      # "ok" only because it vanished from the background list: the final message corrects it


@dataclass
class Changes:
    """What changed with one message (`tasks`: the task list `Converter.tasks`)."""

    items: list[str] = field(default_factory=list)
    session_id: str | None = None
    model: str | None = None
    turn_done: bool = False
    tasks: bool = False

    def touch(self, item_id: str) -> None:
        if item_id not in self.items:
            self.items.append(item_id)


def _result_text(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text"
        )
    return str(content)


def _clip(text: str) -> str:
    return text if len(text) <= OUTPUT_MAX else text[:OUTPUT_MAX] + " " + t("chat.output.truncated")


class Converter:
    """Keeps the running text and the actions of one chat."""

    def __init__(self, conv: Conversation, clock: Callable[[], float] = time.time) -> None:
        self.conv = conv
        self.clock = clock
        self._text: Item | None = None  # the running (still open) text item
        self._turn_error = False  # an error note was already added in this reply
        self.tasks: dict[str, BgTask] = {}  # this chat's tasks in order of start (in memory only)

    def _new(self, prefix: str, kind: str, **kw) -> Item:
        return self.conv.add(Item(self.conv.new_id(prefix), kind, **kw))

    def note(self, text: str, state: str = "error") -> str:
        """Adds a note and returns its id. It does not set the reply's error flag: a session note (Claude Code missing)
        has no `ResultMessage` that would reset it, and it would silence the next reply's error."""
        return self._new("n", "note", text=text, state=state).id

    def feed(self, msg: object) -> Changes:
        ch = Changes()
        if isinstance(msg, StreamEvent):
            self._stream(msg, ch)
        elif isinstance(msg, _TASK_MESSAGES):
            self._task(msg, ch)
        elif isinstance(msg, SystemMessage):
            if msg.subtype == "background_tasks_changed":
                self._background(msg.data.get("tasks"), ch)
            elif msg.subtype == "init":
                ch.session_id = msg.data.get("session_id")
                ch.model = msg.data.get("model")
        elif isinstance(msg, AssistantMessage):
            self._assistant(msg, ch)
        elif isinstance(msg, UserMessage):
            self._user(msg, ch)
        elif isinstance(msg, ResultMessage):
            self._result(msg, ch)
        return ch

    def _stream(self, msg: StreamEvent, ch: Changes) -> None:
        if msg.parent_tool_use_id is not None:
            return
        ev = msg.event
        delta = ev.get("delta") or {}
        if ev.get("type") != "content_block_delta" or delta.get("type") != "text_delta":
            return
        if self._text is None:
            self._text = self._new("t", "text")
        self._text.text += delta.get("text", "")
        ch.touch(self._text.id)

    def _assistant(self, msg: AssistantMessage, ch: Changes) -> None:
        if msg.parent_tool_use_id is not None:
            return
        if msg.error:
            self._text = None
            if not self._turn_error:
                key = ERROR_TEXT.get(msg.error)
                ch.touch(self.note(t(key) if key else t("chat.error.with_detail", detail=msg.error)))
                self._turn_error = True
            return
        for block in msg.content:
            if isinstance(block, TextBlock):
                item = self._text or self._new("t", "text")
                item.text = block.text
                self._text = None
                ch.touch(item.id)
            elif isinstance(block, ThinkingBlock):
                if block.thinking.strip():
                    ch.touch(self._new("th", "thinking", text=block.thinking).id)
            elif isinstance(block, ToolUseBlock):
                self._text = None
                if block.name in _NOT_ACTIONS:
                    continue
                item = self.conv.add(
                    Item(block.id, "action", tool=block.name, input=dict(block.input), state="running",
                         started=self.clock())
                )
                ch.touch(item.id)
                for task in self.tasks.values():     # a task may be reported before its action
                    if task.tool_use_id == block.id:
                        self._link(task, ch)

    def _user(self, msg: UserMessage, ch: Changes) -> None:
        if not isinstance(msg.content, list):
            return
        for block in msg.content:
            if not isinstance(block, ToolResultBlock):
                continue
            item = self.conv.get(block.tool_use_id)
            if item is None or item.kind != "action":
                continue
            item.output = _clip(_result_text(block.content))
            if item.state == "denied":           # the user denied permission: the tool did not run
                ch.touch(item.id)
                continue
            item.state = "error" if block.is_error else "ok"
            item.duration_s = self.clock() - item.started
            ch.touch(item.id)

    def _result(self, msg: ResultMessage, ch: Changes) -> None:
        ch.turn_done = True
        ch.session_id = msg.session_id
        self._text = None
        if (msg.terminal_reason or "").startswith("aborted"):
            ch.touch(self.note(t("chat.note.stopped"), "info"))
        elif msg.is_error and not self._turn_error:
            detail = "; ".join(msg.errors or []) or (msg.result or "").strip() or t("chat.error.unknown")
            ch.touch(self.note(t("chat.error.with_detail", detail=detail)))
        self._end_running(ch)
        self._turn_error = False

    def _end_running(self, ch: Changes) -> None:
        for item in self.conv.items:
            if item.kind == "action" and item.state == "running":
                item.state = "error"
                item.output = item.output or t("chat.action.interrupted")
                ch.touch(item.id)

    # --- tasks (background command, subagent, monitor) -------------------------------------------------------------
    def _get_task(self, task_id: str, started: float | None = None) -> BgTask:
        task = self.tasks.get(task_id)
        if task is None:
            task = self.tasks[task_id] = BgTask(task_id, started=self.clock() if started is None else started)
        return task

    def _task(self, msg: object, ch: Changes) -> None:
        if isinstance(msg, TaskStartedMessage):
            task = self._get_task(msg.task_id)
            task.description = msg.description or task.description
            task.kind = msg.task_type or task.kind
            task.tool_use_id = msg.tool_use_id or task.tool_use_id
            task.background = task.background or bool(msg.data.get("is_backgrounded"))
        elif isinstance(msg, TaskProgressMessage):
            task = self._get_task(msg.task_id)
            task.description = msg.description or task.description
            task.last_tool = msg.last_tool_name or task.last_tool
            usage = msg.usage if isinstance(msg.usage, dict) else {}
            task.tool_uses = int(usage.get("tool_uses") or task.tool_uses)
        elif isinstance(msg, (TaskNotificationMessage, TaskUpdatedMessage)):
            status = TASK_END.get(msg.status or "")
            task = self.tasks.get(msg.task_id)
            if status is None or task is None:     # a non-final status or a task that did not start with us
                return
            if isinstance(msg, TaskNotificationMessage):
                task.summary = msg.summary or task.summary
            if task.status == "running" or task.inferred:  # the first final status wins (`killed`: the notice)
                task.ended = task.ended if task.inferred and task.ended is not None else self.clock()
                task.status = status
                task.inferred = False
        else:
            return
        ch.tasks = True
        self._link(task, ch)

    def _background(self, listed: object, ch: Changes) -> None:
        """`background_tasks_changed`: all tasks running in the background right now. A task that vanished from the list
        without a final message is finished."""
        running: set[str] = set()
        for d in listed if isinstance(listed, list) else []:
            if not isinstance(d, dict) or not isinstance(d.get("task_id"), str):
                continue
            start = d.get("start_time")         # milliseconds since 1970 (seconds if the number is small)
            if isinstance(start, (int, float)) and start > 0:
                start = start / 1000 if start > 1e11 else float(start)
            else:
                start = None
            task = self._get_task(d["task_id"], start)
            task.background = True
            task.kind = task.kind or str(d.get("task_type") or "")
            task.description = task.description or str(d.get("description") or "")
            running.add(task.id)
        for task in self.tasks.values():
            if task.background and task.status == "running" and task.id not in running:
                task.status = "ok"
                task.inferred = True
                task.ended = self.clock()
            self._link(task, ch)
        ch.tasks = True

    def _link(self, task: BgTask, ch: Changes) -> None:
        """Background task status on the action that started it."""
        item = self.conv.get(task.tool_use_id) if task.background and task.tool_use_id else None
        if item is not None and item.kind == "action" and item.bg != task.status:
            item.bg = task.status
            ch.touch(item.id)

    def end_tasks(self) -> Changes:
        """The Claude Code process ended: its tasks no longer run."""
        ch = Changes()
        for task in self.tasks.values():
            if task.status == "running":
                task.status = "stopped"
                task.ended = self.clock()
                ch.tasks = True
                self._link(task, ch)
        return ch

    def abort(self, text: str, state: str = "error") -> Changes:
        """The reply ended without a `ResultMessage` (the process died or Stop during start): running actions → error,
        note `text` (`state` "info" for Stop)."""
        ch = Changes()
        self._text = None
        self._end_running(ch)
        ch.touch(self.note(text, state))
        self._turn_error = False
        return ch
