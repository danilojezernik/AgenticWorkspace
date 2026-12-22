"""SQLite database view in a file tab (task 7): instead of "A binary file cannot be edited" tables with row counts on
the left, "Rows · Schema · Query" on the right; the database is opened read-only and follows changes on disk."""
import asyncio
import sqlite3
import threading

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.core import sqlitedb
from agenticworkspace.i18n import t
from agenticworkspace.projects import service
from agenticworkspace.ui.components import db_view
from agenticworkspace.ui.components.db_view import DbTable, DbView
from agenticworkspace.ui.components.editor_tab import EditorTab
from conftest import wait_until


def _fill(path, row_count: int = 4) -> None:
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE osebe(id INTEGER PRIMARY KEY, ime TEXT, opis TEXT, slika BLOB);
        CREATE TABLE prazna(x);
        CREATE VIEW imena AS SELECT ime FROM osebe;
    """)
    names = ["Ana", "Žiga", "Črt", "Bojan"]
    con.executemany("INSERT INTO osebe(ime, opis, slika) VALUES (?, ?, ?)",
                    [(names[i % 4] + ("" if i < 4 else str(i)), "x" * 300 if i == 0 else None,
                      b"\x00\x01" if i == 1 else None) for i in range(row_count)])
    con.commit()
    con.close()


@pytest.fixture
def ctx(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Projekt"
    root.mkdir()
    _fill(root / "podatki.sqlite")
    _fill(root / "velika.db", 250)
    (root / "binarno.bin").write_bytes(b"\x00\x01\x02")
    return service.open_project(str(root))


async def _tab(user: User, ctx, rel: str, path: str) -> EditorTab:
    created: list[EditorTab] = []

    @ui.page(path)
    async def page() -> None:
        tabs = ui.tabs()
        panels = ui.tab_panels(tabs)
        tab = EditorTab(ctx, rel, tabs, panels, "darcula", on_close=lambda _e: None, on_state=lambda: None)
        created.append(tab)
        await tab.load()

    await user.open(path)
    await wait_until(lambda: bool(created) and (created[0].db is None or created[0].db.grid is not None))
    return created[0]


def _rows(table: DbTable) -> list[list[str]]:
    return [[c[0] for c in r] for r in table.props["rows"]]


async def test_db_from_tree_opens_view(user: User, ctx) -> None:
    await user.open("/work")
    user.find(marker="tree:podatki.sqlite").click()
    await wait_until(lambda: bool(user.find(marker="db").elements))
    assert not any(isinstance(e, ui.codemirror) and "editor-menu" in e._markers
                   for e in user.client.elements.values())
    await user.should_see("samo za branje")
    await user.should_not_see("Binarne datoteke")
    await user.should_see("Tabele")
    await user.should_see("Pogledi")
    assert user.find(marker="db-refresh").elements


async def test_tables_with_row_counts_and_first_page(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_tables")
    view = tab.db
    assert view is not None and view.table == "osebe"
    assert [(t.name, t.rows) for t in view.tables] == [("osebe", 4), ("prazna", 0), ("imena", 4)]
    row = user.find(marker="db-table:osebe").elements.pop()
    assert row.props["aria-pressed"] == "true"
    rows = _rows(view.rows_table)
    assert [r[1] for r in rows] == ["Ana", "Žiga", "Črt", "Bojan"]
    assert rows[0][2].endswith("…") and len(rows[0][2]) == db_view.CELL_CHARS + 1
    assert rows[1][3] == "BLOB · 2 B" and rows[0][3] == "NULL"
    assert view.rows_table.props["nums"] == [True, False, False, False]
    assert view.pager.text == "1–4 od 4"
    assert not view.prev_btn.enabled and not view.next_btn.enabled
    assert not tab.save_btn.visible


async def test_binary_file_keeps_message(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "binarno.bin", "/_t_db_binary")
    assert tab.db is None
    await user.should_see("Binarne datoteke")


async def test_choosing_empty_table(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_empty")
    user.find(marker="db-table:prazna").click()
    await wait_until(lambda: tab.db.table == "prazna" and tab.db.grid.columns == ("x",))
    await user.should_see(t(db_view.EMPTY_TABLE))
    assert not tab.db.rows_table.visible
    assert user.find(marker="db-table:prazna").elements.pop().props["aria-pressed"] == "true"


async def test_pages(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "velika.db", "/_t_db_pages")
    view = tab.db
    assert view.pager.text == "1–100 od 250" and view.next_btn.enabled
    user.find(marker="db-next").click()
    await wait_until(lambda: view.pager.text == "101–200 od 250")
    assert view.rows_table.props["offset"] == 100 and view.prev_btn.enabled
    user.find(marker="db-next").click()
    await wait_until(lambda: view.pager.text == "201–250 od 250")
    assert not view.next_btn.enabled
    user.find(marker="db-prev").click()
    await wait_until(lambda: view.pager.text == "101–200 od 250")


async def test_search_and_sort(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_search")
    view = tab.db
    user.find(marker="db-search").type("ŽIG")
    await wait_until(lambda: view.search == "ŽIG" and view.grid.total == 1)
    assert [r[1] for r in _rows(view.rows_table)] == ["Žiga"]
    user.find(marker="db-search").clear()
    user.find(marker="db-search").type("nič takega")
    await wait_until(lambda: view.search == "nič takega" and view.grid.total == 0)
    await user.should_see("Ni vrstic z »nič takega«.")
    user.find(marker="db-search").clear()
    await wait_until(lambda: view.search == "" and view.grid.total == 4)
    user.find(marker="db-rows").trigger("sort", {"col": 1})
    await wait_until(lambda: view.sort == "ime" and not view.desc)
    assert [r[1] for r in _rows(view.rows_table)] == ["Ana", "Bojan", "Črt", "Žiga"]
    assert view.rows_table.props["sortCol"] == 1
    user.find(marker="db-rows").trigger("sort", {"col": 1})
    await wait_until(lambda: view.desc)
    assert [r[1] for r in _rows(view.rows_table)][0] == "Žiga"


async def test_schema(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_schema")
    view = tab.db
    await view.set_mode("schema")
    await wait_until(lambda: view.schema_cm.value.startswith("CREATE TABLE osebe("))
    assert not view.schema_cm.enabled
    assert view.schema_pane.visible and not view.rows_pane.visible and not view.rows_tools.visible
    user.find(marker="db-table:imena").click()
    await wait_until(lambda: view.schema_cm.value.startswith("CREATE VIEW imena"))


async def test_query(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_query")
    view = tab.db
    await view.set_mode("query")
    assert view.query_cm.value == 'SELECT * FROM "osebe" LIMIT 100;'
    assert view.query_tools.visible and not view.rows_tools.visible
    assert not view.query_table.visible                 # the empty header is not shown until the first query
    await view.run_query()
    assert view.result is not None and len(view.result.rows) == 4
    assert view.status.text.startswith("4 vrstice · ")
    assert view.query_table.visible
    user.find(marker="db-table:prazna").click()
    await wait_until(lambda: view.query_cm.value == 'SELECT * FROM "prazna" LIMIT 100;')
    view.query_cm.set_value("DELETE FROM osebe")
    await view.run_query()
    await user.should_see(t(sqlitedb.READ_ONLY))
    assert not view.query_table.visible
    assert sqlitedb.tables(tab.path)[0].rows == 4
    view.query_cm.set_value("SELECT ime FROM osebe WHERE 0")
    await view.run_query()
    await user.should_see(t(db_view.NO_RESULT))
    assert view.status.text.startswith("0 vrstic")


async def test_own_template_stays_on_table_choice(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_template")
    view = tab.db
    await view.set_mode("query")
    view.query_cm.set_value("SELECT count(*) FROM osebe")
    await view.select("prazna")
    assert view.query_cm.value == "SELECT count(*) FROM osebe"


async def test_value_dialog(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_value")
    user.find(marker="db-rows").trigger("open", {"row": 0, "col": 2})
    await wait_until(lambda: bool(user.find(marker="db-value-text").elements))
    text = user.find(marker="db-value-text").elements.pop()
    assert text.text == "x" * 300
    await user.should_see("opis · vrstica 1")
    assert tab.db is not None


async def test_change_on_disk_refreshes(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_disk")
    view = tab.db
    con = sqlite3.connect(tab.path)
    con.execute("INSERT INTO osebe(ime) VALUES ('Eva')")
    con.commit()
    con.close()
    await tab.check_external()
    assert view.tables[0].rows == 5
    assert view.pager.text == "1–5 od 5"
    sig = view.sig
    await tab.check_external()                 # without a change nothing is read again
    assert view.sig is sig


async def test_deleted_db_shows_error(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_deleted")
    tab.path.unlink()
    await tab.check_external()
    await user.should_see("Baze ni mogoče odpreti")
    assert tab.db.tables == []


async def test_closing_stops_query(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_close")
    view: DbView = tab.db
    view._cancel = cancel = threading.Event()
    tab.dispose()
    assert view.closed and cancel.is_set()


async def test_list_refresh_during_search_not_discarded(user: User, ctx) -> None:
    """A search while the table list is being read must not discard the new list (the signature is already updated)."""
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_concurrent")
    view = tab.db
    con = sqlite3.connect(tab.path)
    con.execute("INSERT INTO osebe(ime) VALUES ('Eva')")
    con.commit()
    con.close()
    task = asyncio.create_task(view.refresh())
    await asyncio.sleep(0)                          # refresh waits for the table list in a thread
    await view._apply_search("Eva")
    await task
    assert view.tables[0].rows == 5
    assert view.search == "Eva" and view.grid.total == 1


async def test_two_concurrent_loads_do_not_duplicate_view(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_twice")
    await asyncio.gather(tab.load(), tab.load())
    assert len(user.find(marker="db").elements) == 1
    assert len(user.find(marker="db-refresh").elements) == 1


async def test_db_replaced_with_text_opens_as_text(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_text")
    tab.path.write_text("SELECT 1;\n", encoding="utf-8")
    await tab.check_external()
    assert tab.db is None and tab.editor is not None
    assert tab.editor.value == "SELECT 1;\n"
    await user.should_not_see(marker="db-refresh")


async def test_table_list_is_limited(user: User, ctx, monkeypatch) -> None:
    monkeypatch.setattr(db_view, "SIDE_ROWS", 1)
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_limited")
    assert user.find(marker="db-table:osebe").elements
    await user.should_not_see(marker="db-table:prazna")
    await user.should_see("… in še 1")
    assert len(tab.db.tables) == 3              # the data stays whole, only the drawing is limited


async def test_stopped_query_is_not_error(user: User, ctx, monkeypatch) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_stopped")
    view = tab.db

    def stopped(*_a, **_k):
        raise sqlitedb.DbError(t(sqlitedb.STOPPED))

    monkeypatch.setattr(sqlitedb, "query", stopped)
    await view.set_mode("query")
    await view.run_query()
    assert view.status.text == t(sqlitedb.STOPPED)
    await user.should_not_see(marker="db-error")


async def test_template_follows_table_chosen_in_other_mode(user: User, ctx) -> None:
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_template2")
    view = tab.db
    await view.set_mode("query")
    await view.set_mode("rows")
    await view.select("prazna")
    await view.set_mode("query")
    assert view.query_cm.value == 'SELECT * FROM "prazna" LIMIT 100;'


async def test_ctrl_c_copies_active_cell(user: User, ctx, monkeypatch) -> None:
    """On Ctrl+C `db_table.js` emits "copy" with the active cell; the value is the same as in the "Value" dialog."""
    copied: list[str] = []
    monkeypatch.setattr(ui.clipboard, "write", copied.append)
    tab = await _tab(user, ctx, "podatki.sqlite", "/_t_db_ctrl_c")
    view = tab.db
    user.find(marker="db-rows").trigger("copy", {"row": 1, "col": 1})
    user.find(marker="db-rows").trigger("copy", {"row": 0, "col": 2})       # the whole value, not "x…"
    user.find(marker="db-rows").trigger("copy", {"row": 9, "col": 0})       # outside the page: nothing
    assert copied == ["Žiga", "x" * 300]
    await user.should_see("Kopirano: ime · vrstica 2")
    await view.set_mode("query")
    view.query_cm.set_value("SELECT 7 AS n")
    await view.run_query()
    user.find(marker="db-result").trigger("copy", {"row": 0, "col": 0})
    assert copied[-1] == "7"


async def test_copy_takes_shown_value(user: User, ctx, monkeypatch) -> None:
    copied: list[str] = []
    monkeypatch.setattr(db_view, "VALUE_CHARS", 100)
    monkeypatch.setattr(ui.clipboard, "write", copied.append)
    await _tab(user, ctx, "podatki.sqlite", "/_t_db_copy")
    user.find(marker="db-rows").trigger("open", {"row": 0, "col": 2})
    await wait_until(lambda: bool(user.find(marker="db-value-copy").elements))
    user.find(marker="db-value-copy").click()
    assert copied == ["x" * 100]                  # not whole values (can be several MB) over the connection


def test_cells() -> None:
    assert db_view.cell(None) == ["NULL", "n"]
    assert db_view.cell(3) == ["3", "#"]
    assert db_view.cell(1.5) == ["1.5", "#"]
    assert db_view.cell(b"\x00" * 2048) == ["BLOB · 2,0 kB", "b"]
    assert db_view.cell("a\nb\tc") == ["a ↵ b c", ""]
    assert db_view.cell("x" * 250)[0] == "x" * 200 + "…"


def test_value_blob_and_long_text() -> None:
    text, note = db_view.full_text(b"AB\x00" * 600)
    assert text.splitlines()[0].startswith("00000000  41 42 00 41")
    assert text.splitlines()[0].endswith("AB.AB.AB.AB.AB.A")
    assert len(text.splitlines()) == 64
    assert note == "BLOB · 1,8 kB — prikazanih prvih 1.024 bajtov"
    text, note = db_view.full_text("y" * (db_view.VALUE_CHARS + 5))
    assert len(text) == db_view.VALUE_CHARS and "100.005" in note
    assert db_view.full_text(None) == ("NULL", None)


def test_counter_texts() -> None:
    assert db_view.number(1234567) == "1.234.567" and db_view.number(None) == "?"
    assert db_view.pager_text(0, 0, 0) == ""
    assert db_view.pager_text(100, 100, None) == "101–200"
    assert db_view.rows_text(1, False) == "1 vrstica"
    assert db_view.rows_text(2, False) == "2 vrstici"
    assert db_view.rows_text(1000, True) == "Prikazanih prvih 1.000 vrstic"
