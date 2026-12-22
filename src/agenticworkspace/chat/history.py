"""Chat prompt history (`PromptHistory`): every message sent in a project, newest first. It stays after the chat is
closed; only `clear` deletes it. The functions are synchronous — call them from the loop via `asyncio.to_thread`."""
from __future__ import annotations

from datetime import datetime

from sqlmodel import Session as DbSession
from sqlmodel import col, delete, func, select

from agenticworkspace import db
from agenticworkspace.models import PromptHistory

MAX_PER_PROJECT = 1000      # older entries are deleted on write


def add(project_id: int, text: str, *, images: int = 0, chat_record_id: int | None = None,
        at: datetime | None = None) -> int:
    """Stores a sent message and deletes the project's entries above `MAX_PER_PROJECT`; returns the entry id."""
    with DbSession(db.init()) as dbs:
        row = PromptHistory(project_id=project_id, text=text, images=images, chat_record_id=chat_record_id)
        if at is not None:
            row.at = at
        dbs.add(row)
        dbs.commit()
        dbs.refresh(row)
        old = select(PromptHistory.id).where(PromptHistory.project_id == project_id) \
            .order_by(col(PromptHistory.id).desc()).offset(MAX_PER_PROJECT)
        dbs.exec(delete(PromptHistory).where(col(PromptHistory.id).in_(old)))
        dbs.commit()
        assert row.id is not None
        return row.id


def _matching(dbs: DbSession, project_id: int, query: str) -> list[PromptHistory]:
    rows = list(dbs.exec(select(PromptHistory).where(PromptHistory.project_id == project_id)
                         .order_by(col(PromptHistory.id).desc())).all())
    q = query.strip().casefold()
    # in Python: SQLite LIKE ignores letter case only for ASCII (it would miss letters with diacritics); ≤ 1000 entries
    return [r for r in rows if q in r.text.casefold()] if q else rows


def recent(project_id: int, query: str = "", limit: int = 200) -> list[PromptHistory]:
    """The project's entries, newest first; `query` = a substring of the text (letter case ignored)."""
    with DbSession(db.init()) as dbs:
        return _matching(dbs, project_id, query)[:limit]


def find(project_id: int, query: str = "", limit: int = 200) -> tuple[list[PromptHistory], int, int]:
    """For the view: (the first `limit` matches, the match count, the count of all project entries) in one read."""
    with DbSession(db.init()) as dbs:
        everything = _matching(dbs, project_id, "")
        q = query.strip().casefold()
        hits = [r for r in everything if q in r.text.casefold()] if q else everything
        return hits[:limit], len(hits), len(everything)


def count(project_id: int, query: str = "") -> int:
    with DbSession(db.init()) as dbs:
        if not query.strip():
            return dbs.exec(select(func.count()).select_from(PromptHistory)
                            .where(PromptHistory.project_id == project_id)).one()
        return len(_matching(dbs, project_id, query))


def clear(project_id: int) -> int:
    """Clears the project's history (chats stay); returns the number of deleted entries."""
    with DbSession(db.init()) as dbs:
        n = dbs.exec(delete(PromptHistory).where(PromptHistory.project_id == project_id)).rowcount
        dbs.commit()
        return n


def recall(project_id: int) -> list[str]:
    """Texts for ↑ in the input: newest first, without empty ones and without consecutive repeats."""
    out: list[str] = []
    for r in recent(project_id, limit=MAX_PER_PROJECT):
        if r.text.strip() and (not out or out[-1] != r.text):
            out.append(r.text)
    return out
