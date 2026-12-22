"""Read-only browsing of an SQLite database (task 7): tables with row counts, rows by pages (search, sorting),
schema and SELECT queries.

The database is often in use (dev server, application, agent), so browsing never writes and never holds a lock:
- every read opens its own connection and closes it at once — an open connection would prevent renaming or deleting
  the file on Windows, and an unfinished read cursor stops a writer in rollback journal mode with "database is locked";
- the connection is `mode=ro` + `PRAGMA query_only`; a WAL database without a `-wal` journal (nobody writes) is also
  opened with `immutable=1`, because `mode=ro` alone would create and leave `-wal` and `-shm` next to it (they would
  show in the tree and in Git);
- a guard (`set_authorizer`) allows reading only: SELECT, reading columns, functions (except `load_extension`) and a
  few informational PRAGMAs — `ATTACH`/`VACUUM INTO` would otherwise create a new file even on a read-only database;
- a foreign schema does not call the application's functions (`trusted_schema = OFF`), a value is at most
  `MAX_VALUE_BYTES` long (`setlimit`; `hard_heap_limit` would apply to the whole process, also to the application's
  own database);
- every read has a deadline (`set_progress_handler`), the user can stop a query (`cancel`).
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from agenticworkspace.i18n import t

HEADER = b"SQLite format 3\x00"
PAGE_ROWS = 100
QUERY_ROWS = 1000
BROWSE_TIMEOUT_S = 5.0          # a page of rows with a match count
QUERY_TIMEOUT_S = 15.0          # a user query (also stopped by the button)
COUNT_TIMEOUT_S = 0.5           # counting the rows of one table in the table list …
COUNT_BUDGET_S = 3.0            # … and of all together; past the deadline the count stays unknown (None)
PAGE_COUNT_TIMEOUT_S = 2.0      # counting a page's matches (search); past the deadline "1–100" without "of N"
BUSY_TIMEOUT_S = 1.0            # a writer holds the lock (rollback journal): wait at most this long
MAX_VALUE_BYTES = 64 * 1024 * 1024      # one value (BLOB, text); larger → TOO_BIG instead of GBs of memory
_PROGRESS_STEPS = 1000

READ_ONLY = "db.error.read_only"
STOPPED = "db.error.stopped"
TOO_LONG = "db.error.too_long"
ONE_STATEMENT = "db.error.one_statement"
EMPTY_QUERY = "db.error.empty_query"
NO_TABLE = "db.error.no_table"
NO_COLUMN = "db.error.no_column"
TOO_BIG = "db.error.too_big"

_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
# PRAGMAs that only report (the argument is a table or index name, never a setting)
_INFO_PRAGMAS = {"table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo",
                 "foreign_key_list", "collation_list", "function_list", "module_list", "pragma_list",
                 "database_list", "compile_options"}
_DENIED_FUNCTIONS = {"load_extension", "fts3_tokenizer"}


class DbError(Exception):
    """A read error for the user (text in the interface language; SQLite errors stay in the original)."""


@dataclass(frozen=True)
class Table:
    name: str
    kind: Literal["table", "view"]
    rows: int | None                # None = counting did not finish in time


@dataclass(frozen=True)
class Grid:
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]
    total: int | None = None        # page: all matches (None = counting did not finish in time)
    offset: int = 0
    truncated: bool = False         # query: it returned more than `limit` rows


class _Connection(sqlite3.Connection):
    """A connection with a deadline (`deadline[0]`, monotonic time) read by `progress`; `_count` swaps it
    temporarily."""
    deadline: list[float]


def is_sqlite(path: str | Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(len(HEADER)) == HEADER
    except OSError:
        return False


def _stat(path: str | Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def signature(path: str | Path) -> tuple:
    """Time and size of the database and of the `-wal` journal (in WAL mode writing changes only the journal until a
    checkpoint)."""
    return _stat(path), _stat(f"{path}-wal")


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _uri(path: Path) -> str:
    """A `file:` URI for `sqlite3.connect(…, uri=True)`; `immutable=1` for a WAL database nobody writes to."""
    full = os.path.abspath(path).replace("\\", "/")
    if not full.startswith("/"):
        full = "/" + full       # C:/… → file:///C:/…; UNC (WSL) //server/… → file:////server/… (empty authority)
    try:
        with open(path, "rb") as f:
            head = f.read(20)
    except OSError as exc:
        raise DbError(t("db.error.open", reason=exc.strerror or exc)) from None
    wal = len(head) == 20 and head[18] == 2
    mode = "mode=ro&immutable=1" if wal and not os.path.exists(f"{path}-wal") else "mode=ro"
    return f"file://{quote(full, safe='/:')}?{mode}"


def _authorize(action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None) -> int:
    if action in _ALLOWED:
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _DENIED_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _INFO_PRAGMAS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _contains(value: Any, needle: str) -> bool:
    """Search in a cell: case-insensitive also for letters with diacritics (`casefold`), no wildcards; a BLOB never
    matches."""
    if value is None or isinstance(value, bytes):
        return False
    return needle in str(value).casefold()


@contextmanager
def _reading(path: str | Path, *, timeout_s: float, cancel: threading.Event | None = None
             ) -> Iterator[_Connection]:
    try:
        con = sqlite3.connect(_uri(Path(path)), uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None,
                              check_same_thread=False, factory=_Connection)     # `autocommit=` only since 3.12
    except sqlite3.Error as exc:
        raise DbError(t("db.error.open", reason=exc)) from None
    deadline = [time.monotonic() + timeout_s]

    def progress() -> int:
        return 1 if (cancel is not None and cancel.is_set()) or time.monotonic() > deadline[0] else 0

    try:
        con.text_factory = lambda b: b.decode("utf-8", "replace")
        con.execute("PRAGMA query_only = ON")       # settings before the guard: it would no longer allow them
        con.execute("PRAGMA trusted_schema = OFF")
        if hasattr(con, "setconfig"):               # Python 3.12+
            con.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        con.create_function("aw_contains", 2, _contains, deterministic=True)
        con.set_authorizer(_authorize)
        con.set_progress_handler(progress, _PROGRESS_STEPS)
        con.deadline = deadline
        yield con
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            if cancel is not None and cancel.is_set():
                raise DbError(t(STOPPED)) from None
            raise DbError(t(TOO_LONG, s=f"{timeout_s:g}")) from None
        raise DbError(_message(exc)) from None
    except sqlite3.DatabaseError as exc:
        raise DbError(_message(exc)) from None
    finally:
        con.close()


def _message(exc: sqlite3.Error) -> str:
    text = str(exc)
    if "not authorized" in text or "authorization denied" in text:
        return t(READ_ONLY)
    if "attempt to write a readonly database" in text:
        return t(READ_ONLY)
    if "string or blob too big" in text:
        return t(TOO_BIG, mb=MAX_VALUE_BYTES // (1024 * 1024))
    return text


def _fetch(con: sqlite3.Connection, sql: str, params: tuple | dict = ()) -> list[tuple]:
    cur = con.execute(sql, params)
    try:
        return cur.fetchall()
    finally:
        cur.close()


def _objects(con: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = _fetch(con, "SELECT name, type FROM sqlite_schema WHERE type IN ('table', 'view') "
                       "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'")
    return sorted(rows, key=lambda r: (r[1] != "table", r[0].casefold()))


def _count(con: _Connection, sql: str, params: tuple | dict, budget_s: float) -> int | None:
    """Counting with its own deadline (independent of the read deadline): past it returns None, not an error — the
    list and the page show without a count."""
    saved = con.deadline[0]
    con.deadline[0] = time.monotonic() + budget_s
    try:
        return _fetch(con, sql, params)[0][0]
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            return None
        raise
    finally:
        con.deadline[0] = saved


def tables(path: str | Path) -> list[Table]:
    """Tables, then views (alphabetically); without the internal `sqlite_*`. Row counts with a shared deadline."""
    out: list[Table] = []
    with _reading(path, timeout_s=COUNT_BUDGET_S + BROWSE_TIMEOUT_S) as con:
        budget_end = time.monotonic() + COUNT_BUDGET_S
        for name, kind in _objects(con):
            left = budget_end - time.monotonic()
            rows = None
            if left > 0:
                try:
                    rows = _count(con, f"SELECT count(*) FROM {quote_ident(name)}", (), min(left, COUNT_TIMEOUT_S))
                except sqlite3.Error:
                    rows = None              # e.g. a virtual table without its module: the name stays on the list
            out.append(Table(name, kind, rows))
    return out


def _columns(con: sqlite3.Connection, table: str) -> tuple[str, ...]:
    if table not in {name for name, _ in _objects(con)}:
        raise DbError(t(NO_TABLE, name=table))
    cur = con.execute(f"SELECT * FROM {quote_ident(table)} LIMIT 0")
    try:
        return tuple(d[0] for d in cur.description or ())
    finally:
        cur.close()


def page(path: str | Path, table: str, *, search: str = "", sort: str | None = None, desc: bool = False,
         offset: int = 0, limit: int = PAGE_ROWS) -> Grid:
    """One page of rows of a table or view. `search` looks in all columns (`_contains`), `sort` is a column name."""
    with _reading(path, timeout_s=BROWSE_TIMEOUT_S) as con:
        columns = _columns(con, table)
        if sort is not None and sort not in columns:
            raise DbError(t(NO_COLUMN, name=sort))
        where, params = "", {}
        needle = search.strip().casefold()
        if needle and columns:
            where = " WHERE " + " OR ".join(f"aw_contains({quote_ident(c)}, :n)" for c in columns)
            params = {"n": needle}
        order = f" ORDER BY {quote_ident(sort)} {'DESC' if desc else 'ASC'}" if sort is not None else ""
        source = f"FROM {quote_ident(table)}{where}"
        rows = _fetch(con, f"SELECT * {source}{order} LIMIT :limit OFFSET :offset",
                      {**params, "limit": limit, "offset": max(0, offset)})
        total = _count(con, f"SELECT count(*) {source}", params, PAGE_COUNT_TIMEOUT_S)
    return Grid(columns, rows, total, max(0, offset))


def schema(path: str | Path, table: str) -> str:
    """The CREATE statements of the table or view, then of its indexes and triggers (automatic indexes have no SQL)."""
    with _reading(path, timeout_s=BROWSE_TIMEOUT_S) as con:
        rows = _fetch(con, "SELECT sql FROM sqlite_schema WHERE tbl_name = ? AND sql IS NOT NULL ORDER BY "
                           "CASE type WHEN 'table' THEN 0 WHEN 'view' THEN 0 WHEN 'index' THEN 1 ELSE 2 END, name",
                      (table,))
    if not rows:
        raise DbError(t(NO_TABLE, name=table))
    return "\n\n".join(f"{sql.rstrip().rstrip(';')};" for (sql,) in rows)


def query(path: str | Path, sql: str, *, limit: int = QUERY_ROWS, cancel: threading.Event | None = None,
          timeout_s: float = QUERY_TIMEOUT_S) -> Grid:
    """A user query: a single one, read only (the guard); returns at most `limit` rows (`truncated`)."""
    if not sql.strip():
        raise DbError(t(EMPTY_QUERY))
    with _reading(path, timeout_s=timeout_s, cancel=cancel) as con:
        try:
            cur = con.execute(sql)
        except (sqlite3.ProgrammingError, sqlite3.Warning, ValueError) as exc:     # 3.11: Warning; NUL: ValueError
            if "one statement" in str(exc):
                raise DbError(t(ONE_STATEMENT)) from None
            raise DbError(str(exc)) from None
        try:
            columns = tuple(d[0] for d in cur.description or ())
            rows = cur.fetchmany(limit + 1)
        finally:
            cur.close()
    return Grid(columns, rows[:limit], len(rows[:limit]), 0, len(rows) > limit)
