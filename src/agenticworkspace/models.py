"""Tables of the local database (SQLModel). The schema is additive: new columns only with a DEFAULT. The database holds
no tokens, passwords, file contents or terminal output — the exceptions are the chat history (`ChatRecord.items`:
rendered items with tool results, shortened to `chat.model.OUTPUT_MAX`), so a chat stays visible after a restart, and
the prompt history (`PromptHistory.text`: sent chat messages, at most `chat.history.MAX_PER_PROJECT` per project)."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlmodel import Field, SQLModel


def _now() -> datetime:
    return datetime.now(UTC)


class Setting(SQLModel, table=True):
    """An application or environment setting as key/value (the value is text; JSON for compound values)."""
    key: str = Field(primary_key=True)
    value: str


class Project(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    path: str = Field(unique=True, index=True)      # path as Windows sees it
    env_kind: str = "windows"                       # "windows" | "wsl"
    wsl_distro: str | None = None
    last_opened: datetime = Field(default_factory=_now)
    in_recent: bool = True


class ParallelTask(SQLModel, table=True):
    """A parallel task of the main project (`parent_id`): branch `branch` from `base` in the git worktree folder
    `folder` (Windows path). Its sessions are sessions of the main project (`Session.task_id`); `agent_id` = the agent
    at creation, "" = terminal."""
    id: int | None = Field(default=None, primary_key=True)
    parent_id: int = Field(foreign_key="project.id", index=True)
    branch: str
    base: str
    folder: str
    agent_id: str = ""
    created_at: datetime = Field(default_factory=_now)


class ProjectSetting(SQLModel, table=True):
    project_id: int = Field(foreign_key="project.id", primary_key=True)
    key: str = Field(primary_key=True)
    value: str


class SessionRecord(SQLModel, table=True):
    """Session metadata (terminal/agent). State: running | exited | failed | interrupted."""
    id: str = Field(primary_key=True)
    project_id: int = Field(foreign_key="project.id")
    kind: str                                       # "terminal" | "agent"
    agent_id: str | None = None
    title: str = ""
    env_label: str = ""
    cwd: str = ""
    pid: int | None = None
    state: str = "running"
    exit_code: int | None = None
    started_at: datetime = Field(default_factory=_now)
    ended_at: datetime | None = None
    resume_ref: str | None = None


class ConflictSeen(SQLModel, table=True):
    """Paths seen as conflicting in operation `operation_id` (only for the "resolved in Git" row)."""
    project_id: int = Field(foreign_key="project.id", primary_key=True)
    operation_id: str = Field(primary_key=True)
    path: str = Field(primary_key=True)
    kind: str = ""
    first_seen: datetime = Field(default_factory=_now)


class ChatRecord(SQLModel, table=True):
    """A chat with Claude Code (Chat tab): items as JSON, `session_id` to resume the Claude Code session."""
    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    title: str = ""
    cwd: str = ""
    session_id: str | None = None
    mode: str = "default"
    model: str | None = None
    effort: str | None = None       # effort (`--effort`); added later — the column is added by `db._add_columns`
    items: str = "[]"
    created: datetime = Field(default_factory=_now)
    updated: datetime = Field(default_factory=_now)


class PromptHistory(SQLModel, table=True):
    """A sent chat message (prompt history, `chat/history.py`): stays after the chat is closed, only "Clear" deletes
    it. `chat_record_id` without a foreign key — the chat record is deleted when its tab closes."""
    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    at: datetime = Field(default_factory=_now)
    text: str = ""                  # as sent, with [Image n] tags
    images: int = 0                 # number of attached images (paths are not kept — images are deleted after 7 days)
    chat_record_id: int | None = None
