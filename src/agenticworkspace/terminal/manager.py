"""SessionManager: registry of live PTY sessions, output buffer, process state and metadata records in the database.

This is the only exception to "state in the database": OS process handles cannot be stored. The state is only
what is actually known: `running`, `exited` (code 0), `failed` (error: code ≠ 0 or the start failed),
`interrupted` (code unknown → a neutral "session open"). There is no invented progress; no automatic input is
ever sent to a session — only the user's keyboard/paste calls `Session.write`."""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import threading
import uuid
from bisect import bisect_right
from collections.abc import Callable
from datetime import UTC, datetime

from sqlmodel import Session as DbSession

from agenticworkspace import db, events, settings
from agenticworkspace.core.env import Environment
from agenticworkspace.i18n import t
from agenticworkspace.models import SessionRecord
from agenticworkspace.terminal.agent_status import FINISHED, PROMPT, WAITING, StatusParser
from agenticworkspace.terminal.agents import AGENTS, Launch
from agenticworkspace.terminal.pty import Pty, PtyProcess, PtyUnavailable

MAX_BUFFER = 600_000            # output characters kept for re-display
MAX_CHUNKS = 2048               # several chunks are merged into one (limits memory with many tiny outputs)
START_WAIT_S = 1.5              # deferred start: max wait for the first view measurement, then the default size
MIN_ROWS, MIN_COLS = 2, 10      # the PTY does not get a smaller size (a hidden or not yet measured terminal)
MAX_TITLE = 40
RESIZE_LOG_MAX = 50
TERMINAL_BASE = "Terminal"
PLACES = ("center", "bottom")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_LABELS = {"running": "terminal.state.running", "exited": "terminal.state.exited", "failed": "terminal.state.failed"}
_ANY = object()                                  # `_set_agent_state` unconditionally
PtyFactory = Callable[..., Pty]


def state_label(state: str) -> str:
    """A human state label: running / ended / error; everything else is a neutral "session open"."""
    return t(_LABELS.get(state, "terminal.state.open"))


class ShellMissing(Exception):
    """The chosen shell cannot be started; `str(exc)` is an understandable message."""


def shell_launch(env: Environment, cwd: str, *, shell: str | None = None, home: bool = False) -> Launch:
    """Argv for a plain terminal in the project's environment. Windows: powershell/pwsh/cmd; WSL: the distribution's
    login bash. No shell: a user string is not part of the command."""
    if env.kind == "wsl":
        argv = ["sh", "-c", 'cd "$HOME" && exec bash -l'] if home else ["bash", "-l"]
        a, c, e = env.wrap(argv, None if home else cwd)
        return Launch(a, c, e)
    choice = (shell or "powershell").lower()
    if choice.startswith("wsl"):
        choice = "powershell"                      # a Windows project does not start in a WSL shell (no mixing)
    exe = {"powershell": "powershell", "pwsh": "pwsh", "cmd": "cmd"}.get(choice, "powershell")
    path = shutil.which(exe)
    if path is None:
        raise ShellMissing(t("terminal.shell_missing", exe=exe))
    argv = [path, "-NoLogo"] if exe in ("powershell", "pwsh") else [path]
    a, c, e = env.wrap(argv, cwd)
    return Launch(a, c, e)


def _user_input(data: str) -> bool:
    """Whether the input is the user's. Terminal replies to shell queries (cursor position, attributes, focus) and bare
    arrow keys start with ESC and do not count; pasted text (ESC[200~) counts. Deliberately neither a lone ESC nor
    Alt+key counts: in a fresh terminal they cannot start anything."""
    return bool(data) and (not data.startswith("") or data.startswith("[200~"))


