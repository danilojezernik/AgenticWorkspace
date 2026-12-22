"""Chat sessions with Claude Code and their manager (in the NiceGUI asyncio loop).

Sessions live in the manager (like terminal ones in `terminal.manager`), so they go on when the tab or the project
changes and when the page is rebuilt. Item changes are published as `chat.changed(chat_id, items)`, a change of
`active` or `agent_state` as `session.state(session_id=chat.id)`. Import elsewhere: `from agenticworkspace.chat import
session as chats` → `chats.get()`.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import re
import secrets
import threading
import time
from collections.abc import Coroutine, Sequence
from datetime import datetime
from typing import Any, Literal

from claude_agent_sdk import (
    AssistantMessage,
    PermissionResult,
    PermissionResultAllow,
    PermissionResultDeny,
    PermissionUpdate,
    StreamEvent,
    ToolPermissionContext,
)
from claude_agent_sdk.types import PermissionRuleValue

from agenticworkspace import events, settings
from agenticworkspace.chat import backend, history, store, trust
from agenticworkspace.chat.backend import AsideError, Backend, BackendConfig, ImageError, find_cli
from agenticworkspace.chat.context import ContextUsage
from agenticworkspace.chat.convert import BgTask, Converter
from agenticworkspace.chat.model import Conversation, Item
from agenticworkspace.core import proc
from agenticworkspace.core.env import Environment
from agenticworkspace.i18n import relocalize, t
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.terminal.agents import AgentMissing

log = logging.getLogger("agenticworkspace.chat")

# text keys (translated when used)
DEFAULT_TITLE = "chat.title.new"
IMAGE_TITLE = "chat.title.image"        # title of a chat that starts with an image without text
TITLE_MAX = 40
CRASH_TEXT = "chat.note.crashed"
STOPPED = "chat.note.stopped"
# Claude Code on `--resume` of a session that does not exist (checked 2026-12-07: ResultError before the first message).
MISSING_SESSION = "No conversation found with session ID"
RESUME_LOST_TEXT = "chat.note.resume_lost"
CLEARED_TEXT = "chat.note.cleared"
EFFORT_TEXT = "chat.note.effort_changed"
UNSENT_TEXT = "chat.note.unsent"
ASIDES_MAX = 10             # this many latest side questions (/btw) Claude gets along
STOP_TIMEOUT_S = 5.0        # we wait at most this long for the backend to interrupt/close, then cancel the task
SESSION_MODES = ("default", "acceptEdits", "plan")     # picker modes; a proposal of another mode is not accepted
# "All permissions": the app allows every tool itself (`_ask`), the `claude` process stays in `default` — so the
# switch applies at once in both directions and Claude Code still enforces "deny" rules. Only the user's click in the
# chat turns it on (not a setting, not a proposal), and it is not stored: after a restart the chat asks again.
ALL_MODE = "bypassPermissions"
USER_DECISIONS = frozenset({"AskUserQuestion", "ExitPlanMode"})     # questions for the user, not permissions
MODE_SETTING = "chat.mode"      # default mode of the project's new chats
PROJECT_MODES = ("acceptEdits",)    # the mode "Always in this project" accepts as the default
# `Item.output` of a permission: how long it applies (stored value, shown from the keys chat.permission.allowed_*)
SESSION_NOTE, PROJECT_NOTE = "session", "project"
# "Always in this project" permanently writes only narrow rules (`_narrow_rule`). File tools do not: auto-edit
# covers editing, reading in the project does not ask, a path outside the project stays a session decision.
FILE_TOOLS = frozenset({"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Glob", "Grep"})
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
# "Always in this project" writes a shell command prefix only from the allow list — everything else (unknown
# commands, deleting, installing, publishing, any script, remote sources) applies only to the session. Command →
# None (the command itself, `pytest *`) or subcommands remembered with the command (`git status *`). The list has
# reading, tests, lint and the project build; flags keep the same risk as rules Claude Code proposes itself (e.g.
# `pytest --basetemp`).
_COMMANDS = frozenset({"ls", "dir", "cat", "head", "tail", "wc", "grep", "echo", "printf", "pwd", "cd", "which",
                       "where", "tree", "file", "stat", "du", "df", "diff", "cmp", "basename", "dirname", "realpath",
                       "cut", "tr", "nl", "column", "jq", "pytest", "mypy", "pyright", "black", "isort", "flake8",
                       "pylint", "eslint", "prettier", "tsc", "vitest", "jest"})
_JS_SUBS = frozenset({"test", "ls", "list", "outdated", "view", "why", "explain"})
_CONTAINER_SUBS = frozenset({"ps", "images", "logs", "inspect", "version", "info", "stats", "top", "history", "port"})
_ALLOWED: dict[str, frozenset[str] | None] = {
    **dict.fromkeys(_COMMANDS),
    "git": frozenset({"status", "diff", "log", "show", "add", "commit", "blame", "ls-files", "rev-parse", "describe",
                      "ls-tree", "cat-file", "show-ref", "merge-base"}),
    **dict.fromkeys(("npm", "pnpm", "yarn", "bun"), _JS_SUBS),
    **dict.fromkeys(("pip", "pip3"), frozenset({"list", "show", "freeze", "check"})),
    "ruff": frozenset({"check", "format", "version"}),
    "cargo": frozenset({"build", "check", "test", "clippy", "fmt", "doc", "tree", "bench"}),
    "go": frozenset({"build", "test", "vet", "fmt", "list", "version", "doc"}),
    "dotnet": frozenset({"build", "test", "format", "list"}),
    **dict.fromkeys(("docker", "podman"), _CONTAINER_SUBS),
    "kubectl": frozenset({"get", "describe", "logs", "top", "version", "explain", "api-resources", "api-versions"}),
    "helm": frozenset({"list", "status", "get", "show", "template", "lint", "version", "search", "history"}),
    "terraform": frozenset({"plan", "validate", "fmt", "show", "output", "version", "providers", "graph"}),
    "mvn": frozenset({"compile", "test", "verify", "package", "validate"}),
    **dict.fromkeys(("gradle", "gradlew"), frozenset({"build", "test", "check", "assemble", "tasks", "dependencies"})),
    "flutter": frozenset({"test", "analyze", "doctor"}),
    "dart": frozenset({"test", "analyze", "format"}),
    "winget": frozenset({"list", "search", "show"}),
}
# interpreters: only with a script in the project (a relative path with a known extension) or — Python — with a
# module from the allow list; not on their own, not with code or a command on the command line (`-c`, `/c`, `eval`,
# `<<<`)
_INTERPRETERS = frozenset({"python", "python3", "py", "node", "bash", "sh", "zsh", "pwsh", "powershell", "ruby", "perl",
                           "php", "lua"})
_PYTHONS = frozenset({"python", "python3", "py"})
_PY_MODULES = frozenset({"pytest", "ruff", "mypy", "unittest", "black", "isort", "flake8", "pylint", "pyright"})
_SCRIPT = re.compile(r"[^:]*\.(py|pyw|js|mjs|cjs|sh|bash|zsh|ps1|rb|pl|php|lua)", re.IGNORECASE)
# a command word (command, subcommand, module, script): no flag, quotes, wildcards, redirections or expressions
_WORD = re.compile(r"[\w.+:/-]+")
# Bash: loops, conditions, subshells — "Always" writes no rule for them
_SH_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done", "case", "esac",
                          "select", "function", "!", "[[", "{", "}"})
# PowerShell: Claude Code normalizes aliases to cmdlets; the prefix is written with the cmdlet
_PS_ALIASES = {"ls": "Get-ChildItem", "dir": "Get-ChildItem", "gci": "Get-ChildItem", "cat": "Get-Content",
               "gc": "Get-Content", "type": "Get-Content", "sls": "Select-String", "select": "Select-Object",
               "sort": "Sort-Object", "measure": "Measure-Object", "where": "Where-Object", "?": "Where-Object",
               "foreach": "ForEach-Object", "%": "ForEach-Object", "echo": "Write-Output", "write": "Write-Output",
               "pwd": "Get-Location", "gl": "Get-Location", "ft": "Format-Table", "fl": "Format-List",
               "cd": "Set-Location", "sl": "Set-Location", "chdir": "Set-Location", "gi": "Get-Item",
               "gp": "Get-ItemProperty", "gm": "Get-Member", "group": "Group-Object", "compare": "Compare-Object",
               "diff": "Compare-Object", "ps": "Get-Process", "gps": "Get-Process", "gcm": "Get-Command",
               "ni": "New-Item",  # sl-ok: PowerShell alias
               "mi": "Move-Item", "cpi": "Copy-Item", "ri": "Remove-Item", "rni": "Rename-Item",
               "si": "Set-Item", "ac": "Add-Content", "spps": "Stop-Process", "iwr": "Invoke-WebRequest",
               "irm": "Invoke-RestMethod", "curl": "Invoke-WebRequest", "wget": "Invoke-WebRequest"}
# cmdlets that only read or format output (a verb or the full name); others (Set-, Remove-, New-, Out-File …) do
# not, nor ForEach-Object/Where-Object (`-MemberName Delete`, a script block in a variable)
_PS_SAFE_VERBS = frozenset({"get", "select", "sort", "measure", "compare", "test", "resolve", "find", "search",
                            "group", "convertto", "convertfrom", "join", "split"})
_PS_SAFE_CMDLETS = frozenset({"format-table", "format-list", "format-wide", "format-custom", "out-string",
                              "out-null", "out-host", "write-output", "write-host", "set-location", "push-location",
                              "pop-location"})
_CMDLET = re.compile(r"[A-Za-z]+-[A-Za-z]+")
_ASSIGNMENT = re.compile(r"\$[\w:]+\s*[+\-*/]?=")      # `$n = …`: PowerShell variable; the right side may be a command
_PS_LITERAL = re.compile(r"-?\d[\d.]*|'[^']*'|\$[\w:]+")     # right side without a command: number, string, variable

Choice = Literal["allow", "session", "project", "deny"]
AgentState = Literal["waiting", "finished"]
# reply outcome: finished with a result (or a note) · not sent (Stop/close before start) · the process crashed or
# ended without a result · the session to resume is gone (`MISSING_SESSION`)
Outcome = Literal["done", "unsent", "failed", "resume_lost"]

_TASKS: set[asyncio.Task[Any]] = set()    # references to tasks: the garbage collector could otherwise collect them


def _spawn(coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
    task = asyncio.get_running_loop().create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


def _turn_activity(msg: object) -> bool:
    """A main-turn message (text, tool), not a background agent's progress or a system notice."""
    return isinstance(msg, (StreamEvent, AssistantMessage)) and msg.parent_tool_use_id is None


