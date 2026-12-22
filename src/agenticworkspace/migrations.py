"""Migrations of the user's stored data between app versions.

The data version lives in the `Setting` row `app.data_version` (missing = 0). `db.init()` moves files of older
versions in the data folder (`move_legacy_files`), opens the database and calls `migrate` before anything reads a
setting. A new version is a new step here plus a test in `tests/test_migrations.py`.

Version 1 (phase 3, English code): setting keys and choice values, environment setting suffixes, chat item states
and the input keys of user items, and the data-folder file names.
Version 2: the duration note (`output`) of allowed permission items, missed by version 1.

`migrate` never raises: a failed step rolls the whole migration back, the error goes to the log and to `last_error`
(the start screen shows a warning once) and the next start tries again. The data stay in the database and in the
backup `<db>.v<version>.bak` made before the first migration."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
from pathlib import Path

from sqlalchemy.engine import Engine

from agenticworkspace import single_instance

log = logging.getLogger("agenticworkspace.migrations")

DATA_VERSION = 2
VERSION_KEY = "app.data_version"
DB_NAME = "data.sqlite"
LEGACY_DB_NAME = "podatki.sqlite"  # sl-ok
_DB_SIDE_FILES = ("-journal", "-wal", "-shm")

# Keys of `Setting` and `ProjectSetting` rows: old → new.
SETTING_KEYS: dict[str, str] = {
    "ui.tema": "ui.theme",  # sl-ok
    "ui.pisava_velikost": "ui.font_size",  # sl-ok
    "ui.pisava_koda": "ui.code_font",  # sl-ok
    "ui.gostota": "ui.density",  # sl-ok
    "zagon.obnasanje": "startup.behavior",  # sl-ok
    "zagon.ob_prijavi": "startup.at_login",  # sl-ok
    "ui.nedavni_prikaz": "ui.show_recent",  # sl-ok
    "ui.levi_pogled": "ui.left_view",  # sl-ok
    "ui.panel.levi.viden": "ui.panel.left.visible",  # sl-ok
    "ui.panel.levi.sirina": "ui.panel.left.width",  # sl-ok
    "ui.panel.desni.viden": "ui.panel.right.visible",  # sl-ok
    "ui.panel.desni.sirina": "ui.panel.right.width",  # sl-ok
    "ui.panel.spodnji.viden": "ui.panel.bottom.visible",  # sl-ok
    "ui.panel.spodnji.visina": "ui.panel.bottom.height",  # sl-ok
    "ui.panel.spodnji.pogled": "ui.panel.bottom.view",  # sl-ok
    "projekti.mapa_klonov": "projects.clone_folder",  # sl-ok: old stored value
    "projekt.izkljucene_mape": "project.excluded_folders",  # sl-ok: old stored value
    "projekt.zadnji": "project.last",  # sl-ok: old stored value
    "projekti.odprti": "projects.open",  # sl-ok: old stored value
    "git.osvezevanje_s": "git.refresh_s",  # sl-ok
    "git.commit_naslov": "git.commit_title",  # sl-ok
    "git.commit_opis": "git.commit_body",  # sl-ok
    "github.protokol_klona": "github.clone_protocol",  # sl-ok
    "agent.privzeti": "agent.default",  # sl-ok
    "agent.terminal_ob_zagonu": "agent.terminal_on_start",  # sl-ok
    "pogovor.sirina": "chat.width",  # sl-ok
    "pogovor.dogajanje": "chat.activity",  # sl-ok
    "pogovor.zaupaj_projektu": "chat.trust_project",  # sl-ok
    "pogovor.nacin": "chat.mode",  # sl-ok
    "terminal.lupina": "terminal.shell",  # sl-ok
    "terminal.pisava_velikost": "terminal.font_size",  # sl-ok
    "terminal.zgodovina_vrstic": "terminal.scrollback",  # sl-ok
    "terminal.mapa": "terminal.folder",  # sl-ok
    "terminal.ob_zapiranju": "terminal.on_close",  # sl-ok
    "app.prvi_zagon_opravljen": "app.first_run_done",  # sl-ok
}
# Environment settings are stored as `env.<env_key>.<suffix>`; `env_key` may hold dots (`wsl:Ubuntu-22.04`).
ENV_SUFFIXES: dict[str, str] = {"git.pot": "git.path", "claude.pot": "claude.path", "codex.pot": "codex.path"}  # sl-ok
# Stored choice values by the *new* key: old → new.
SETTING_VALUES: dict[str, dict[str, str]] = {
    "ui.theme": {"sistem": "system", "svetla": "light", "temna": "dark", "otoki": "islands",  # sl-ok
                 "grafit": "graphite", "polnoc": "midnight", "kontrast": "contrast", "pesek": "sand"},  # sl-ok
    "ui.density": {"kompaktna": "compact", "udobna": "comfortable"},  # sl-ok
    "startup.behavior": {"zacetni_zaslon": "start_screen", "zadnji_projekt": "last_project"},  # sl-ok
    "ui.left_view": {"projekt": "project"},  # sl-ok: old stored value
    "agent.terminal_on_start": {"sredina": "center", "spodaj": "bottom"},  # sl-ok
    "chat.width": {"ozko": "narrow", "srednje": "medium", "siroko": "wide", "polno": "full"},  # sl-ok
    "terminal.folder": {"projekt": "project", "domaca": "home"},  # sl-ok: old stored value
    "terminal.on_close": {"vprasaj": "ask", "koncaj": "end"},  # sl-ok
}
# `ChatRecord.items`: the `state` and `bg` of every item, the `input` keys of user items.
ITEM_STATES: dict[str, str] = {
    "tece": "running", "napaka": "error",  # sl-ok: old stored value
    "zavrnjeno": "denied", "caka": "pending", "dovoljeno": "allowed",  # sl-ok
    "odgovorjeno": "answered", "zaupano": "trusted", "nezaupano": "untrusted", "preklicano": "canceled",  # sl-ok
}
ITEM_BG: dict[str, str] = {
    "tece": "running", "napaka": "error", "ustavljeno": "stopped"}  # sl-ok: old stored value
ITEM_INPUT_KEYS: dict[str, str] = {"slike": "images", "med_delom": "mid_turn"}  # sl-ok
# `output` of permission items: how long an allowed permission applies (`chat.session.SESSION_NOTE/PROJECT_NOTE`).
PERMISSION_NOTES: dict[str, str] = {
    "v tej seji": "session", "v tem projektu": "project"}  # sl-ok: old stored value
# Other files of the data folder: old → new name (moved only when the new one does not exist yet).
_FILES: dict[str, str] = {"prilepljene-slike": "pasted-images"}  # sl-ok
_LOG_OLD, _LOG_NEW = "dnevnik.log", "app.log"  # sl-ok
# A request never taken (its instance ended). Safe only because `db.init` runs after `app._defer_to_running`: by then
# no other instance runs that could still take it.
_DELETED = (single_instance.LEGACY_SHOW_REQUEST,)

last_error: str | None = None


def _replace_all(moves: list[tuple[Path, Path]]) -> None:
    """Moves every pair or none: on an error the pairs already moved go back."""
    done: list[tuple[Path, Path]] = []
    try:
        for src, dst in moves:
            os.replace(src, dst)
            done.append((src, dst))
    except OSError:
        for src, dst in reversed(done):
            with contextlib.suppress(OSError):
                os.replace(dst, src)
        raise


def _move_other_files(data_dir: Path) -> None:
    """Log, pasted images and the show-window request: best effort, never raises."""
    moves = [(data_dir / old, data_dir / new) for old, new in _FILES.items()]
    moves += [(p, data_dir / (_LOG_NEW + p.name[len(_LOG_OLD):])) for p in data_dir.glob(f"{_LOG_OLD}*")]
    for src, dst in moves:
        if src.exists() and not dst.exists():
            try:
                os.replace(src, dst)
            except OSError:
                log.warning("Cannot rename %s to %s.", src, dst.name, exc_info=True)
    for name in _DELETED:
        with contextlib.suppress(OSError):
            (data_dir / name).unlink(missing_ok=True)


def move_legacy_files(data_dir: Path) -> Path:
    """Renames files of older versions in the data folder; returns the database file to open. The database keeps
    its old name when it cannot be moved (e.g. a running older instance holds it): this start migrates it in place and
    the next start tries the move again."""
    _move_other_files(data_dir)
    target, legacy = data_dir / DB_NAME, data_dir / LEGACY_DB_NAME
    if not legacy.exists():
        return target
    if target.exists():
        log.warning("Both %s and %s exist; %s is used and the old file is kept.", DB_NAME, LEGACY_DB_NAME, DB_NAME)
        return target
    moves = [(legacy, target)] + [(data_dir / (LEGACY_DB_NAME + s), data_dir / (DB_NAME + s)) for s in _DB_SIDE_FILES
                                  if (data_dir / (LEGACY_DB_NAME + s)).exists()]
    try:
        _replace_all(moves)
    except OSError:
        log.warning("Cannot rename %s to %s; the old name is used this time.", LEGACY_DB_NAME, DB_NAME, exc_info=True)
        return legacy
    return target


def _version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (VERSION_KEY,)).fetchone()
    try:
        return int(row[0]) if row else 0
    except ValueError:
        return 0


def _backup(db_file: Path, version: int) -> None:
    """Copy of the database before its first migration (`<db>.v<version>.bak`); a copy made by another start stays."""
    target = db_file.with_name(f"{db_file.name}.v{version}.bak")
    if target.exists():
        return
    temporary = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    with contextlib.closing(sqlite3.connect(db_file, timeout=5)) as src, \
            contextlib.closing(sqlite3.connect(temporary)) as dst:
        src.backup(dst)
    try:
        os.rename(temporary, target)             # Windows: fails when another start made the copy meanwhile
    except OSError:
        temporary.unlink(missing_ok=True)


def _new_key(key: str) -> str:
    if key in SETTING_KEYS:
        return SETTING_KEYS[key]
    if key.startswith("env."):
        for old, new in ENV_SUFFIXES.items():
            if key.endswith(f".{old}") and len(key) > len(f"env..{old}"):
                return key[:-len(old)] + new
    return key


def _rename_rows(conn: sqlite3.Connection, table: str, id_columns: tuple[str, ...] = ()) -> None:
    """Renames keys and values of one settings table; where the new key already has a row, the new row wins."""
    columns = ", ".join((*id_columns, "key", "value"))
    where = " AND ".join(f"{c} = ?" for c in (*id_columns, "key"))
    for *ids, key, value in conn.execute(f"SELECT {columns} FROM {table}").fetchall():
        new_key = _new_key(key)
        new_value = SETTING_VALUES.get(new_key, {}).get(value, value)
        if new_key != key:
            if conn.execute(f"SELECT 1 FROM {table} WHERE {where}", (*ids, new_key)).fetchone():
                conn.execute(f"DELETE FROM {table} WHERE {where}", (*ids, key))
            else:
                conn.execute(f"UPDATE {table} SET key = ?, value = ? WHERE {where}", (new_key, new_value, *ids, key))
        elif new_value != value:
            conn.execute(f"UPDATE {table} SET value = ? WHERE {where}", (new_value, *ids, key))


def _rename_settings(conn: sqlite3.Connection) -> None:
    _rename_rows(conn, "setting")
    _rename_rows(conn, "projectsetting", ("project_id",))


def _rename_item(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    changed = False
    for field, table in (("state", ITEM_STATES), ("bg", ITEM_BG)):
        value = item.get(field)
        if isinstance(value, str) and value in table:
            item[field] = table[value]
            changed = True
    data = item.get("input")
    if item.get("kind") == "user" and isinstance(data, dict) and ITEM_INPUT_KEYS.keys() & data.keys():
        item["input"] = {ITEM_INPUT_KEYS.get(k, k): v for k, v in data.items()}
        changed = True
    note = item.get("output")
    if item.get("kind") == "permission" and isinstance(note, str) and note in PERMISSION_NOTES:
        item["output"] = PERMISSION_NOTES[note]
        changed = True
    return changed


def _rename_items(conn: sqlite3.Connection) -> None:
    """Item values of saved chats (only old values change, so a second run is harmless); a record that is not a
    JSON list stays as it is."""
    for record_id, raw in conn.execute("SELECT id, items FROM chatrecord").fetchall():
        try:
            items = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(items, list) and any([_rename_item(item) for item in items]):     # a list: every item
            conn.execute("UPDATE chatrecord SET items = ? WHERE id = ?",
                         (json.dumps(items, ensure_ascii=False), record_id))


def _steps(conn: sqlite3.Connection, version: int) -> None:
    if version < 1:
        _rename_settings(conn)
    if version < 2:
        _rename_items(conn)


def migrate(engine: Engine, db_file: Path, *, existed: bool) -> int:
    """Brings the stored data to `DATA_VERSION`; returns the version found. The version is read again inside the
    write transaction (`BEGIN IMMEDIATE`), so of two starts at the same time only the first migrates."""
    global last_error
    raw = engine.raw_connection()
    conn: sqlite3.Connection = raw.driver_connection
    isolation = conn.isolation_level
    version = 0
    try:
        version = _version(conn)
        if version >= DATA_VERSION:
            return version
        if existed:
            _backup(db_file, version)
        conn.isolation_level = None                     # transactions by hand
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = _version(conn)
            if version < DATA_VERSION:
                _steps(conn, version)
                conn.execute("INSERT OR REPLACE INTO setting (key, value) VALUES (?, ?)",
                             (VERSION_KEY, str(DATA_VERSION)))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    except Exception as exc:
        log.exception("Data migration from version %s failed; the next start tries again.", version)
        last_error = f"{type(exc).__name__}: {exc}"
    finally:
        conn.isolation_level = isolation
        raw.close()
    return version