class Session:
    """A terminal or agent session: a process in a PTY, output buffer, process state and agent state.
    The start may be deferred until the first view measurement; input waits until then."""
    def __init__(self, project_id: int, kind: str, title: str, env_label: str, cwd: str,
                 agent_id: str | None = None, *, auto_title: bool = False, shell_label: str = "",
                 place: str = "center", size: tuple[int, int] | None = None, task_id: int | None = None,
                 all_permissions: bool = False) -> None:
        self.id = uuid.uuid4().hex
        self.project_id = project_id
        self.kind = kind
        self.title = title
        self.auto_title = auto_title               # False when the user or the caller sets the name
        self.shell_label = shell_label             # "PowerShell" | "pwsh" | "cmd" | "Bash" | agent name
        self.place = place if place in PLACES else "center"    # last display place; in memory only
        self.size: tuple[int, int] | None = size   # last ACCEPTED (rows, cols); None until the first measurement
        self.resize_log: list[tuple[int, int]] = []
        self.env_label = env_label
        self.cwd = cwd
        self.agent_id = agent_id
        self.task_id = task_id                     # parallel task (ParallelTask.id) in whose folder the session runs
        self.all_permissions = all_permissions     # the agent was started so that it never asks (name, tooltip)
        self.state = "running"
        self.exit_code: int | None = None
        self.message: str | None = None            # explanation on a start error
        self.pid: int | None = None
        self._pty: Pty | None = None
        self._chunks: list[str] = []
        self._starts: list[int] = []               # absolute offset of the start of each chunk (parallel to _chunks)
        self._base = 0                             # absolute offset of the first kept character
        self._size = 0
        self._lock = threading.Lock()
        self._stopped_by_us = False
        self._pending: tuple[Launch, PtyFactory] | None = None    # deferred start: waits for the first view measurement
        self._pending_timer: threading.Timer | None = None
        self._pending_lock = threading.Lock()
        self._early_input: list[str] = []          # input typed before the process starts (sent at the start)
        self._input_ready = True                   # False during a deferred start (input goes to _early_input)
        self._spawn_size: tuple[int, int] | None = None     # the size the PTY was started with
        self.touched = False                       # the user typed into the session (else closing does not ask)
        # agent state from the marks in the output (agent_status): "waiting" | "finished" | None;
        # only sessions of a known agent
        self.agent_state: str | None = None
        self._state_lock = threading.Lock()
        self._status = StatusParser(agent_id) if kind == "agent" and agent_id in AGENTS else None

    # --- state ----------------------------------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self.state == "running"

    @property
    def label(self) -> str:
        return state_label(self.state)

    def _set_agent_state(self, state: str | None, *, only_if: object = _ANY) -> None:
        """A new agent mark; `only_if` = only if the current one is this. The reader thread and the page loop
        change it at the same time, so the check and the write are under one lock (publishing outside it)."""
        with self._state_lock:
            if state == self.agent_state or (only_if is not _ANY and self.agent_state != only_if):
                return
            self.agent_state = state
        events.publish("session.state", session_id=self.id)
        if state in (WAITING, FINISHED):                  # Windows notification when the window is not in front
            events.publish("agent.attention", project_id=self.project_id, session_id=self.id, kind=state,
                           title=self.title, detail="")

    def mark_seen(self) -> None:
        """The user sees the tab: "finished" is no longer unreviewed."""
        self._set_agent_state(None, only_if=FINISHED)

    # --- output ---------------------------------------------------------------------------------------------------
    def read_from(self, offset: int) -> tuple[str, int]:
        """Output from an absolute offset; returns (text, new offset). Joins only the chunks from the offset on —
        polling (every 50 ms per view) therefore costs in proportion to the new output, not the whole kept history."""
        with self._lock:
            start = max(offset, self._base)
            end = self._base + self._size
            if start >= end:
                return "", end
            i = bisect_right(self._starts, start) - 1
            parts = self._chunks[i:]
            parts[0] = parts[0][start - self._starts[i]:]
            return "".join(parts), end

    def replay_from(self) -> int:
        """Absolute offset of the start of the kept output (a new view of the same session reads from here)."""
        with self._lock:
            return self._base

    def _append(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            self._starts.append(self._base + self._size)
            self._chunks.append(text)
            self._size += len(text)
            if self._size > MAX_BUFFER:
                joined = "".join(self._chunks)
                cut = len(joined) - MAX_BUFFER // 2
                newline = joined.find("\n", cut)      # cut at a line end: a re-display does not start in the middle
                if newline != -1:                     # of an escape sequence; without a newline the hard cut stays
                    cut = newline + 1
                rest = joined[cut:]
                self._base += cut
                self._size = len(rest)
                self._chunks, self._starts = ([rest], [self._base]) if rest else ([], [])
            elif len(self._chunks) > MAX_CHUNKS:      # many tiny chunks (e.g. key echo): merge into one
                self._chunks = ["".join(self._chunks)]
                self._starts = [self._base]

    # --- input (user only) -------------------------------------------------------------------------------------------
    def write(self, data: str) -> None:
        """Sends input to the process; before a deferred start it stores it for the start. User input clears
        "waiting for you"."""
        if _user_input(data):
            self.touched = True
            # the user answers (approving with a key has no other signal)
            self._set_agent_state(None, only_if=WAITING)
        if not self._input_ready:                  # deferred start: no process yet, the input is not lost
            with self._pending_lock:
                if not self._input_ready:
                    if self.active:
                        self._early_input.append(data)
                    return
        if self._pty is not None and self.active:
            with contextlib.suppress(Exception):
                self._pty.write(data)

    def interrupt(self) -> None:
        """Ctrl+C: an ETX character into the terminal (it does not kill the process itself)."""
        self.write("\x03")

    def resize(self, rows: int, cols: int) -> bool:
        """New PTY size, always (rows, cols). Returns False and leaves the PTY alone if the size is too small (a
        hidden or unmeasured view), equal to the last accepted one, or the session no longer runs. The first valid
        measurement of a deferred start starts the PTY with this size (in a separate thread so the ConPTY start
        does not hold up the UI)."""
        try:
            rows, cols = int(rows), int(cols)
        except (TypeError, ValueError):
            return False
        if rows < MIN_ROWS or cols < MIN_COLS or not self.active:
            return False
        if self._pty is None:
            with self._pending_lock:               # with the end of start_pending: size to the start or the PTY
                if self._pty is None:              # deferred start: the process is born with this size
                    if (rows, cols) == self.size and not self.pending:
                        return False
                    self._accept(rows, cols)       # if the process is starting, start_pending sends them after
                    start = self.pending
                else:
                    start = None                   # the PTY appeared meanwhile: the usual path below
            if start is not None:
                if start:
                    threading.Thread(target=self.start_pending, name=f"pty-start-{self.id[:6]}",
                                     daemon=True).start()
                return True
        if (rows, cols) == self.size:
            return False
        try:
            self._pty.resize(rows, cols)
        except Exception:
            return False
        self._accept(rows, cols)
        return True

    def _accept(self, rows: int, cols: int) -> None:
        self.size = (rows, cols)
        self.resize_log.append((rows, cols))
        del self.resize_log[:-RESIZE_LOG_MAX]

    def terminate(self) -> None:
        """Ends the session's process; if it has not started yet, it will not start (stored input is discarded)."""
        if self._take_pending() is not None:       # the process has not started yet: do not start it any more
            self._stopped_by_us = True
            with self._pending_lock:
                self._early_input = []             # what was typed before the start goes nowhere any more
            self._finish("exited", None, None)
            return
        if self.active:
            self._stopped_by_us = True             # start_pending ends a process that is just starting at once
            if self._pty is not None:
                self._pty.terminate()

    # --- life cycle ---------------------------------------------------------------------------------------------------
    @property
    def pending(self) -> bool:
        """True while a deferred start waits for the first view measurement."""
        return self._pending is not None

    def _defer(self, launch: Launch, factory: PtyFactory, wait_s: float) -> None:
        self._input_ready = False
        self._pending = (launch, factory)
        self._pending_timer = threading.Timer(wait_s, self.start_pending)
        self._pending_timer.daemon = True
        self._pending_timer.start()

    def _take_pending(self) -> tuple[Launch, PtyFactory] | None:
        with self._pending_lock:                   # the measurement and the timer race: only the first starts it
            pending, self._pending = self._pending, None
            timer, self._pending_timer = self._pending_timer, None
        if timer is not None:
            timer.cancel()
        return pending

    def start_pending(self) -> bool:
        """Starts a deferred PTY with the last accepted size (else the default). Returns True if it started it now."""
        pending = self._take_pending()
        if pending is None:
            return False
        try:
            self._start(*pending)
        except Exception as exc:                              # timer/measure thread: errors must not vanish silently
            self._finish("failed", None, t("terminal.start_failed", error=exc))
        pty = self._pty
        stop = pty is not None and self._stopped_by_us
        if stop:                                              # tab closed during the start
            pty.terminate()
        with self._pending_lock:                              # a resize during the start sees the PTY or this branch
            early, self._early_input = self._early_input, []
            if pty is not None and not stop and self.active:
                if self.size is not None and self.size != self._spawn_size:
                    with contextlib.suppress(Exception):
                        pty.resize(*self.size)                # the measurement arrived during the start
                if early:                                     # typed before the start goes first, in order
                    with contextlib.suppress(Exception):
                        pty.write("".join(early))
            self._input_ready = True                          # after the early input: new input does not overtake it
        _store(self)
        events.publish("session.state", session_id=self.id)
        return True

    def _start(self, launch: Launch, factory: PtyFactory) -> None:
        self._spawn_size = size = self.size
        extra = {} if size is None else {"rows": size[0], "cols": size[1]}
        try:
            self._pty = factory(launch.argv, cwd=launch.cwd or self.cwd, env=launch.env, **extra)
        except (FileNotFoundError, PtyUnavailable, OSError, ValueError) as exc:
            self._finish("failed", None, t("terminal.start_failed", error=exc))
            return
        self.pid = getattr(self._pty, "pid", None)
        threading.Thread(target=self._reader, name=f"pty-{self.id[:6]}", daemon=True).start()

    def _reader(self) -> None:
        pty = self._pty
        assert pty is not None
        try:
            while True:
                data = pty.read()
                if data:
                    self._append(data)
                    if self._status is not None:
                        for event in self._status.feed(data):
                            self._set_agent_state(None if event == PROMPT else event)
                elif not pty.alive():
                    break
        except (EOFError, OSError):
            pass
        except Exception as exc:                    # an unexpected read error must not kill the thread silently
            self.message = t("terminal.read_failed", error=exc)
        code = None
        for _ in range(40):                          # the code appears shortly after the end of the output
            code = pty.exit_code()
            if code is not None:
                break
            threading.Event().wait(0.05)
        if self._stopped_by_us:
            self._finish("exited", code, None)
        elif code is None:
            self._finish("interrupted", None, None)
        else:
            self._finish("exited" if code == 0 else "failed", code, None)

    def _finish(self, state: str, code: int | None, message: str | None) -> None:
        if message:
            self.message = message
            self._append(f"\r\n\x1b[31m{message}\x1b[0m\r\n")
        self.state = state
        self.exit_code = code
        with self._state_lock:
            self.agent_state = None                # the status strip shows the end; the publish follows below
        _store(self, ended=True)
        events.publish("session.state", session_id=self.id)


def _store(session: Session, *, ended: bool = False) -> None:
    try:
        with DbSession(db.init()) as dbs:
            row = dbs.get(SessionRecord, session.id) or SessionRecord(
                id=session.id, project_id=session.project_id, kind=session.kind, agent_id=session.agent_id,
                title=session.title, env_label=session.env_label, cwd=session.cwd)
            row.title = session.title
            row.pid = session.pid
            row.state = session.state
            row.exit_code = session.exit_code
            if ended:
                row.ended_at = datetime.now(UTC)
            dbs.add(row)
            dbs.commit()
    except Exception:
        pass                                          # writing metadata never brings down the session


def _base_title(kind: str, agent_id: str | None, shell_label: str, all_permissions: bool = False) -> str:
    """Base of the automatic name: terminal → "Terminal"; agent → the name from the agent registry (otherwise the
    shell label), with "all permissions" when the session never asks."""
    if kind != "agent":
        return TERMINAL_BASE
    spec = AGENTS.get(agent_id or "")
    name = spec.name if spec is not None else shell_label
    return t("agent.all_permissions_title", name=name) if all_permissions else name


class SessionManager:
    """Registry of sessions in the app process (independent of the page): start, lookup by id or project, ending."""
    def __init__(self, factory: PtyFactory | None = None) -> None:
        self._sessions: dict[str, Session] = {}
        self._factory: PtyFactory = factory or PtyProcess
        self._lock = threading.Lock()

    def use_factory(self, factory: PtyFactory | None) -> None:
        self._factory = factory or PtyProcess

    def start(self, project_id: int, kind: str, title: str | None, env_label: str, cwd: str, launch: Launch,
              agent_id: str | None = None, *, shell_label: str = "", place: str = "center",
              size: tuple[int, int] | None = None, wait_for_size: float | None = None,
              task_id: int | None = None, all_permissions: bool = False) -> Session:
        """Starts a session. `title=None` → an automatic name (`next_title`); a given name stays (`auto_title=False`).
        `size` = the initial PTY size (rows, cols); too small is ignored (the PTY gets the default until the first
        measurement). `wait_for_size` (s) = a deferred start: the process starts at the first valid view measurement
        (`Session.resize`) with the measured size, at the latest after that many seconds with `size` or the default."""
        if size is not None and (size[0] < MIN_ROWS or size[1] < MIN_COLS):
            size = None
        auto = title is None
        with self._lock:                              # name and registration together: distinct numbers
            base = _base_title(kind, agent_id, shell_label, all_permissions)
            name = self.next_title(project_id, kind, base) if auto else title
            session = Session(project_id, kind, name, env_label, cwd, agent_id, auto_title=auto,
                              shell_label=shell_label, place=place, size=size, task_id=task_id,
                              all_permissions=all_permissions)
            self._sessions[session.id] = session
        _store(session)
        if wait_for_size is not None and wait_for_size > 0:
            session._defer(launch, self._factory, wait_for_size)
            return session
        session._start(launch, self._factory)
        _store(session)
        events.publish("session.state", session_id=session.id)
        return session

    def next_title(self, project_id: int, kind: str, base: str = "", *, skip: str | None = None) -> str:
        """The next automatic name in the project. Terminal: "Terminal N" (N = 1 + the highest number among
        sessions with an automatic name). Agent: `base` if no session of the project has it yet, otherwise
        "<base> N" (N ≥ 2). `skip` = the id of a session that does not count (when it is getting a new name itself)."""
        agent = kind == "agent"
        base = (base if agent else TERMINAL_BASE).strip() or ("Agent" if agent else TERMINAL_BASE)
        numbered = re.compile(re.escape(base) + r" (\d+)")
        highest = 0
        for other in list(self._sessions.values()):
            if other.project_id != project_id or other.id == skip:
                continue
            if agent and other.title == base:
                highest = max(highest, 1)
            elif other.auto_title and (match := numbered.fullmatch(other.title)):
                highest = max(highest, int(match.group(1)))
        return base if agent and highest == 0 else f"{base} {highest + 1}"

    def rename(self, session_id: str, title: str) -> str:
        """Renames the session and returns the valid name: no control characters, trimmed, at most 40 characters.
        An empty name → an automatic name. The name is only UI text (never part of a command). Writes
        `SessionRecord.title`."""
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(f"Unknown session: {session_id}")
        clean = _CONTROL.sub(" ", title or "").strip()[:MAX_TITLE].strip()
        with self._lock:
            if clean:
                session.title, session.auto_title = clean, False
            elif not session.auto_title:
                base = _base_title(session.kind, session.agent_id, session.shell_label, session.all_permissions)
                session.title = self.next_title(session.project_id, session.kind, base, skip=session.id)
                session.auto_title = True
        _store(session)
        events.publish("session.state", session_id=session.id)
        return session.title

    def get_session(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    # a copy: `start` registers sessions from another thread ("dictionary changed size during iteration")
    def for_project(self, project_id: int) -> list[Session]:
        return [s for s in list(self._sessions.values()) if s.project_id == project_id]

    def active(self, project_id: int | None = None) -> list[Session]:
        return [s for s in list(self._sessions.values())
                if s.active and (project_id is None or s.project_id == project_id)]

    def forget(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is not None:
            session.terminate()

    def terminate_all(self) -> None:
        for session in list(self._sessions.values()):
            session.terminate()


_manager: SessionManager | None = None


def get() -> SessionManager:
    """The process's only SessionManager (created on the first call)."""
    global _manager
    if _manager is None:
        _manager = SessionManager()
    return _manager


def reset() -> None:
    """For tests: stops all sessions and forgets the manager."""
    global _manager
    if _manager is not None:
        _manager.terminate_all()
    _manager = None


def default_cwd(ctx_root: str, env: Environment, project_id: int) -> tuple[str, bool]:
    """(folder, whether it is home) from the `terminal.folder` setting."""
    home = settings.get("terminal.folder", project_id=project_id) == "home"
    return (os.path.expanduser("~") if home and env.kind == "windows" else ctx_root), home