def _title(text: str) -> str:
    """Title from the first line of the first message (at most `TITLE_MAX` characters + "…")."""
    line = next((v.strip() for v in text.splitlines() if v.strip()), "")
    return line if len(line) <= TITLE_MAX else line[:TITLE_MAX] + "…"


class ChatSession:
    """One chat: model, converter, backend (created on the first `send` or after a crash) and pending decisions."""

    def __init__(self, project_id: int, cwd: str, env: Environment, *, title: str | None = None,
                 record_id: int | None = None, conv: Conversation | None = None, session_id: str | None = None,
                 mode: str = "default", model: str | None = None, effort: str | None = None) -> None:
        self.id = secrets.token_hex(6)
        self.project_id = project_id
        self.cwd = cwd
        self.env = env
        self.title = t(DEFAULT_TITLE) if title is None else title
        self.record_id = record_id
        self.conv = conv if conv is not None else Conversation()
        self.session_id = session_id
        self.mode = mode
        self.model = model
        self.effort = effort
        self.agent_state: AgentState | None = None
        # the reply finished cleanly and it is the user's turn — also after viewing, until they start typing, send or
        # start a new context ("Your turn" above the input, "waiting for you" on the tab and in the Projects view)
        self.your_turn = False
        self.turn_started = 0.0     # start of the running reply (`time.time()`; the clock above the input)
        self.context: ContextUsage | None = None    # context usage after the last reply (the label next to the input)
        self.trusted = False        # last `claude` start: folder trusted (the project settings load)
        self._converter = Converter(self.conv)
        self._backend: Backend | None = None
        self._backend_effort: str | None = None     # the effort the backend process runs with
        self._reader: asyncio.Task[Any] | None = None   # reads every process message (`_read`) while it lives
        self._measuring: asyncio.Task[Any] | None = None  # context measurement (`_measure`)
        self._outcome: tuple[Backend, asyncio.Future[Outcome]] | None = None    # outcome of the running reply
        self._task: asyncio.Task[Any] | None = None
        self._running = False
        self._closing = False
        self._stopped = False       # Stop in this reply: an end without a result is not a crash
        self._pending: dict[str, tuple[asyncio.Future[PermissionResult], ToolPermissionContext]] = {}
        self._trust: tuple[asyncio.Future[bool | None], Item] | None = None     # the pending trust question
        self._busy = False          # the process is in a turn (a main-turn message after the last result)
        self._delivered = False     # running reply: Claude Code got the message (from now on it accepts more messages)
        self._starting = asyncio.Lock()     # backend start (a message and a side question at once: one process)
        self._resume_pending = False    # the backend started with `resume`, and Claude Code has not sent anything yet
        self._asking = False        # a side question waits for its answer
        self._asides: list[tuple[str, str]] = []    # side questions and answers of this session (until /clear)
        self._save_lock: asyncio.Lock | None = None

    @property
    def cli_mode(self) -> str:
        """The mode for Claude Code and for storage: "All permissions" is only the app's, there it is `default`."""
        return "default" if self.mode == ALL_MODE else self.mode

    @property
    def waiting_trust(self) -> bool:
        """The question "Do you trust this folder?" waits for the user."""
        return self._trust is not None and not self._trust[0].done()

    @property
    def active(self) -> bool:
        """A reply is running (from `send` to the end of the reply and its storage)."""
        return self._running

    @property
    def waiting_user(self) -> bool:
        """"Waiting for you": a decision (permission, question, trust) or a finished reply the user has not answered
        yet."""
        return self.agent_state == "waiting" or self.your_turn

    @property
    def accepts(self) -> bool:
        """A message can go now: the chat is idle, or Claude Code is working and already got the reply's message (a new
        one is inserted into the running work). Not while the process starts or during the trust question, not after
        Stop and not when the reply's process is gone (the end of the reply is not stored yet)."""
        if self._closing:
            return False
        return not self._running or (self._delivered and self._backend is not None and not self._stopped)

    @property
    def tasks(self) -> list[BgTask]:
        """Claude Code tasks in this chat (background commands, subagents, monitors), in order of start."""
        return list(self._converter.tasks.values())

    # --- publishing ------------------------------------------------------------------------------------------------

    def _changed(self, ids: list[str], tasks: bool = False) -> None:
        """The items `ids` changed (`tasks`: also the task list, maybe without an item)."""
        if ids or tasks:
            events.publish("chat.changed", chat_id=self.id, items=list(ids))

    def _state_changed(self) -> None:
        events.publish("session.state", session_id=self.id)

    def _set_agent(self, state: AgentState | None) -> None:
        if state != self.agent_state:
            self.agent_state = state
            self._state_changed()

    def _attention(self, kind: AgentState, detail: str = "") -> None:
        """The agent waits for the user (`detail`: permission, question, trust) or finished a reply: a Windows
        notification when the window is not in front (`ui.workspace.attention`)."""
        events.publish("agent.attention", project_id=self.project_id, session_id=self.id, kind=kind,
                       title=self.title, detail=detail)

    def mark_seen(self) -> None:
        """The user sees the tab: "finished" is no longer unseen (but it stays their turn)."""
        if self.agent_state == "finished":
            self._set_agent(None)

    def dismiss_turn(self) -> None:
        """The user started typing: "Your turn" goes off until the end of the next reply."""
        if self.your_turn:
            self.your_turn = False
            self._state_changed()

    # --- sending ---------------------------------------------------------------------------------------------------

    async def send(self, text: str, images: Sequence[str] = ()) -> None:
        """Adds a user message (with optional pasted images, `input["images"]`) and runs the reply in the background;
        during a reply Claude Code inserts it into the running work (`_send_during`). No text and no images, or the
        message cannot go (`accepts`) → nothing."""
        images = [str(p) for p in images]
        if not (text.strip() or images) or not self.accepts:
            return
        if self._running:
            await self._send_during(text, images)
            return
        if not any(i.kind == "user" for i in self.conv.items):
            self.title = _title(text) or t(IMAGE_TITLE)
        item = self.conv.add(Item(self.conv.new_id("u"), "user", text=text, input={"images": images} if images else {},
                                  at=datetime.now().strftime("%H:%M")))
        self._running = True
        self._delivered = False
        self._stopped = False
        self.agent_state = None
        self.your_turn = False
        self.turn_started = time.time()
        self._changed([item.id])
        self._state_changed()
        await self._save()
        if self._closing:               # closed while writing: the reply (the `claude` process) would stay an orphan
            self._running = False
            return
        self._task = _spawn(self._run(text, images))
        await self._remember(text, len(images))

    async def _send_during(self, text: str, images: list[str]) -> None:
        """A message during a reply: Claude Code inserts it into the running work (at the next step) and does not return
        it in the stream, so the chat shows it itself, labelled "during work". If it comes after the work ended, Claude
        Code starts a new turn (`_begin_auto`)."""
        b = self._backend
        if b is None:                   # `accepts` rules it out; still, the message must not vanish
            self._changed([self._converter.note(t(UNSENT_TEXT))])
            return
        data: dict[str, Any] = {"images": images} if images else {}
        item = self.conv.add(Item(self.conv.new_id("u"), "user", text=text, input={**data, "mid_turn": True},
                                  at=datetime.now().strftime("%H:%M")))
        self._changed([item.id])
        try:
            if not await b.send(text, images):
                self._changed([self._converter.note(t(UNSENT_TEXT))])
        except ImageError as exc:
            self._changed([self._converter.note(str(exc))])
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — writing failed (the process just ended): we show it in the chat
            log.warning("Chat %s: the message sent during work could not be delivered.", self.id, exc_info=True)
            self._changed([self._converter.note(t(UNSENT_TEXT))])
        await self._save()
        await self._remember(text, len(images))

    async def _remember(self, text: str, images: int) -> None:
        """The message goes to the project's prompt history; an error does not stop sending."""
        try:
            await asyncio.to_thread(history.add, self.project_id, text, images=images,
                                    chat_record_id=self.record_id)
        except Exception:  # noqa: BLE001 — history is auxiliary, the chat goes on
            log.warning("Chat %s: writing the prompt history failed.", self.id, exc_info=True)
            return
        events.publish("chat.history", project_id=self.project_id)

    async def _run(self, text: str, images: Sequence[str] = ()) -> None:
        try:
            outcome = await self._turn(text, images)
            if outcome == "resume_lost" and not self._stopped and not self._closing:
                # The Claude Code session is gone (deleted, another device): once more in a new session, with a note.
                await self._drop_backend()
                self.session_id = None
                self._changed([self._converter.note(t(RESUME_LOST_TEXT), "info")])
                outcome = await self._turn(text, images)
        except asyncio.CancelledError:
            self._running = False
            raise
        await self._finish(outcome)

    async def _turn(self, text: str, images: Sequence[str] = ()) -> Outcome:
        """Sends a message and waits for the reply's outcome; `_read` reads the reply's messages."""
        resumed = False
        try:
            if self._backend is not None and self._backend_effort != self.effort:
                # effort applies from process start: a new process resumes the same session, but "in this session" rules
                # stay in the old one — the user should know why Claude asks again
                await self._drop_backend()
                if self.session_id is not None:
                    self._changed([self._converter.note(t(EFFORT_TEXT), "info")])
            started = await self._ensure_backend(turn=True)
            if started is None:                         # Stop/close before `claude` starts
                return "unsent"
            b, resumed = started
            fut: asyncio.Future[Outcome] = asyncio.get_running_loop().create_future()
            self._outcome = (b, fut)
            if not await b.send(text, images):
                return "unsent"
            self._delivered = True
            self._state_changed()           # input: from now on a message during work may go too
        except (AgentMissing, ImageError) as exc:
            self._changed([self._converter.note(str(exc))])
            return "done"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — process start or writing failed: we show it in the chat
            if resumed and MISSING_SESSION in str(exc):
                return "resume_lost"
            if not self._closing:
                log.warning("Chat %s: the message could not be sent.", self.id, exc_info=True)
            return "failed"
        return await fut

    async def _ensure_backend(self, *, turn: bool) -> tuple[Backend, bool] | None:
        """The chat's backend (`resumed`: a new process resumes the session); created by the first message, a side
        question or the first one after a crash — a single one even when used at once. None = Stop (`turn`) or close
        before `claude` starts."""
        async with self._starting:
            if self._backend is not None:
                return self._backend, self._resume_pending
            if (turn and self._stopped) or self._closing:   # Stop while the start was waiting (e.g. for trust)
                return None
            cli = find_cli(self.env, proc.get_runner())
            trusted = await self._trusted()
            if trusted is None or (turn and self._stopped) or self._closing:
                return None
            self.trusted = trusted
            cfg = BackendConfig(self.cwd, cli, resume=self.session_id, mode=self.cli_mode, model=self.model,
                                trusted=trusted, effort=self.effort)
            self._resume_pending = cfg.resume is not None
            self._backend = backend.factory()(cfg, self._ask)
            self._backend_effort = self.effort
            self._reader = _spawn(self._read(self._backend, self._resume_pending))
            return self._backend, self._resume_pending

    # --- side question (/btw) --------------------------------------------------------------------------------------

    @property
    def asking(self) -> bool:
        """A side question waits for its answer."""
        return self._asking

    def aside_problem(self, question: str) -> str | None:
        """Why a side question cannot go now (text for the user); None = it can."""
        if not question.strip():
            return t("chat.aside.empty_question")
        if not any(i.kind == "user" for i in self.conv.items):
            return t("chat.aside.empty_chat")
        if self._asking:
            return t("chat.aside.busy")
        if self._closing:
            return t("chat.aside.closed")
        if self._running and not self.accepts:
            return t("chat.aside.starting")
        return None

    async def side_question(self, question: str) -> str:
        """`/btw`: Claude answers on the side — from the chat, without tools, even during work; it goes neither into the
        chat nor the session. Earlier side questions (up to `ASIDES_MAX`, until /clear) go along. Without a process it
        starts one (resuming the session) but sends no message. AsideError = no answer (text for the user)."""
        question = question.strip()
        problem = self.aside_problem(question)
        if problem:
            raise AsideError(problem)
        self._asking = True
        try:
            await self._remember(f"/btw {question}", 0)
            started = await self._ensure_backend(turn=False)
            if started is None:
                raise AsideError(t("chat.aside.not_started"))
            answer = await started[0].side_question(question, list(self._asides))
        except (AsideError, AgentMissing) as exc:
            raise AsideError(str(exc)) from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Chat %s: the side question failed.", self.id, exc_info=True)
            raise AsideError(t("chat.aside.failed")) from exc
        finally:
            self._asking = False
        if answer.synthetic or not answer.text.strip():
            raise AsideError(t("chat.aside.no_answer"))
        self._asides = [*self._asides, (question, answer.text)][-ASIDES_MAX:]
        return answer.text

    async def _read(self, b: Backend, resumed: bool) -> None:
        """Reads every process message while it lives — also between replies. When a background task ends, Claude Code
        starts a turn itself; it runs as a reply (`_begin_auto`): it is visible, Stop and permissions work, and the next
        message does not get its result."""
        received = False
        outcome: Outcome = "failed"
        try:
            async for msg in b.messages():
                received = True
                if self._backend is b:
                    self._resume_pending = False    # the session resumed: a later crash is not "session gone"
                if _turn_activity(msg):
                    self._busy = True
                    if not self._running and not self._closing and self._backend is b:
                        self._begin_auto(b)
                ch = self._converter.feed(msg)
                if ch.session_id and ch.session_id != self.session_id:
                    self.session_id = ch.session_id
                    self._save_later()          # a crash during the first reply does not lose the session (resume)
                self._changed(ch.items, ch.tasks)
                if ch.turn_done:
                    self._busy = False
                    self._turn_over(b, "done")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — we show a process crash in the chat
            if resumed and not received and MISSING_SESSION in str(exc):
                outcome = "resume_lost"
            elif not self._closing and self._backend is b:
                log.warning("Chat %s: Claude Code stopped.", self.id, exc_info=True)
        if self._backend is not b:      # closed or replaced: nothing more to do for this process
            return
        # The process is gone: a reply without a result crashed (or the session is gone); the next message starts one.
        self._turn_over(b, outcome)
        await self._drop_backend()

    def _turn_over(self, b: Backend, outcome: Outcome) -> None:
        if self._outcome is not None and self._outcome[0] is b and not self._outcome[1].done():
            self._outcome[1].set_result(outcome)

    def _begin_auto(self, b: Backend) -> None:
        """Claude Code started a turn itself (a background agent or command ended): it runs as a reply until the
        result."""
        fut: asyncio.Future[Outcome] = asyncio.get_running_loop().create_future()
        self._outcome = (b, fut)
        self._running = True
        self._delivered = True
        self._stopped = False
        self.turn_started = time.time()
        self.agent_state = "waiting" if self._pending else None
        self.your_turn = False
        self._state_changed()
        self._task = _spawn(self._await_auto(fut))

    async def _await_auto(self, fut: asyncio.Future[Outcome]) -> None:
        try:
            outcome = await fut
        except asyncio.CancelledError:
            self._running = False
            raise
        await self._finish(outcome)

    async def _finish(self, outcome: Outcome) -> None:
        """End of a reply (sent or automatic): a note on a crash or Stop before start, storage, "finished"."""
        self._outcome = None            # an unread outcome (the message was not sent) does not wait any more either
        if outcome != "done" and not self._closing:
            if self._stopped:           # Stop while `claude` starts: the message was not sent
                self._changed(self._converter.abort(t(STOPPED), "info").items)
            else:
                self._changed(self._converter.abort(t(CRASH_TEXT)).items)
                await self._drop_backend()
        if outcome != "done" or self._closing or self._stopped:
            # The result comes only after all decisions of the turn: a decision pending after a clean end is of the next
            # turn or a background agent and stays — except after Stop.
            self._deny_all(t(STOPPED))
        # nobody reviews a closed chat; a background agent's decision that stays still waits for you
        self.agent_state = None if self._closing else "waiting" if self._pending else "finished"
        if not self._closing:
            await self._save()
        self._running = False
        self._delivered = False
        # an automatic turn started while this reply was finishing: it goes on, it is nobody's turn
        auto = self._busy and self._backend is not None and not self._closing
        # it is the user's turn only after a clean end (not after a crash, Stop or with a decision still pending)
        self.your_turn = outcome == "done" and not (self._closing or self._stopped or self._pending or auto)
        notify = self.your_turn         # publishing the state may clear it at once (a tab with a draft in the input)
        self._state_changed()
        if outcome == "done" and not self._closing and not auto:   # an automatic turn measures at its own end
            self._measure_later()
        if auto:
            self._begin_auto(self._backend)
        elif notify:
            self._attention("finished")

    def _measure_later(self) -> None:
        """Measures the context in the background (the end of the reply does not wait); a newer measurement replaces an
        older one."""
        b = self._backend
        if b is None or self._closing:
            return
        self._cancel_measure()
        self._measuring = _spawn(self._measure(b))

    def _cancel_measure(self) -> None:
        """The running measurement no longer applies (a newer one, a replaced or closed process): it does not wait out
        its timeout on a closing process."""
        if self._measuring is not None and not self._measuring.done():
            self._measuring.cancel()
        self._measuring = None

    async def _measure(self, b: Backend) -> None:
        try:
            usage = await b.context_usage()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — the label is only a help (an older Claude Code does not know it); the chat goes on
            log.debug("Chat %s: the context usage could not be read.", self.id, exc_info=True)
            return
        if usage is None or usage == self.context or self._backend is not b or self._closing:
            return
        self.context = usage
        self._state_changed()

    async def _drop_backend(self) -> None:
        self._cancel_measure()
        b, self._backend = self._backend, None
        self._busy = False
        self._delivered = False         # the reply's process is gone: a message during work cannot go
        if b is not None:
            ch = self._converter.end_tasks()      # background tasks die with the process
            self._changed(ch.items, ch.tasks)
            self._turn_over(b, "failed")    # a reply waiting for this process (close) ends
            try:
                await asyncio.wait_for(b.close(), STOP_TIMEOUT_S)
            except Exception:  # noqa: BLE001
                log.warning("Chat %s: the backend could not be closed.", self.id, exc_info=True)

    # --- folder trust ----------------------------------------------------------------------------------------------

    async def _trusted(self) -> bool | None:
        """Whether Claude Code should load the project settings (chat.trust). An untrusted folder: the item "Do you
        trust this folder?" waits for the user; "Don't trust" applies to this chat. `None` = Stop/close during the
        question."""
        if await asyncio.to_thread(trust.trusted, self.project_id, self.cwd):
            return True
        if any(i.kind == "trust" and i.state == "untrusted" for i in self.conv.items):
            return False
        item = self.conv.add(Item(self.conv.new_id("z"), "trust", text=self.cwd, state="pending"))
        fut: asyncio.Future[bool | None] = asyncio.get_running_loop().create_future()
        self._trust = (fut, item)
        self._changed([item.id])
        self._set_agent("waiting")
        self._attention("waiting", "trust")
        try:
            return await fut
        finally:
            self._trust = None
            if not self._pending and self.agent_state == "waiting":
                self._set_agent(None)

    def answer_trust(self, item_id: str, ok: bool) -> None:
        if self._trust is None or self._trust[1].id != item_id or self._trust[0].done():
            return
        fut, item = self._trust
        item.state = "trusted" if ok else "untrusted"
        if ok:
            try:
                trust.remember(self.project_id)
            except Exception:  # noqa: BLE001 — applies at least to this chat
                log.warning("Chat %s: the folder trust could not be saved.", self.id, exc_info=True)
        fut.set_result(ok)
        self._changed([item.id])
        self._save_later()

    # --- permissions and questions ---------------------------------------------------------------------------------

    async def _ask(self, tool: str, inp: dict[str, Any], ctx: ToolPermissionContext) -> PermissionResult:
        """The `can_use_tool` callback: an item in the chat waits for the user's decision (with "All permissions" only
        `USER_DECISIONS`, everything else is allowed at once)."""
        if self._closing:
            return PermissionResultDeny(message=t(STOPPED), interrupt=True)
        if self.mode == ALL_MODE and tool not in USER_DECISIONS:
            if self._stopped and self._running:     # after Stop, before the interrupt takes effect: nothing runs
                return PermissionResultDeny(message=t(STOPPED), interrupt=True)
            return PermissionResultAllow()
        # A request may come without a running reply: a background agent (main turn idle, the input stays free) or
        # before the automatic turn's messages that `_read` has not handled yet (`_begin_auto` then keeps "waiting").
        question = tool == "AskUserQuestion"
        item = self.conv.add(Item(self.conv.new_id("q" if question else "p"),
                                  "question" if question else "permission", tool=tool, input=dict(inp),
                                  text="" if question else (ctx.title or ""), state="pending"))
        fut: asyncio.Future[PermissionResult] = asyncio.get_running_loop().create_future()
        self._pending[item.id] = (fut, ctx)
        self._changed([item.id])
        self._set_agent("waiting")
        self._attention("waiting", "question" if question else "permission")
        try:
            return await fut
        except asyncio.CancelledError:
            if item.state == "pending":
                item.state = "denied"
                self._changed([item.id])
            raise
        finally:
            self._pending.pop(item.id, None)
            if not self._pending and self.agent_state == "waiting":
                self._set_agent(None)

    def _decide(self, item_id: str, kind: str) -> tuple[asyncio.Future[PermissionResult], Item,
                                                         ToolPermissionContext] | None:
        entry = self._pending.get(item_id)
        item = self.conv.get(item_id)
        if entry is None or item is None or item.kind != kind or entry[0].done():
            return None
        return entry[0], item, entry[1]

    def answer_permission(self, item_id: str, choice: Choice, reason: str = "") -> None:
        found = self._decide(item_id, "permission")
        if found is None:
            return
        fut, item, ctx = found
        changed = [item.id, *self._action_decided(ctx, denied=choice == "deny")]
        result: PermissionResult
        updates: list[PermissionUpdate] = []
        if choice == "allow":
            result, item.state = PermissionResultAllow(), "allowed"
        elif choice in ("session", "project"):
            updates, kept = self._session_updates(ctx.suggestions), False
            if choice == "project":
                updates, kept = self._project_updates(updates, item.tool)
            result, item.state = PermissionResultAllow(updated_permissions=updates or None), "allowed"
            item.output = PROJECT_NOTE if kept else SESSION_NOTE    # nothing remembered → the card makes no promise
        else:
            denial = reason.strip() or t("chat.permission.denied_by_user")
            result, item.state = PermissionResultDeny(message=denial), "denied"
            item.output = reason.strip()
        fut.set_result(result)
        if updates:
            changed += self._allow_covered(item, updates)
        self._changed(changed)
        self._save_later()

    def _action_decided(self, ctx: ToolPermissionContext, *, denied: bool) -> list[str]:
        """The line of a tool that waited for a decision: denied, or the duration from the decision on (without the
        wait)."""
        action = self.conv.get(ctx.tool_use_id) if ctx.tool_use_id else None
        if action is None or action.kind != "action" or action.state != "running":
            return []
        if denied:
            action.state = "denied"                  # not an error: the tool result only confirms it
        else:
            action.started = self._converter.clock()
        return [action.id]

    def _allow_covered(self, item: Item, updates: list[PermissionUpdate]) -> list[str]:
        """Other pending permissions of the same tool that the rules just allowed cover (e.g. several pages of the same
        domain Claude opened at once): Claude Code would allow them itself on later requests, but concurrent ones were
        already waiting before the decision. Only when the "allow" rule is the only reason for the question
        (`_covered`); not shell commands (a suggestion may cover only part of a compound command or a redirection). The
        note "in this project" only if the rule was really written permanently."""
        kept = {_update_key(u) for u in updates if u.destination == "localSettings"}
        changed: list[str] = []
        for other, fut, ctx in self._covered_waiting(item, {_update_key(u) for u in updates}):
            keys = {_update_key(u) for u in ctx.suggestions}
            other.state, other.output = "allowed", PROJECT_NOTE if keys <= kept else SESSION_NOTE
            fut.set_result(PermissionResultAllow())
            changed += [other.id, *self._action_decided(ctx, denied=False)]
        return changed

    def _covered_waiting(self, item: Item, given: set[tuple[object, ...]]) -> list[
            tuple[Item, asyncio.Future[PermissionResult], ToolPermissionContext]]:
        """Other pending permission cards of the same tool covered by the suggestions `given` (`_covered`)."""
        out = []
        for other_id, (fut, ctx) in list(self._pending.items()):
            other = self.conv.get(other_id)
            if other_id != item.id and not fut.done() and other is not None and other.kind == "permission" \
                    and other.tool == item.tool and _covered(ctx, other.tool, given):
                out.append((other, fut, ctx))
        return out

    def also_allows(self, item_id: str) -> int:
        """How many other pending cards "Allow in this session" or "Always in this project" on the card `item_id` would
        allow at once (`_allow_covered`); the card says so in advance. Both choices send the same "allow" suggestions
        (`_update_key` ignores the target), so the number is the same for both."""
        found = self._decide(item_id, "permission")
        if found is None:
            return 0
        _fut, item, ctx = found
        return len(self._covered_waiting(item, {_update_key(u) for u in ctx.suggestions}))

    def _session_updates(self, suggestions: list[PermissionUpdate]) -> list[PermissionUpdate]:
        """CLI suggestions for "Allow in this session": each only for the session (the CLI often suggests a permanent
        rule in the project settings); `setMode` only to a picker mode, and it shows in the chat's mode (picker,
        storage) — except with "All permissions", which only the user turns off."""
        out = []
        for u in suggestions:
            if u.type == "setMode":
                if u.mode not in SESSION_MODES:
                    continue
                if self.mode not in (u.mode, ALL_MODE):
                    self.mode = u.mode
                    self._state_changed()
            out.append(dataclasses.replace(u, destination="session"))
        return out

    def _keep_rules(self, u: PermissionUpdate, tool: str) -> list[PermissionRuleValue]:
        """The "allow" rules "Always in this project" writes permanently: only in a trusted folder (otherwise Claude
        Code does not load them on the next start) and only narrow ones (`_narrow_rule`); one broad rule → nothing. An
        exact shell command (the CLI suggests it for PowerShell and compound commands; also with a pattern, e.g.
        `Get-ChildItem *.py | …`) would cover only the very same command, so the prefix of every part is written
        (`shell_rules`) — Claude Code checks every part of a compound command separately. A prefix rule (`:*`, ` *` at
        the end) goes through `_narrow_rule`."""
        if not (self.trusted and u.type == "addRules" and u.behavior == "allow" and u.rules):
            return []
        out: list[PermissionRuleValue] = []
        for r in u.rules:
            content = (r.rule_content or "").strip()
            if r.tool_name == tool and tool in SHELL_TOOLS and content and not content.endswith((":*", " *")):
                out += [PermissionRuleValue(tool, f"{p} *") for p in shell_rules(content, tool).prefixes]
            elif _narrow_rule(r, tool):
                out.append(r)
            else:
                return []
        unique = {(r.tool_name, r.rule_content): r for r in out if _narrow_rule(r, tool)}
        return list(unique.values())

    def _project_updates(self, updates: list[PermissionUpdate], tool: str) -> tuple[list[PermissionUpdate], bool]:
        """"Always in this project" (suggestions already limited to the session): Claude Code writes narrow "allow"
        rules to the project's `.claude/settings.local.json` (personal settings); auto-edit becomes the default mode of
        the project's new chats (`chat.mode`). Everything else (e.g. access to a folder outside the project, the exact
        command the prefixes come from) applies only to the session. Also returns whether anything was remembered."""
        out, kept = [], False
        for u in updates:
            keep = self._keep_rules(u, tool)
            if keep and keep == list(u.rules or ()):
                u, kept = dataclasses.replace(u, destination="localSettings"), True
            elif keep:
                out.append(u)
                u, kept = PermissionUpdate(type="addRules", destination="localSettings", behavior="allow",
                                           rules=keep), True
            elif u.type == "setMode" and u.mode in PROJECT_MODES:
                try:
                    settings.set(MODE_SETTING, u.mode, project_id=self.project_id)
                    kept = True
                except Exception:  # noqa: BLE001 — applies at least to this chat
                    log.warning("Chat %s: the project mode could not be saved.", self.id, exc_info=True)
            out.append(u)
        return out, kept

    def project_remember(self, item_id: str) -> tuple[list[str], str | None]:
        """What "Always in this project" would remember for a pending permission: rules (e.g. `Bash(npm test:*)`) and
        the mode of new chats. None of it → no button (only "Allow in this session" stays)."""
        entry = self._pending.get(item_id)
        item = self.conv.get(item_id)
        if entry is None or item is None or entry[0].done():
            return [], None
        rules, mode = [], None
        for u in entry[1].suggestions:
            if keep := self._keep_rules(u, item.tool):
                rules += [f"{r.tool_name}({r.rule_content})" if r.rule_content else r.tool_name for r in keep]
            elif u.type == "setMode" and u.mode in PROJECT_MODES:
                mode = u.mode
        return rules, mode

    def answer_question(self, item_id: str, answers: dict[str, str]) -> None:
        found = self._decide(item_id, "question")
        if found is None:
            return
        fut, item, _ctx = found
        original = {k: v for k, v in item.input.items() if k != "answers"}
        item.input = {**original, "answers": dict(answers)}
        item.state = "answered"
        fut.set_result(PermissionResultAllow(updated_input={**original, "answers": dict(answers)}))
        self._changed([item.id])
        self._save_later()

    def _deny_all(self, message: str) -> None:
        """Pending decisions → denied with an interrupt (Stop, close); the trust question → canceled."""
        changed = []
        if self._trust is not None:
            fut, item = self._trust
            if not fut.done():
                with contextlib.suppress(RuntimeError):
                    fut.set_result(None)
            if item.state == "pending":
                item.state = "canceled"
                changed.append(item.id)
        for item_id, (fut, _ctx) in list(self._pending.items()):
            if not fut.done():
                with contextlib.suppress(RuntimeError):     # the test's loop may already be closed
                    fut.set_result(PermissionResultDeny(message=message, interrupt=True))
            item = self.conv.get(item_id)
            if item is not None and item.state == "pending":
                item.state = "denied"
                changed.append(item_id)
        self._changed(changed)

    # --- Stop, mode, closing ---------------------------------------------------------------------------------------

    async def stop(self) -> None:
        self._stopped = self._running
        self._deny_all(t(STOPPED))
        if self._running and self._backend is not None:
            try:
                await asyncio.wait_for(self._backend.interrupt(), STOP_TIMEOUT_S)
            except Exception:  # noqa: BLE001
                log.warning("Chat %s: the interrupt failed.", self.id, exc_info=True)

    async def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._state_changed()               # applies at once: the views show it before Claude Code confirms it
        if self._backend is not None:
            try:
                await self._backend.set_mode(self.cli_mode)
            except Exception:  # noqa: BLE001
                log.warning("Chat %s: the mode could not be changed.", self.id, exc_info=True)
        await self._save()

    async def set_model(self, model: str | None) -> None:
        self.model = model
        if self._backend is not None:
            try:
                await self._backend.set_model(model)
            except Exception:  # noqa: BLE001
                log.warning("Chat %s: the model could not be changed.", self.id, exc_info=True)
            else:
                self._measure_later()       # another model may have another window (e.g. 200k)
        elif self.context is not None:      # no measurement without a process: the old model's window may not apply
            self.context = None
            self._state_changed()
        await self._save()

    async def clear_context(self) -> bool:
        """`/clear`: the next message starts a new Claude Code session (the process closes, `session_id` is forgotten);
        the history stays visible with a note. During a reply, a side question or on a closed chat → False (nothing
        happens)."""
        if self._running or self._asking or self._closing:
            return False
        await self._drop_backend()
        self.session_id = None
        self._asides = []
        self._changed([self._converter.note(t(CLEARED_TEXT), "info")])
        if self.your_turn or self.context is not None:  # a new context: nobody waits, the old measurement is void
            self.your_turn = False
            self.context = None
            self._state_changed()
        await self._save()
        return True

    async def set_effort(self, effort: str | None) -> None:
        """Effort applies from the start of the `claude` process: the running reply ends with the old one, the next
        message starts a new process that resumes the same session (`_turn`)."""
        self.effort = effort
        await self._save()

    async def close(self) -> None:
        """Denies pending decisions, interrupts the reply, closes the backend and waits for the task; the record
        stays."""
        self._closing = True
        self._deny_all(t(STOPPED))
        task = self._task
        self._cancel_measure()
        if self._running and self._backend is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._backend.interrupt(), STOP_TIMEOUT_S)
        await self._drop_backend()
        for job in (task, self._reader):
            if job is not None and not job.done():
                finished, _ = await asyncio.wait({job}, timeout=STOP_TIMEOUT_S)
                if not finished:
                    job.cancel()
                    await asyncio.wait({job}, timeout=1.0)
        self._running = False
        await self._save()

    def kill(self) -> None:
        """For tests (`ChatManager.reset`): denies pending decisions and cancels both tasks without waiting."""
        self._closing = True
        self._deny_all(t(STOPPED))
        for job in (self._task, self._reader, self._measuring):
            if job is not None and not job.done():
                with contextlib.suppress(RuntimeError):
                    job.cancel()
        self._backend = None
        self._running = False

    # --- storage ---------------------------------------------------------------------------------------------------

    async def _save(self) -> None:
        if self._save_lock is None:
            self._save_lock = asyncio.Lock()
        async with self._save_lock:
            try:
                self.record_id = await asyncio.to_thread(store.save, self)
            except Exception:  # noqa: BLE001 — the chat goes on even without storage
                log.warning("Chat %s: saving to the database failed.", self.id, exc_info=True)

    def _save_later(self) -> None:
        with contextlib.suppress(RuntimeError):
            _spawn(self._save())


