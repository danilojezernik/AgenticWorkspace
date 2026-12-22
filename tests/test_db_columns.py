"""A column added to the model after the database was created is added to the existing table (`db._add_columns`)."""
import sqlite3

from agenticworkspace import db, paths
from agenticworkspace.chat import store
from agenticworkspace.models import ChatRecord


def test_old_chat_record_gets_effort_column():
    db.reset()
    path = paths.data_dir() / db.DB_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as con:      # a database older than `effort` (projects table for the foreign key)
        con.execute("CREATE TABLE project (id INTEGER PRIMARY KEY, name VARCHAR, path VARCHAR)")
        con.execute("CREATE TABLE chatrecord (id INTEGER PRIMARY KEY, project_id INTEGER, title VARCHAR, "
                    "cwd VARCHAR, session_id VARCHAR, mode VARCHAR, model VARCHAR, items VARCHAR, "
                    "created DATETIME, updated DATETIME)")
        con.execute("INSERT INTO chatrecord VALUES (1, 7, 'star', 'C:/P', 's1', 'default', NULL, '[]', "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')")
    try:
        db.init()
        (rec,) = store.load(7)
        assert (rec.title, rec.effort) == ("star", None)
        with sqlite3.connect(path) as con:
            columns = {r[1] for r in con.execute("PRAGMA table_info(chatrecord)")}
        assert "effort" in columns
        db.reset()
        db.init()                           # the second time it adds nothing (no "duplicate column" error)
        with sqlite3.connect(path) as con:
            names = [r[1] for r in con.execute("PRAGMA table_info(chatrecord)")]
        assert names.count("effort") == 1 and isinstance(rec, ChatRecord)
    finally:
        db.reset()
