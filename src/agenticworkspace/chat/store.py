"""Storing chats in the local database (`ChatRecord`). The functions are synchronous — call them from the loop via
`asyncio.to_thread`."""
from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import Session as DbSession
from sqlmodel import select, update

from agenticworkspace import db
from agenticworkspace.models import ChatRecord, PromptHistory, _now

if TYPE_CHECKING:
    from agenticworkspace.chat.session import ChatSession


def save(chat: ChatSession) -> int:
    """Stores (or updates) a chat and returns the record id. "All permissions" is not stored
    (`ChatSession.cli_mode`)."""
    with DbSession(db.init()) as dbs:
        rec = dbs.get(ChatRecord, chat.record_id) if chat.record_id is not None else None
        if rec is None:
            rec = ChatRecord(project_id=chat.project_id)
        rec.title = chat.title
        rec.cwd = chat.cwd
        rec.session_id = chat.session_id
        rec.mode = chat.cli_mode
        rec.model = chat.model
        rec.effort = chat.effort
        rec.items = chat.conv.to_json()
        rec.updated = _now()
        dbs.add(rec)
        dbs.commit()
        dbs.refresh(rec)
        assert rec.id is not None
        return rec.id


def load(project_id: int) -> list[ChatRecord]:
    """The project's chats in order of creation."""
    with DbSession(db.init()) as dbs:
        rows = dbs.exec(select(ChatRecord).where(ChatRecord.project_id == project_id).order_by(ChatRecord.id))
        return list(rows.all())


def delete(record_id: int) -> None:
    """Deletes a chat; history entries stay without a link (SQLite reuses the id of a deleted last record — the old
    entry would otherwise "open" the new chat)."""
    with DbSession(db.init()) as dbs:
        rec = dbs.get(ChatRecord, record_id)
        if rec is not None:
            dbs.delete(rec)
        dbs.exec(update(PromptHistory).where(PromptHistory.chat_record_id == record_id)
                 .values(chat_record_id=None))
        dbs.commit()