def _update_key(u: PermissionUpdate) -> tuple[object, ...]:
    """A suggestion without its target (session / settings): what it allows, to compare suggestions of different
    requests."""
    rules = tuple((r.tool_name, (r.rule_content or "").strip()) for r in u.rules or ())
    return u.type, u.behavior, rules, u.mode, tuple(u.directories or ())


def _covered(ctx: ToolPermissionContext, tool: str, given: set[tuple[object, ...]]) -> bool:
    """A pending request of the tool `tool` is covered by the allowed suggestions `given`: all its suggestions are
    "allow" rules for this tool and are among them, and Claude Code gave no other reason (`decision_reason`: an "ask"
    rule, a hook) and no path outside the allowed folders (`blocked_path`). Never the shell. A mode (`setMode`) and
    folders (`addDirectories`) do not say exactly what they allow, so a request with them still asks. `agent_id` is no
    condition: the CLI gives every request its own (probe 2026-12-17, two concurrent WebFetch of the main agent)."""
    if tool in SHELL_TOOLS or not ctx.suggestions or ctx.decision_reason or ctx.blocked_path:
        return False
    for u in ctx.suggestions:
        if u.type != "addRules" or u.behavior != "allow" or not u.rules \
                or any(r.tool_name != tool for r in u.rules) or _update_key(u) not in given:
            return False
    return True


