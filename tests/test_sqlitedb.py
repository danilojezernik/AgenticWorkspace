"""Read-only browsing of an SQLite database (task 7): recognition by the header, tables with row counts, rows by
pages (search, sorting), schema, SELECT queries. The database opens read-only and without new files next to it
(`-wal`/`-shm` would show in the tree and in Git); every read opens its own connection and closes it."""
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from agenticworkspace.core import sqlitedb


def _db(path: Path, *, wal: bool = False) -> Path:
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE osebe(id INTEGER PRIMARY KEY, ime TEXT, starost INTEGER, slika BLOB);
        CREATE INDEX osebe_ime ON osebe(ime);
        CREATE TABLE [prazna "tabela"](x);
        CREATE VIEW odrasli AS SELECT ime FROM osebe WHERE starost >= 18;
        CREATE TRIGGER osebe_t AFTER INSERT ON osebe BEGIN SELECT 1; END;
    """)
    con.executemany("INSERT INTO osebe(ime, starost, slika) VALUES (?, ?, ?)", [
        ("Ana", 30, None), ("Žiga", 12, b"\x00\x01"), ("ČRT", 45, None), ("bojan", None, None)])
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path) -> Path:
    return _db(tmp_path / "podatki.sqlite")


def _files(path: Path) -> list[str]:
    return sorted(os.listdir(path.parent))


def test_recognizes_database_by_header(tmp_path, db) -> None:
    assert sqlitedb.is_sqlite(db)
    (tmp_path / "a.db").write_bytes(b"\x00\x01binarno")
    (tmp_path / "prazna.db").write_bytes(b"")
    assert not sqlitedb.is_sqlite(tmp_path / "a.db")
    assert not sqlitedb.is_sqlite(tmp_path / "prazna.db")
    assert not sqlitedb.is_sqlite(tmp_path / "ni.db")


def test_tables_with_row_counts(db) -> None:
    tables = sqlitedb.tables(db)
    assert [(t.name, t.kind, t.rows) for t in tables] == [
        ("osebe", "table", 4), ('prazna "tabela"', "table", 0), ("odrasli", "view", 2)]


def test_page_rows_in_insert_order(db) -> None:
    grid = sqlitedb.page(db, "osebe")
    assert grid.columns == ("id", "ime", "starost", "slika")
    assert [r[1] for r in grid.rows] == ["Ana", "Žiga", "ČRT", "bojan"]
    assert grid.total == 4 and grid.offset == 0
    assert grid.rows[1][3] == b"\x00\x01"


def test_page_with_offset_and_limit(db) -> None:
    grid = sqlitedb.page(db, "osebe", offset=1, limit=2)
    assert [r[0] for r in grid.rows] == [2, 3]
    assert grid.total == 4 and grid.offset == 1


def test_sorting(db) -> None:
    up = sqlitedb.page(db, "osebe", sort="starost")
    assert [r[2] for r in up.rows] == [None, 12, 30, 45]
    down = sqlitedb.page(db, "osebe", sort="starost", desc=True)
    assert [r[2] for r in down.rows] == [45, 30, 12, None]


def test_sorting_by_unknown_column(db) -> None:
    with pytest.raises(sqlitedb.DbError):
        sqlitedb.page(db, "osebe", sort='ime" DESC; --')


def test_search_all_columns_case_insensitive(db) -> None:
    """Search covers all columns; letter case is ignored also for letters with diacritics (SQLite `LIKE` cannot)."""
    assert [r[1] for r in sqlitedb.page(db, "osebe", search="črt").rows] == ["ČRT"]
    assert [r[1] for r in sqlitedb.page(db, "osebe", search="ŽIG").rows] == ["Žiga"]
    grid = sqlitedb.page(db, "osebe", search="4")             # age 45 and id 4
    assert sorted(r[0] for r in grid.rows) == [3, 4] and grid.total == 2
    assert sqlitedb.page(db, "osebe", search="%").rows == []  # no wildcards


def test_view_by_pages(db) -> None:
    grid = sqlitedb.page(db, "odrasli", sort="ime")
    assert grid.columns == ("ime",)
    assert [r[0] for r in grid.rows] == ["Ana", "ČRT"]


def test_unknown_table(db) -> None:
    with pytest.raises(sqlitedb.DbError, match="ni več"):
        sqlitedb.page(db, "manjka")


def test_table_schema_with_indexes_and_triggers(db) -> None:
    sql = sqlitedb.schema(db, "osebe")
    assert sql.startswith("CREATE TABLE osebe(")
    assert "CREATE INDEX osebe_ime ON osebe(ime);" in sql
    assert "CREATE TRIGGER osebe_t" in sql
    assert sqlitedb.schema(db, "odrasli").startswith("CREATE VIEW odrasli")


def test_query_select(db) -> None:
    grid = sqlitedb.query(db, "SELECT ime, starost FROM osebe WHERE starost > 18 ORDER BY ime")
    assert grid.columns == ("ime", "starost")
    assert grid.rows == [("Ana", 30), ("ČRT", 45)]
    assert not grid.truncated


def test_query_with_values_and_info_pragma(db) -> None:
    assert sqlitedb.query(db, "WITH c(x) AS (VALUES (1), (2)) SELECT x FROM c").rows == [(1,), (2,)]
    assert len(sqlitedb.query(db, "PRAGMA table_info(osebe)").rows) == 4
    assert len(sqlitedb.query(db, "SELECT * FROM pragma_index_list('osebe')").rows) == 1


def test_query_limits_rows(db) -> None:
    grid = sqlitedb.query(db, "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 50) "
                                "SELECT x FROM c", limit=10)
    assert len(grid.rows) == 10 and grid.truncated


@pytest.mark.parametrize("sql", [
    "INSERT INTO osebe(ime) VALUES ('x')",
    "UPDATE osebe SET ime = 'x'",
    "DELETE FROM osebe",
    "DROP TABLE osebe",
    "CREATE TABLE z(a)",
    "CREATE TEMP TABLE z(a)",
    "ATTACH 'druga.db' AS d",
    "VACUUM",
    "VACUUM INTO 'kopija.db'",
    "BEGIN",
    "PRAGMA query_only = OFF",
    "PRAGMA journal_mode = DELETE",
    "SELECT load_extension('x')",
])
def test_query_cannot_write(db, sql) -> None:
    pred = _files(db)
    with pytest.raises(sqlitedb.DbError, match="le branje"):
        sqlitedb.query(db, sql)
    assert _files(db) == pred
    assert sqlitedb.tables(db)[0].rows == 4


def test_query_errors(db) -> None:
    with pytest.raises(sqlitedb.DbError, match="no such table: x"):      # SQLite errors stay in the original
        sqlitedb.query(db, "SELECT * FROM x")
    with pytest.raises(sqlitedb.DbError, match="ena poizvedba"):
        sqlitedb.query(db, "SELECT 1; SELECT 2")
    with pytest.raises(sqlitedb.DbError, match="Vpiši poizvedbo"):
        sqlitedb.query(db, "  \n ")
    with pytest.raises(sqlitedb.DbError):                                 # NUL in text: ValueError in sqlite3
        sqlitedb.query(db, "SELECT 1\x00")


def _large(path: Path, row_count: int = 5000) -> Path:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t(a TEXT)")
    con.execute("CREATE VIEW v AS SELECT a FROM t WHERE a LIKE 'vrstica%'")    # no condition: a single OP_Count opcode
    con.executemany("INSERT INTO t VALUES (?)", [(f"vrstica {i}",) for i in range(row_count)])
    con.commit()
    con.close()
    return path


def test_page_without_count_when_count_exceeds_deadline(tmp_path, monkeypatch) -> None:
    path = _large(tmp_path / "velika.sqlite")
    monkeypatch.setattr(sqlitedb, "PAGE_COUNT_TIMEOUT_S", -1.0)    # already expired (monotonic on Windows: ~15 ms)
    grid = sqlitedb.page(path, "t", search="vrstica")
    assert len(grid.rows) == sqlitedb.PAGE_ROWS and grid.total is None       # rows yes, "of N" no


def test_view_count_past_deadline_is_unknown(tmp_path, monkeypatch) -> None:
    path = _large(tmp_path / "velika.sqlite")
    monkeypatch.setattr(sqlitedb, "COUNT_TIMEOUT_S", -1.0)
    assert [(t.name, t.rows) for t in sqlitedb.tables(path)] == [("t", 5000), ("v", None)]


def test_value_too_large(tmp_path, monkeypatch) -> None:
    path = tmp_path / "blob.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t(b BLOB)")
    con.execute("INSERT INTO t VALUES (?)", (b"x" * 5000,))
    con.commit()
    con.close()
    monkeypatch.setattr(sqlitedb, "MAX_VALUE_BYTES", 1000)
    with pytest.raises(sqlitedb.DbError, match="prevelika"):
        sqlitedb.page(path, "t")
    with pytest.raises(sqlitedb.DbError, match="prevelika"):
        sqlitedb.query(path, "SELECT zeroblob(2000)")


def test_foreign_view_does_not_call_app_functions(tmp_path) -> None:
    """`trusted_schema = OFF`: the schema (a view, a trigger) may call only harmless SQLite functions."""
    path = tmp_path / "pogled.sqlite"
    con = sqlite3.connect(path)
    con.create_function("aw_contains", 2, lambda _a, _b: 1)
    con.execute("CREATE TABLE t(a)")
    con.execute("INSERT INTO t VALUES ('x')")
    con.execute("CREATE VIEW v AS SELECT aw_contains(a, 'x') AS z FROM t")
    con.commit()
    con.close()
    with pytest.raises(sqlitedb.DbError, match="unsafe use"):
        sqlitedb.page(path, "v")


def test_wal_database_uri_is_read_only_too(tmp_path) -> None:
    path = _db(tmp_path / "wal.sqlite", wal=True)
    assert sqlitedb._uri(path).endswith("?mode=ro&immutable=1")
    assert sqlitedb._uri(_db(tmp_path / "navadna.sqlite")).endswith("?mode=ro")


def test_query_stopped_by_deadline(db) -> None:
    sql = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    start = time.monotonic()
    with pytest.raises(sqlitedb.DbError, match="predolgo"):
        sqlitedb.query(db, sql, timeout_s=0.3)
    assert time.monotonic() - start < 3


def test_query_stopped_by_user(db) -> None:
    sql = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT count(*) FROM c"
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    with pytest.raises(sqlitedb.DbError, match="Ustavljeno"):
        sqlitedb.query(db, sql, cancel=stop, timeout_s=30)


def test_browsing_does_not_lock_database(db) -> None:
    """Another program may write while browsing; the connection closes after every read (otherwise Windows does not
    allow renaming or deleting the file)."""
    sqlitedb.page(db, "osebe", limit=1)
    sqlitedb.query(db, "SELECT * FROM osebe")
    con = sqlite3.connect(db, timeout=0)
    con.execute("INSERT INTO osebe(ime) VALUES ('Eva')")
    con.commit()
    con.close()
    db.rename(db.with_name("drugo.sqlite"))


@pytest.mark.parametrize("wal", [False, True])
def test_reading_creates_no_files(tmp_path, wal) -> None:
    db = _db(tmp_path / "b.db", wal=wal)
    pred = _files(db)
    sqlitedb.tables(db)
    sqlitedb.page(db, "osebe", search="a", sort="ime")
    sqlitedb.schema(db, "osebe")
    sqlitedb.query(db, "SELECT * FROM osebe")
    assert _files(db) == pred


def test_wal_sees_new_rows_while_writing(tmp_path) -> None:
    db = _db(tmp_path / "b.db", wal=True)
    writer = sqlite3.connect(db)
    writer.execute("INSERT INTO osebe(ime) VALUES ('Eva')")
    writer.commit()
    try:
        assert sqlitedb.tables(db)[0].rows == 5
    finally:
        writer.close()


def test_path_with_special_characters(tmp_path) -> None:
    folder = tmp_path / "Moja mapa #1 &č%20"
    folder.mkdir()
    db = _db(folder / "b.sqlite")
    assert sqlitedb.tables(db)[0].rows == 4


def test_unc_path(tmp_path) -> None:
    """A project in WSL is on a UNC path (`\\\\wsl.localhost\\…`): the URI needs an empty authority (`file:////…`)."""
    db = _db(tmp_path / "b.sqlite")
    unc = Path(rf"\\localhost\{str(db)[0]}$" + str(db)[2:])
    if not unc.exists():
        pytest.skip("skupna raba \\\\localhost\\C$ ni na voljo")
    assert sqlitedb._uri(unc).startswith("file:////localhost/")
    assert sqlitedb.tables(unc)[0].rows == 4


def test_text_with_invalid_utf8(tmp_path) -> None:
    db = tmp_path / "b.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t(a TEXT)")
    con.execute("INSERT INTO t VALUES (CAST(x'41ff42' AS TEXT))")
    con.commit()
    con.close()
    assert sqlitedb.page(db, "t").rows == [("A\ufffdB",)]


def test_not_a_database(tmp_path) -> None:
    path = tmp_path / "a.db"
    path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 200)
    with pytest.raises(sqlitedb.DbError):
        sqlitedb.tables(path)


def test_signature_also_follows_wal_journal(tmp_path) -> None:
    db = _db(tmp_path / "b.db", wal=True)
    pred = sqlitedb.signature(db)
    writer = sqlite3.connect(db)
    writer.execute("INSERT INTO osebe(ime) VALUES ('Eva')")
    writer.commit()
    try:
        assert sqlitedb.signature(db) != pred
    finally:
        writer.close()
