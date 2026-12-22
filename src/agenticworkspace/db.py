"""Local database (SQLite in the user's data folder) and key/value settings."""
from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select

from agenticworkspace import migrations, paths
from agenticworkspace.models import SessionRecord, Setting

log = logging.getLogger("agenticworkspace.db")

DB_NAME = migrations.DB_NAME
_engine: Engine | None = None
# Session reader threads write the end of a session from their own thread: without a lock two simultaneous first calls
# would each create an engine, and one would get the one whose `create_all` has not finished yet ("no such table").
_init_lock = threading.Lock()


def _secure_delete(dbapi_conn, _record) -> None:
    """A deleted row (a chat with edit contents and outputs) is overwritten in the file, it does not stay in free pages.
    Applies to deletions from enabling on; pages freed earlier stay until `VACUUM`. The session transcript Claude
    Code keeps itself (`~/.claude/projects`) is not covered."""
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA secure_delete = ON")
    cur.close()


def init() -> Engine:
    """The database in the data folder. The first call renames files of older versions, creates the tables and
    migrates the stored data (`migrations.py`) before anything reads a setting."""
    global _engine
    with _init_lock:
        if _engine is None:
            db_file = migrations.move_legacy_files(paths.data_dir())
            existed = db_file.exists()
            # a second start at the same time waits for the lock (migration) instead of failing at once
            engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"timeout": 5})
            event.listen(engine, "connect", _secure_delete)
            SQLModel.metadata.create_all(engine)
            _add_columns(engine)
            migrations.migrate(engine, db_file, existed=existed)
            _engine = engine
        return _engine


def _add_columns(engine: Engine) -> None:
    """`create_all` does not change an existing table: a column the model got after the database was created (e.g.
    `ChatRecord.effort`) is added with `ALTER TABLE`. Only nullable columns — old records get NULL."""
    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            have = {row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{table.name}")')}
            if not have:
                continue
            for column in table.columns:
                if column.name in have or column.primary_key:
                    continue
                if not column.nullable:
                    log.warning("Cannot add column %s.%s (NOT NULL) to an existing database.", table.name, column.name)
                    continue
                kind = column.type.compile(dialect=engine.dialect)
                conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {kind}')


def reset() -> None:
    """Close the database (another data folder, tests)."""
    global _engine
    with _init_lock:
        if _engine is not None:
            _engine.dispose()
        _engine = None


def get_setting(key: str, default: str | None = None) -> str | None:
    with Session(init()) as session:
        row = session.get(Setting, key)
        return row.value if row is not None else default


def set_setting(key: str, value: str) -> None:
    with Session(init()) as session:
        row = session.get(Setting, key) or Setting(key=key, value=value)
        row.value = value
        session.add(row)
        session.commit()


def mark_interrupted_sessions() -> int:
    """At startup: sessions that were `running` are now `interrupted` — never claim that a process is still running."""
    with Session(init()) as session:
        rows = session.exec(select(SessionRecord).where(SessionRecord.state == "running")).all()
        for row in rows:
            row.state = "interrupted"
            row.ended_at = datetime.now(UTC)
            session.add(row)
        session.commit()
        return len(rows)