def _narrow_rule(rule: Any, tool: str) -> bool:
    """An "allow" rule (`PermissionRuleValue`) that "Always in this project" may write permanently: for the tool the
    question was about, and narrow. A tool without rule content only for MCP (the full name = one tool); a shell
    command only one part with `*` only at a word boundary (`:*`, ` *`) and a prefix `shell_rules` would remember too
    (the allow list: `Bash(npm test:*)` yes; `Bash`, `Bash(*)`, `Bash(git s*)`, `Bash(python:*)`, `Bash(rm:*)`,
    `Bash(git push:*)` no)."""
    if rule.tool_name != tool or tool in FILE_TOOLS:
        return False
    content = (rule.rule_content or "").strip()
    if not content:
        return tool.startswith("mcp__")
    if tool not in SHELL_TOOLS:
        return bool(content.strip("*: "))
    prefix = content[:-2].strip() if content.endswith((":*", " *")) else content
    if not prefix or "*" in prefix:
        return False
    parts = _split_parts(prefix, tool)
    return len(parts) == 1 and not _compound(*parts[0], tool) and _part_prefix(prefix, tool)[0] is not None


@dataclasses.dataclass(frozen=True)
class ShellRules:
    """What "Always in this project" remembers for a shell command (`shell_rules`)."""
    prefixes: tuple[str, ...]   # prefixes of the parts (the rule "<prefix> *")
    asks: tuple[str, ...]       # commands Claude Code will still ask about (not on the allow list)
    script_block: bool          # PowerShell `{ … }` (Claude Code always asks about it) or a Bash loop, condition, `<<`


