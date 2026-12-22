"""Data migration of stored settings, chat items and data-folder files (`migrations.py`, phase 3)."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from pathlib import Path

from nicegui.testing import User
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel

from agenticworkspace import db, migrations, paths, settings
from agenticworkspace.chat import session as chats
from agenticworkspace.i18n import t
from agenticworkspace.models import ChatRecord, Project, ProjectSetting, Setting


def _legacy(*rows: SQLModel) -> Path:
    """A database of the previous version (`migrations.LEGACY_DB_NAME`) holding `rows`."""
    path = paths.data_dir() / migrations.LEGACY_DB_NAME
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        for row in rows:
            session.add(row)
        session.commit()
    engine.dispose()
    return path


def _query(sql: str, path: Path | None = None) -> list[tuple]:
    path = path or paths.data_dir() / db.DB_NAME
    with contextlib.closing(sqlite3.connect(path)) as con:
        return sorted(con.execute(sql).fetchall())


def _settings_rows(path: Path | None = None) -> dict[str, str]:
    return dict(_query("SELECT key, value FROM setting", path))


def _backups() -> list[str]:
    return sorted(p.name for p in paths.data_dir().glob("*.bak"))


def _restart() -> None:
    db.reset()
    db.init()


def _project() -> Project:
    return Project(id=1, name="p", path="C:/p")


def test_fresh_install_sets_version_without_backup():
    db.init()
    assert db.get_setting(migrations.VERSION_KEY) == str(migrations.DATA_VERSION)
    assert _backups() == []


def test_settings_are_renamed():
    _legacy(Setting(key="ui.tema", value="otoki"), Setting(key="terminal.mapa", value="domaca"),
            Setting(key="env.wsl:Ubuntu-22.04.git.pot", value="/x"), _project(),
            ProjectSetting(project_id=1, key="terminal.lupina", value="pwsh"))
    db.init()
    assert settings.get("ui.theme") == "islands" and settings.get("terminal.folder") == "home"
    assert settings.get("terminal.shell", project_id=1) == "pwsh"
    assert settings.get("env.git.path", env_key="wsl:Ubuntu-22.04") == "/x"
    assert not {"ui.tema", "terminal.mapa", "env.wsl:Ubuntu-22.04.git.pot"} & set(_settings_rows())


def test_every_old_key_has_a_registered_new_key():
    assert sorted(set(migrations.SETTING_KEYS.values()) - set(settings.SETTINGS)) == []
    assert sorted(f"env.{s}" for s in migrations.ENV_SUFFIXES.values() if f"env.{s}" not in settings.SETTINGS) == []
    for key, values in migrations.SETTING_VALUES.items():
        assert set(values.values()) <= set(settings.SETTINGS[key].choices), key


def test_second_run_changes_nothing():
    _legacy(Setting(key="ui.tema", value="temna"), _project(),
            ProjectSetting(project_id=1, key="pogovor.nacin", value="plan"))
    db.init()
    before = (_settings_rows(), _query("SELECT * FROM projectsetting"))
    _restart()
    assert (_settings_rows(), _query("SELECT * FROM projectsetting")) == before
    assert _backups() == ["data.sqlite.v0.bak"]


def test_new_key_wins_over_old():
    _legacy(Setting(key="ui.tema", value="temna"), Setting(key="ui.theme", value="light"))
    db.init()
    assert settings.get("ui.theme") == "light"
    assert "ui.tema" not in _settings_rows()


def test_unknown_value_is_kept():
    _legacy(Setting(key="ui.tema", value="neznano"))
    db.init()
    assert _settings_rows()["ui.theme"] == "neznano"
    assert settings.get("ui.theme") == settings.definition("ui.theme").default


def test_chat_items_are_renamed():
    items = [{"id": "a0", "kind": "permission", "state": "caka"}, {"id": "a1", "kind": "action", "state": "ok",
                                                                   "bg": "tece"}]
    _legacy(_project(), ChatRecord(id=1, project_id=1, items=json.dumps(items)),
            ChatRecord(id=2, project_id=1, items="{not json"))
    db.init()
    rows = dict(_query("SELECT id, items FROM chatrecord"))
    assert [(i["state"], i.get("bg")) for i in json.loads(rows[1])] == [("pending", None), ("ok", "running")]
    assert rows[2] == "{not json"


def _permission_items() -> list[dict]:
    return [{"id": "p0", "kind": "permission", "state": "allowed", "output": "v tej seji"},  # sl-ok
            {"id": "p1", "kind": "permission", "state": "allowed", "output": "v tem projektu"},  # sl-ok
            {"id": "a0", "kind": "action", "state": "ok", "output": "v tej seji"}]  # sl-ok


def test_permission_notes_are_renamed():
    _legacy(_project(), ChatRecord(id=1, project_id=1, items=json.dumps(_permission_items())))
    db.init()
    items = json.loads(dict(_query("SELECT id, items FROM chatrecord"))[1])
    assert [i["output"] for i in items] == ["session", "project", "v tej seji"]  # sl-ok
    assert list(migrations.PERMISSION_NOTES.values()) == [chats.SESSION_NOTE, chats.PROJECT_NOTE]


def test_version_1_gets_permission_notes_renamed():
    """Data already at version 1 (states renamed) still gets the permission notes renamed, once."""
    path = paths.data_dir() / db.DB_NAME
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([Setting(key=migrations.VERSION_KEY, value="1"), _project(),
                         ChatRecord(id=1, project_id=1, items=json.dumps(_permission_items()))])
        session.commit()
    engine.dispose()
    db.init()
    items = json.loads(dict(_query("SELECT id, items FROM chatrecord"))[1])
    assert [i["output"] for i in items] == ["session", "project", "v tej seji"]  # sl-ok
    assert db.get_setting(migrations.VERSION_KEY) == str(migrations.DATA_VERSION)
    assert _backups() == ["data.sqlite.v1.bak"]


def test_backup_holds_old_rows():
    _legacy(Setting(key="ui.tema", value="otoki"))
    db.init()
    assert _settings_rows(paths.data_dir() / "data.sqlite.v0.bak") == {"ui.tema": "otoki"}


def test_legacy_db_file_is_moved():
    data = paths.data_dir()
    (data / "podatki.sqlite").write_bytes(b"db")
    (data / "podatki.sqlite-journal").write_bytes(b"")
    assert migrations.move_legacy_files(data) == data / "data.sqlite"
    assert sorted(p.name for p in data.iterdir()) == ["data.sqlite", "data.sqlite-journal"]


def test_other_legacy_files_are_moved():
    data = paths.data_dir()
    (data / "dnevnik.log").write_text("a", encoding="utf-8")
    (data / "dnevnik.log.1").write_text("b", encoding="utf-8")
    (data / "prilepljene-slike").mkdir()
    (data / "prilepljene-slike" / "x.png").write_bytes(b"png")
    (data / "pokazi-okno.zahteva").write_text("", encoding="utf-8")
    migrations.move_legacy_files(data)
    assert sorted(p.name for p in data.iterdir()) == ["app.log", "app.log.1", "pasted-images"]
    assert (data / "pasted-images" / "x.png").read_bytes() == b"png"


def test_existing_new_file_is_not_overwritten():
    data = paths.data_dir()
    (data / "podatki.sqlite").write_bytes(b"old")
    (data / "data.sqlite").write_bytes(b"new")
    assert migrations.move_legacy_files(data) == data / "data.sqlite"
    assert (data / "data.sqlite").read_bytes() == b"new"


def test_locked_legacy_file_keeps_old_name(monkeypatch):
    legacy = _legacy(Setting(key="ui.tema", value="otoki"))

    def locked(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", locked)
    assert migrations.move_legacy_files(paths.data_dir()) == legacy
    db.init()                                            # this start migrates in place
    assert settings.get("ui.theme") == "islands"
    assert not (paths.data_dir() / "data.sqlite").exists()


def test_failed_step_rolls_back(monkeypatch):
    _legacy(Setting(key="ui.tema", value="otoki"))

    def broken(_conn):
        raise RuntimeError("broken step")

    monkeypatch.setattr(migrations, "last_error", None)
    monkeypatch.setattr(migrations, "_rename_items", broken)
    db.init()                                            # does not raise
    assert _settings_rows() == {"ui.tema": "otoki"}      # no version row, nothing renamed
    assert migrations.last_error
    monkeypatch.undo()
    _restart()                                           # the next start migrates
    assert settings.get("ui.theme") == "islands"


async def test_start_screen_warns_after_failed_migration(user: User, monkeypatch):
    settings.set("app.first_run_done", True)
    monkeypatch.setattr(migrations, "last_error", "RuntimeError: broken step")
    await user.open("/")
    assert t("migration.failed") in user.notify.messages


def test_concurrent_start_migrates_once(monkeypatch):
    """Two starts at once: the second one migrates while the first is between its version check and its write
    transaction; the first reads the version again inside the transaction and does not run the steps again."""
    path = _legacy(Setting(key="ui.tema", value="otoki"))
    first, second = (create_engine(f"sqlite:///{path.as_posix()}") for _ in range(2))
    backup, steps, ran, second_found = migrations._backup, migrations._steps, [], []
    monkeypatch.setattr(migrations, "last_error", None)

    def backup_then_second_start(db_file: Path, version: int) -> None:
        backup(db_file, version)
        monkeypatch.setattr(migrations, "_backup", backup)
        second_found.append(migrations.migrate(second, path, existed=True))     # checked below: `migrate` catches

    monkeypatch.setattr(migrations, "_backup", backup_then_second_start)
    monkeypatch.setattr(migrations, "_steps", lambda conn, version: (ran.append(version), steps(conn, version)))
    assert migrations.migrate(first, path, existed=True) == migrations.DATA_VERSION
    assert migrations.migrate(first, path, existed=True) == migrations.DATA_VERSION     # a later start: nothing to do
    first.dispose()
    second.dispose()
    assert second_found == [0]
    assert ran == [0]
    assert migrations.last_error is None
    assert _backups() == ["podatki.sqlite.v0.bak"]
    assert _settings_rows(path)["ui.theme"] == "islands"


def test_reset_app_keeps_data_version():
    db.init()
    settings.set("ui.theme", "dark")
    settings.reset_app()
    assert _settings_rows() == {migrations.VERSION_KEY: str(migrations.DATA_VERSION)}
