"""Log of Git operations started by the user (per project, in process memory): action, detail, start, end, success
or error and shortened Git output. Credentials (user/password in a URL, tokens, Authorization headers) are masked
BEFORE recording; the log does not go to disk and disappears on restart.

Publishing: `git.oplog(project_id)` on every start and end (the "Git operations" tab refreshes)."""
from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from agenticworkspace import events
from agenticworkspace.core import proc
from agenticworkspace.git.errors import GitError
from agenticworkspace.i18n import t

MAX_ENTRIES = 200               # per project; older records drop off
MAX_OUTPUT = 4000               # output characters per record

_lock = threading.Lock()
_ids = itertools.count(1)
_log: dict[int, deque[OpEntry]] = {}

T = TypeVar("T")


redact = proc.redact             # one source of patterns for the log, the task log and GitError


@dataclass
class OpEntry:
    """An entry of the "Git operations" tab: action, start and end, outcome and masked, shortened Git output."""
    id: int
    project_id: int
    action: str                 # e.g. "Push", "Switch branch"
    detail: str                 # e.g. a branch name or a path (already masked)
    started: datetime
    ended: datetime | None = None
    ok: bool | None = None      # None = still running
    message: str = ""           # summary or error message
    output: str = ""            # Git output (masked, shortened)
    _t0: float = 0.0
    duration_s: float | None = None

    @property
    def running(self) -> bool:
        return self.ok is None

    @property
    def state(self) -> str:
        return "running" if self.ok is None else ("ok" if self.ok else "error")

    @property
    def state_text(self) -> str:
        return t({"running": "git.oplog.state.running", "ok": "git.oplog.state.ok",
                  "error": "git.oplog.state.error"}[self.state])

    @property
    def duration_text(self) -> str:
        if self.duration_s is None:
            return ""
        return f"{self.duration_s * 1000:.0f} ms" if self.duration_s < 1 else f"{self.duration_s:.1f} s"


def _clip(text: str) -> str:
    text = redact(text or "").strip()
    return text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT] + "\n" + t("git.oplog.clipped")


def start(project_id: int, action: str, detail: str = "") -> OpEntry:
    """Starts a project's operation entry (detail masked) and notifies the UI (`git.oplog`)."""
    entry = OpEntry(next(_ids), project_id, action, redact(detail), datetime.now(), _t0=time.monotonic())
    with _lock:
        _log.setdefault(project_id, deque(maxlen=MAX_ENTRIES)).append(entry)
    events.publish("git.oplog", project_id=project_id)
    return entry


def finish(entry: OpEntry, ok: bool, message: str = "", output: str = "") -> OpEntry:
    """Finishes the entry with the outcome, message and output (masked, shortened) and notifies the UI."""
    with _lock:
        entry.ended = datetime.now()
        entry.duration_s = time.monotonic() - entry._t0
        entry.ok = ok
        entry.message = redact(message).strip()
        entry.output = _clip(output)
    events.publish("git.oplog", project_id=entry.project_id)
    return entry


def record(project_id: int, action: str, detail: str, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Runs `fn` (in the thread it is called in) and records the start and the outcome. An error is recorded and passed
    on."""
    entry = start(project_id, action, detail)
    try:
        result = fn(*args, **kwargs)
    except GitError as exc:
        finish(entry, False, str(exc), exc.detail)
        raise
    except Exception as exc:
        finish(entry, False, t("git.oplog.unexpected", error=exc))
        raise
    summary = getattr(result, "summary", "") or ""
    output = getattr(result, "output", "") or ""
    finish(entry, True, summary, output)
    return result


def entries(project_id: int) -> list[OpEntry]:
    """The project's records, newest first."""
    with _lock:
        return list(reversed(_log.get(project_id, ())))


def clear(project_id: int) -> None:
    with _lock:
        _log.pop(project_id, None)
    events.publish("git.oplog", project_id=project_id)


def reset() -> None:
    """Tests: clears all records."""
    with _lock:
        _log.clear()


LABELS = {
    "fetch": "git.oplog.label.fetch",
    "pull": "git.oplog.label.pull",
    "push": "git.oplog.label.push",
    "merge": "git.oplog.label.merge",
    "cherry_pick": "git.oplog.label.cherry_pick",
    "revert_commit": "git.oplog.label.revert_commit",
    "rebase": "git.oplog.label.rebase",
    "continue_operation": "git.oplog.label.continue_operation",
    "abort_operation": "git.oplog.label.abort_operation",
    "resolve_with_side": "git.oplog.label.resolve_with_side",
    "mark_resolved": "git.oplog.label.mark_resolved",
    "commit_selected": "git.oplog.label.commit_selected",
    "stage": "git.oplog.label.stage",
    "unstage": "git.oplog.label.unstage",
    "switch_branch": "git.oplog.label.switch_branch",
    "create_branch": "git.oplog.label.create_branch",
    "rename_branch": "git.oplog.label.rename_branch",
    "delete_branch": "git.oplog.label.delete_branch",
    "checkout_revision": "git.oplog.label.checkout_revision",
    "create_task": "git.oplog.label.create_task",
    "remove_task": "git.oplog.label.remove_task",
    "forget_task": "git.oplog.label.forget_task",
}


def label_for(fn: Callable[..., Any]) -> str:
    name = getattr(fn, "__name__", "") or "Git"
    return t(LABELS[name]) if name in LABELS else name