def shell_rules(command: str, tool: str) -> ShellRules:
    """The prefix of every part of a compound command (`a | b; c && d`) that "Always" may remember — only from the allow
    list (`_part_prefix`): a safe cmdlet or command (`Select-String`, `ls`), with a subcommand (`git status`) or an
    interpreter's script or module (`python -m pytest`). No prefix: everything else and parts with a script block, a
    loop or a condition."""
    prefixes: list[str] = []
    asks: list[str] = []
    block = False
    for part, has_block in _split_parts(command, tool):
        if _compound(part, has_block, tool):
            block = True
            continue
        prefix, asked = _part_prefix(part, tool)
        if prefix and prefix not in prefixes:
            prefixes.append(prefix)
        elif asked and asked not in asks:
            asks.append(asked)
    return ShellRules(tuple(prefixes), tuple(asks), block)


def _split_parts(command: str, tool: str) -> list[tuple[str, bool]]:
    """The parts of a command split at `;`, `|`, `&&`, `||`, a newline and (Bash) `&` outside quotes and brackets,
    each flagged whether it has a PowerShell script block `{ … }` (not `${variable}` or a hash table `@{ … }`) or a Bash
    here-document `<<` — that reaches to the end of the command (its lines are not commands)."""
    bash = tool != "PowerShell"
    esc = "\\" if bash else "`"
    parts: list[tuple[str, bool]] = []
    buf: list[str] = []
    depth, quote, block, i = 0, "", False, 0
    while i < len(command):
        ch = command[i]
        if ch == esc and quote != "'" and i + 1 < len(command):
            buf.append(command[i:i + 2])
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif bash and depth == 0 and command.startswith("<<", i):
            buf.append(command[i:])
            block = True
            break
        elif ch in "({[":
            block |= ch == "{" and not bash and (i == 0 or command[i - 1] not in "$@")
            depth += 1
        elif ch in ")}]":
            depth = max(depth - 1, 0)
        elif depth == 0 and (ch in ";|\r\n" or command.startswith("&&", i) or (
                bash and ch == "&" and command[i - 1:i] not in (">", "<") and command[i + 1:i + 2] != ">")):
            parts.append(("".join(buf).strip(), block))
            buf, block = [], False
            i += 2 if command.startswith(("&&", "||"), i) else 1
            continue
        buf.append(ch)
        i += 1
    parts.append(("".join(buf).strip(), block))
    return [(p, b) for p, b in parts if p]


def _compound(part: str, has_block: bool, tool: str) -> bool:
    """A part "Always" writes no rule for: a script block, a here-document or a Bash loop, condition, subshell."""
    return has_block or (tool != "PowerShell" and (part[0] == "(" or part.split(None, 1)[0] in _SH_KEYWORDS))


def _plain(word: str, tool: str) -> bool:
    """A command word (command, subcommand, module, script): no flag, quotes, wildcards, redirections or expressions.
    `\\` is a path separator only in PowerShell; in Bash it is an escape character (`r\\m` = `rm`)."""
    return not word.startswith("-") and bool(_WORD.fullmatch(word.replace("\\", "/") if tool == "PowerShell" else word))


def _script(word: str, tool: str) -> bool:
    """An interpreter script in the project: a relative path without `..` with a known extension."""
    path = word.replace("\\", "/")
    return (_plain(word, tool) and not path.startswith("/") and ".." not in path.split("/")
            and bool(_SCRIPT.fullmatch(path)))


def _part_prefix(part: str, tool: str) -> tuple[str | None, str | None]:
    """(prefix, None) for a part from the allow list that "Always" may remember; (None, command) for a part Claude
    Code will still ask about; (None, None) for a part without a command (a Bash comment, PowerShell `$x = 3`)."""
    if tool == "PowerShell" and (m := _ASSIGNMENT.match(part)):
        part = part[m.end():].strip()       # `$x = Remove-Item a`: the command is the right side
        if not part or _PS_LITERAL.fullmatch(part):
            return None, None
    elif tool != "PowerShell" and part.startswith("#"):
        return None, None
    words = re.findall(r"\"[^\"]*\"|'[^']*'|\S+", part)
    first = words[0]
    if not _plain(first, tool):
        return None, first
    if tool == "PowerShell" and (first.lower() in _PS_ALIASES or _CMDLET.fullmatch(first)):
        cmdlet = _PS_ALIASES.get(first.lower(), first)
        verb = cmdlet.lower().split("-", 1)[0]
        safe = cmdlet.lower() in _PS_SAFE_CMDLETS or verb in _PS_SAFE_VERBS
        return (cmdlet, None) if safe else (None, first)
    name = re.split(r"[/\\]", first)[-1].lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        name = name.removesuffix(ext)
    second = words[1] if len(words) > 1 else ""
    if name in _INTERPRETERS:
        if second == "-m" and name in _PYTHONS and len(words) > 2:
            module = " ".join(words[:3])
            return (module, None) if words[2] in _PY_MODULES else (None, module if _plain(words[2], tool) else first)
        return (" ".join(words[:2]), None) if second and _script(second, tool) else (None, first)
    if name not in _ALLOWED:
        return None, first
    subs = _ALLOWED[name]
    if subs is None:
        return first, None
    if second in subs:
        return " ".join(words[:2]), None
    return None, " ".join(words[:2]) if second and _plain(second, tool) else first


def _project_mode(project_id: int) -> str:
    """The mode a project's new chat starts with (`chat.mode`); without reading the database → "Ask before acting"."""
    try:
        mode = settings.get(MODE_SETTING, project_id=project_id)
    except Exception:  # noqa: BLE001
        log.warning("The mode of project %s could not be read.", project_id, exc_info=True)
        return "default"
    return mode if mode in SESSION_MODES else "default"


class ChatManager:
    """All chats of the process (by session id)."""

    def __init__(self) -> None:
        self._chats: dict[str, ChatSession] = {}
        self._restore_lock = threading.Lock()     # `restore` runs in a thread; two page builds at once

    def new(self, ctx: ProjectContext) -> ChatSession:
        if ctx.env.kind != "windows":
            raise ValueError("Chat is only available for projects in the Windows environment.")
        chat = ChatSession(ctx.id, str(ctx.root), ctx.env, mode=_project_mode(ctx.id))
        self._chats[chat.id] = chat
        return chat

    def all(self) -> list[ChatSession]:
        return list(self._chats.values())

    def for_project(self, project_id: int) -> list[ChatSession]:
        return [c for c in list(self._chats.values()) if c.project_id == project_id]

    def get_chat(self, chat_id: str) -> ChatSession | None:
        return self._chats.get(chat_id)

    def restore(self, project_id: int) -> list[ChatSession]:
        """The project's chats from the database that are not in memory yet (synchronous — from the loop via
        `run.io_bound`)."""
        with self._restore_lock:
            return self._restore(project_id)

    def _restore(self, project_id: int) -> list[ChatSession]:
        known = {c.record_id for c in list(self._chats.values()) if c.record_id is not None}
        records = [r for r in store.load(project_id) if r.id not in known]
        if not records:
            return []
        from agenticworkspace.projects import service

        env = service.context(project_id).env
        restored = []
        for r in records:
            chat = ChatSession(r.project_id, r.cwd, env, title=relocalize(r.title, DEFAULT_TITLE, IMAGE_TITLE),
                               record_id=r.id,
                               conv=Conversation.from_json(r.items), session_id=r.session_id,
                               # a changed record must not turn "All permissions" on without the user's click
                               mode=r.mode if r.mode in SESSION_MODES else "default",
                               model=r.model, effort=r.effort)
            self._chats[chat.id] = chat
            restored.append(chat)
        return restored

    async def forget(self, chat_id: str) -> None:
        """Closes a chat and deletes its record."""
        chat = self._chats.pop(chat_id, None)
        if chat is None:
            return
        await chat.close()
        if chat.record_id is not None:
            await asyncio.to_thread(store.delete, chat.record_id)

    async def close_project(self, project_id: int) -> None:
        """Closes the project's chats; the records stay (they are restored when it opens again)."""
        closing = self.for_project(project_id)
        for chat in closing:
            self._chats.pop(chat.id, None)
        await self._close_each(closing)

    async def close_all(self) -> None:
        closing = list(self._chats.values())
        self._chats.clear()
        await self._close_each(closing)

    @staticmethod
    async def _close_each(closing: list[ChatSession]) -> None:
        """Closing in parallel; an error of one does not stop waiting for the others (no `claude` process stays)."""
        results = await asyncio.gather(*(chat.close() for chat in closing), return_exceptions=True)
        for chat, result in zip(closing, results, strict=True):
            if isinstance(result, BaseException):
                log.warning("Chat %s did not close: %s", chat.id, result, exc_info=result)

    def reset(self) -> None:
        """For tests: stops all chats without waiting and forgets them."""
        for chat in list(self._chats.values()):
            chat.kill()
        self._chats.clear()


_manager: ChatManager | None = None


def get() -> ChatManager:
    """The process's only ChatManager (created on the first call)."""
    global _manager
    if _manager is None:
        _manager = ChatManager()
    return _manager
