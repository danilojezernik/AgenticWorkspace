"""SQLite database view in a file tab (task 7): tables and views with row counts on the left, the switch
"Rows · Schema · Query" on the right. The database is opened read-only (`core.sqlitedb`: each read its own connection,
deadline, guard). Reading runs in a thread (`run.io_bound`); an answer that arrives after a newer load is discarded
(`_gen`).

The host (`EditorTab`) builds the view in the tab body and the Refresh button in the file row (`tools`); when the file
changes on disk (`check_external`: the database or its `-wal` journal) the list and the current page are read again."""
from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from nicegui import background_tasks, run, ui

from agenticworkspace import i18n
from agenticworkspace.core import sqlitedb
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components import theme, toast
from agenticworkspace.ui.components.dialogs import dialog_card
from agenticworkspace.ui.components.editor_tab import format_size

Mode = Literal["rows", "schema", "query"]
MODES: dict[str, str] = {"rows": "db.view.mode.rows", "schema": "db.view.mode.schema", "query": "db.view.mode.query"}
CELL_CHARS = 200                # table cell; the "Value" dialog shows the whole value (double click, Enter)
VALUE_CHARS = 100_000           # "Value" dialog: text
BLOB_BYTES = 1024               # "Value" dialog: hex dump of the start of a BLOB
SEARCH_DELAY_S = 0.3
SIDE_ROWS = 500                 # rows per group in the table list (100,000 tables would freeze the drawing)
REFRESH_LABEL = "db.view.refresh"
NO_TABLES = "db.view.no_tables"
EMPTY_TABLE = "db.view.empty_table"
NO_MATCH = "db.view.no_match"
NO_COUNT = "db.view.no_count"
NO_RESULT = "db.view.no_result"
RUNNING = "db.view.running"


def number(n: int | None) -> str:
    """"1.234" (en "1,234"); an unknown count (counting past the deadline) is "?"."""
    if n is None:
        return "?"
    return f"{n:,}".replace(",", ".") if i18n.lang() == "sl" else f"{n:,}"


def cell(value: Any) -> list[str]:
    """A cell for `db_table.js`: [text, kind] — "" text, "n" NULL, "#" number, "b" BLOB. The text is on one line (break
    "↵") and shortened to `CELL_CHARS`."""
    if value is None:
        return ["NULL", "n"]
    if isinstance(value, bytes):
        return [f"BLOB · {format_size(len(value))}", "b"]
    if isinstance(value, int):
        return [str(value), "#"]
    if isinstance(value, float):
        return [repr(value), "#"]
    text = str(value)[:CELL_CHARS + 1].replace("\r\n", "\n").replace("\n", " ↵ ").replace("\t", " ")
    if len(text) > CELL_CHARS or len(str(value)) > CELL_CHARS:
        text = text[:CELL_CHARS].rstrip() + "…"
    return [text, ""]


def numeric_columns(columns: tuple[str, ...], rows: list[tuple]) -> list[bool]:
    """A column of numbers only (NULL does not count) is aligned right."""
    out = []
    for j in range(len(columns)):
        values = [r[j] for r in rows if r[j] is not None]
        out.append(bool(values) and all(isinstance(v, int | float) for v in values))
    return out


def full_text(value: Any) -> tuple[str, str | None]:
    """Content of the "Value" dialog and a note (shortened, BLOB). BLOB: hex dump of the start."""
    if value is None:
        return "NULL", None
    if isinstance(value, bytes):
        head = value[:BLOB_BYTES]
        lines = []
        for i in range(0, len(head), 16):
            chunk = head[i:i + 16]
            ascii_ = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            lines.append(f"{i:08x}  {chunk.hex(' '):<47}  {ascii_}")
        note = f"BLOB · {format_size(len(value))}"
        if len(value) > BLOB_BYTES:
            note = t("db.value.blob_first", size=format_size(len(value)), n=number(BLOB_BYTES))
        return "\n".join(lines), note
    text = repr(value) if isinstance(value, float) else str(value)
    if len(text) > VALUE_CHARS:
        return text[:VALUE_CHARS], t("db.value.text_first", shown=number(VALUE_CHARS), total=number(len(text)))
    return text, None


def rows_text(shown: int, truncated: bool) -> str:
    """"12 rows"; a result over the limit: "Showing the first 1,000 rows"."""
    if truncated:
        return t("db.view.rows_first", n=number(shown))
    return tn("db.view.rows", shown, n=number(shown))


def pager_text(offset: int, shown: int, total: int | None) -> str:
    if not shown:
        return ""
    span = f"{number(offset + 1)}–{number(offset + shown)}"
    return span if total is None else t("db.view.pager_of", span=span, total=number(total))


class DbTable(ui.element, component="db_table.js"):
    def __init__(self, on_open: Callable[[int, int], object], on_sort: Callable[[int], object] | None, *,
                 on_copy: Callable[[int, int], object], label: str) -> None:
        super().__init__()
        self._props.update(columns=[], nums=[], rows=[], offset=0, sortable=on_sort is not None, sortCol=-1,
                           desc=False, label=label)
        self.on("open", lambda e: on_open(int(e.args["row"]), int(e.args["col"])))
        self.on("copy", lambda e: on_copy(int(e.args["row"]), int(e.args["col"])))      # Ctrl+C on the active cell
        if on_sort is not None:
            self.on("sort", lambda e: on_sort(int(e.args["col"])))

    def set_grid(self, grid: sqlitedb.Grid, *, sort_col: int = -1, desc: bool = False) -> None:
        self._props.update(columns=list(grid.columns), nums=numeric_columns(grid.columns, grid.rows),
                           rows=[[cell(v) for v in r] for r in grid.rows], offset=grid.offset, sortCol=sort_col,
                           desc=desc)
        self.update()


def _marker(name: str) -> str:
    return "db-table:" + "_".join(name.split())      # `mark()` splits marks at spaces


class DbView:
    def __init__(self, path: Path, tools: ui.element, cm_theme: str) -> None:
        self.path = path
        self.mode: Mode = "rows"
        self.tables: list[sqlitedb.Table] = []
        self.table: str | None = None
        self.search = ""
        self.sort: str | None = None
        self.desc = False
        self.offset = 0
        self.grid: sqlitedb.Grid | None = None          # current page (whole values for the "Value" dialog)
        self.result: sqlitedb.Grid | None = None        # last query result
        self.sig: tuple | None = None
        self.closed = False
        self._gen = 0                                   # page and schema: a newer load discards an older one
        self._tables_gen = 0                            # table list (refresh) — independent of the page
        self._syncing = False                           # the program sets the mode switch: no on_change echo
        self._search_handle: asyncio.TimerHandle | None = None
        self._cancel: threading.Event | None = None     # a query is running
        self._suggested: str | None = None              # the SELECT template the user has not changed yet

        with tools:
            self.refresh_btn = ui.button(icon="refresh", color=None, on_click=self.refresh) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost").props("no-caps").mark("db-refresh")
            theme.attrs(self.refresh_btn, {"aria-label": t(REFRESH_LABEL)})
            self.refresh_btn.tooltip(t(REFRESH_LABEL))
        with ui.element("div").classes("aw-db").mark("db") as self.root, ui.element("div").classes("aw-db-in"):
            self.side = theme.attrs(ui.element("div").classes("aw-db-side").props("role=group"),
                                    {"aria-label": t("db.view.side_label")})
            with ui.element("div").classes("aw-db-main"):
                self._build_bar()
                with ui.element("div").classes("aw-db-pane") as self.rows_pane:
                    self.rows_table = DbTable(self._open_cell, self._sort_by, on_copy=self._copy_cell,
                                              label=t("db.view.rows_label")) \
                        .mark("db-rows")
                    self.rows_table.set_visibility(False)           # up to the first page
                    self.rows_note = ui.element("div").classes("aw-db-note")
                with ui.element("div").classes("aw-db-pane") as self.schema_pane:
                    self.schema_cm = ui.codemirror("", language="SQLite", theme=cm_theme, line_wrapping=True) \
                        .classes("aw-editor").mark("db-schema")
                    self.schema_cm.disable()                # read-only; selecting and copying work
                with ui.element("div").classes("aw-db-pane") as self.query_pane:
                    self.query_cm = ui.codemirror("", language="SQLite", theme=cm_theme, line_wrapping=True,
                                                  keymap={"Mod-Enter": lambda _: self.run_query()}) \
                        .classes("aw-editor aw-db-sql").mark("db-sql")
                    self.query_note = ui.element("div").classes("aw-db-note")
                    self.query_table = DbTable(self._open_result, None, on_copy=self._copy_result,
                                               label=t("db.view.result_label")) \
                        .mark("db-result")
                    self.query_table.set_visibility(False)          # until the first query
        self._show_mode()

    def _build_bar(self) -> None:
        with ui.row().classes("aw-filebar aw-db-bar no-wrap"):
            self.modes = ui.toggle({m: t(k) for m, k in MODES.items()}, value=self.mode,
                                   on_change=lambda e: None if self._syncing else self.set_mode(e.value)) \
                .props("dense no-caps").classes("aw-seg").mark("db-mode")
            with ui.element("div").classes("aw-db-tools") as self.rows_tools:
                self.search_in = theme.attrs(ui.input(placeholder=t("db.view.search_placeholder"),
                                                      on_change=lambda e: self._on_search(e.value))
                                             .props("dense outlined clearable"),
                                             {"aria-label": t("db.view.search")}) \
                    .classes("aw-input aw-db-search").mark("db-search")
                with self.search_in.add_slot("prepend"):
                    ui.icon("search")
                self.pager = ui.label().classes("aw-note aw-db-pager").mark("db-page")
                self.prev_btn = self._icon_button("chevron_left", t("db.view.prev_page"), self._prev, "db-prev")
                self.next_btn = self._icon_button("chevron_right", t("db.view.next_page"), self._next, "db-next")
            with ui.element("div").classes("aw-db-tools") as self.query_tools:
                self.run_btn = ui.button(t("db.view.run"), icon="play_arrow", color=None, on_click=self.run_query) \
                    .classes("aw-btn aw-btn--sm aw-btn--pri").props("no-caps").mark("db-run")
                self.run_btn.tooltip(t("db.view.run_tip"))
                self.stop_btn = ui.button(t("db.view.stop"), color=None, on_click=self.stop) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("db-stop")
                self.stop_btn.set_visibility(False)
                self.status = ui.label().classes("aw-note aw-db-status").props("aria-live=polite") \
                    .mark("db-status")

    @staticmethod
    def _icon_button(icon: str, label: str, handler: Callable, mark: str) -> ui.button:
        btn = ui.button(icon=icon, color=None, on_click=handler).classes("aw-btn aw-btn--sm aw-btn--ghost") \
            .props("no-caps").mark(mark)
        theme.attrs(btn, {"aria-label": label})
        btn.tooltip(label)
        return btn

    # --- loading -------------------------------------------------------------------------------------------------
    def _begin(self) -> int:
        self._gen += 1
        return self._gen

    def _stale(self, gen: int) -> bool:
        return self.closed or gen != self._gen

    async def refresh(self) -> None:
        """The table list with row counts and the current view again (Refresh, change on disk). The query result stays —
        the query does not run by itself. The list has its own generation: a search or a new page while reading does not
        discard it (the signature is already updated, `check_external` would not read it again)."""
        self._tables_gen += 1
        gen = self._tables_gen
        self._begin()                                   # a page that may still be read is stale
        self.sig = sqlitedb.signature(self.path)
        try:
            tables = await run.io_bound(sqlitedb.tables, self.path)
        except sqlitedb.DbError as exc:
            if not self.closed and gen == self._tables_gen:
                self._fail(str(exc))
            return
        if tables is None or self.closed or gen != self._tables_gen:   # None: the app is shutting down
            return
        self.tables = tables
        names = [t.name for t in tables]
        if self.table not in names:
            self.table = names[0] if names else None
            self._reset_table()
        self._render_side()
        await self._load_mode(self._begin())

    async def check_external(self) -> None:
        """The database or its `-wal` journal changed (another program writes): the view refreshes."""
        if not self.closed and sqlitedb.signature(self.path) != self.sig:
            await self.refresh()

    async def _load_mode(self, gen: int) -> None:
        if self.mode == "rows":
            await self._load_page(gen)
        elif self.mode == "schema":
            await self._load_schema(gen)

    async def _load_page(self, gen: int) -> None:
        self.rows_note.clear()
        if self.table is None:
            self._show_rows(None)
            with self.rows_note:
                theme.empty("storage", t(NO_TABLES))
            return
        load = functools.partial(sqlitedb.page, self.path, self.table, search=self.search, sort=self.sort,
                                 desc=self.desc, offset=self.offset)
        try:
            grid = await run.io_bound(load)
        except sqlitedb.DbError as exc:
            if not self._stale(gen):
                self._show_rows(None)
                self.rows_note.clear()
                with self.rows_note:
                    theme.empty("error", str(exc))
            return
        if grid is None or self._stale(gen):
            return
        if not grid.rows and self.offset > 0 and grid.total:
            # the page is past the end (the table has fewer rows after a refresh): the last page
            self.offset = (grid.total - 1) // sqlitedb.PAGE_ROWS * sqlitedb.PAGE_ROWS
            await self._load_page(gen)
            return
        self.grid = grid
        sort_col = grid.columns.index(self.sort) if self.sort in grid.columns else -1
        self.rows_table.set_grid(grid, sort_col=sort_col, desc=self.desc)
        self._show_rows(grid)
        if not grid.rows:
            with self.rows_note:
                theme.empty("search_off" if self.search else "info",
                            t(NO_MATCH, q=self.search) if self.search else t(EMPTY_TABLE))

    def _show_rows(self, grid: sqlitedb.Grid | None) -> None:
        if grid is None:
            self.grid = None
        has_rows = grid is not None and bool(grid.rows)
        self.rows_table.set_visibility(has_rows)
        self.pager.set_text(pager_text(grid.offset, len(grid.rows), grid.total) if grid else "")
        self.prev_btn.set_enabled(grid is not None and grid.offset > 0)
        more = grid is not None and (grid.offset + len(grid.rows) < grid.total if grid.total is not None
                                     else len(grid.rows) == sqlitedb.PAGE_ROWS)
        self.next_btn.set_enabled(more)

    async def _load_schema(self, gen: int) -> None:
        if self.table is None:
            self.schema_cm.set_value(f"-- {t(NO_TABLES)}")
            return
        try:
            sql = await run.io_bound(sqlitedb.schema, self.path, self.table)
        except sqlitedb.DbError as exc:
            sql = f"-- {exc}"
        if sql is not None and not self._stale(gen):
            self.schema_cm.set_value(sql)

    def _fail(self, text: str) -> None:
        """The database cannot be read (damaged, locked, deleted): a message instead of the content."""
        self.tables, self.grid = [], None
        self.side.clear()
        self._show_rows(None)
        self.rows_note.clear()
        with self.rows_note:
            theme.empty("error", text)
        self.schema_cm.set_value(f"-- {text}")

    # --- table list ----------------------------------------------------------------------------------------------
    def _render_side(self) -> None:
        self.side.clear()
        groups = (("db.view.tables", "table", [x for x in self.tables if x.kind == "table"]),
                  ("db.view.views", "visibility", [x for x in self.tables if x.kind == "view"]))
        with self.side:
            for title, icon, items in groups:
                if not items and title == "db.view.views":
                    continue
                with ui.element("div").classes("aw-group"):
                    ui.label(t(title))
                    ui.label(number(len(items))).classes("aw-count")
                for item in items[:SIDE_ROWS]:
                    self._side_row(item, icon)
                if len(items) > SIDE_ROWS:
                    ui.label(t("db.view.more", n=number(len(items) - SIDE_ROWS))).classes("aw-note aw-db-more")

    def _side_row(self, table: sqlitedb.Table, icon: str) -> None:
        on = table.name == self.table
        row = ui.element("div").classes("aw-row aw-db-row" + (" aw-row--on" if on else "")) \
            .props("role=button tabindex=0").mark(_marker(table.name))
        theme.attrs(row, {"aria-pressed": "true" if on else "false"})
        with row:
            ui.icon(icon)
            ui.label(table.name).classes("aw-name")
            count = ui.label(number(table.rows)).classes("aw-count")
            if table.rows is None:
                count.tooltip(t(NO_COUNT))
        row.tooltip(table.name)
        row.on("click", lambda _e, n=table.name: self.select(n))
        row.on("keydown.enter.prevent", lambda _e, n=table.name: self.select(n))
        row.on("keydown.space.prevent", lambda _e, n=table.name: self.select(n))

    def _reset_table(self) -> None:
        self.offset, self.sort, self.desc, self.search = 0, None, False, ""
        self._cancel_search()
        if self.search_in.value:
            self.search_in.set_value("")

    async def select(self, name: str) -> None:
        if self.closed or name == self.table:
            return
        self.table = name
        self._reset_table()
        self._render_side()
        if self.mode == "query":
            self._suggest_query(force=True)
        await self._load_mode(self._begin())

    # --- switch "Rows · Schema · Query" --------------------------------------------------------------------------
    async def set_mode(self, mode: Mode) -> None:
        if self.closed or mode == self.mode:
            return
        self.mode = mode
        self._show_mode()
        if mode == "query":
            self._suggest_query(force=True)         # the table may have been changed in another mode
        else:
            await self._load_mode(self._begin())

    def _show_mode(self) -> None:
        if self.modes.value != self.mode:
            self._syncing = True                    # the on_change echo would run later and bring back an old mode
            try:
                self.modes.set_value(self.mode)
            finally:
                self._syncing = False
        for mode, el in (("rows", self.rows_pane), ("schema", self.schema_pane), ("query", self.query_pane)):
            el.set_visibility(self.mode == mode)
        self.rows_tools.set_visibility(self.mode == "rows")
        self.query_tools.set_visibility(self.mode == "query")

    def _suggest_query(self, *, force: bool = False) -> None:
        """An empty query editor (or an untouched template when another table is chosen) gets a SELECT of the chosen
        table."""
        current = (self.query_cm.value or "").strip()
        if self.table is None or (current and not (force and current == self._suggested)):
            return
        self._suggested = f"SELECT * FROM {sqlitedb.quote_ident(self.table)} LIMIT 100;"
        self.query_cm.set_value(self._suggested)

    # --- search, sorting, pages ----------------------------------------------------------------------------------
    def _on_search(self, value: str | None) -> None:
        text = (value or "").strip()
        if text == self.search:
            self._cancel_search()
            return
        self._cancel_search()
        self._search_handle = asyncio.get_running_loop().call_later(
            SEARCH_DELAY_S, lambda: background_tasks.create(self._apply_search(text), name="db-search"))

    def _cancel_search(self) -> None:
        if self._search_handle is not None:
            self._search_handle.cancel()
            self._search_handle = None

    async def _apply_search(self, text: str) -> None:
        self._search_handle = None
        if self.closed:
            return
        self.search, self.offset = text, 0
        await self._load_page(self._begin())

    async def _sort_by(self, col: int) -> None:
        if self.grid is None or not 0 <= col < len(self.grid.columns):
            return
        name = self.grid.columns[col]
        self.desc = not self.desc if name == self.sort else False
        self.sort, self.offset = name, 0
        await self._load_page(self._begin())

    async def _prev(self) -> None:
        self.offset = max(0, self.offset - sqlitedb.PAGE_ROWS)
        await self._load_page(self._begin())

    async def _next(self) -> None:
        self.offset += sqlitedb.PAGE_ROWS
        await self._load_page(self._begin())

    # --- query ---------------------------------------------------------------------------------------------------
    async def run_query(self) -> None:
        if self.closed or self._cancel is not None:
            return
        cancel = self._cancel = threading.Event()
        self.run_btn.set_enabled(False)
        self.stop_btn.set_visibility(True)
        self.status.set_text(t(RUNNING))
        self.query_note.clear()
        started = time.monotonic()
        try:
            grid = await run.io_bound(sqlitedb.query, self.path, self.query_cm.value or "", cancel=cancel)
        except sqlitedb.DbError as exc:
            if self.closed:
                return
            self.result = None
            self.query_table.set_visibility(False)
            if str(exc) == t(sqlitedb.STOPPED):     # the user stopped it: a state, not an error
                self.status.set_text(t(sqlitedb.STOPPED))
                return
            self.status.set_text("")
            with self.query_note, ui.row().classes("aw-db-error no-wrap").props("role=alert").mark("db-error"):
                ui.icon("error")
                ui.label(str(exc))
            return
        finally:
            self._cancel = None
            if not self.closed:
                self.run_btn.set_enabled(True)
                self.stop_btn.set_visibility(False)
        if self.closed or grid is None:             # None: the app is shutting down
            return
        ms = round((time.monotonic() - started) * 1000)
        self.result = grid
        self.query_table.set_grid(grid)
        self.query_table.set_visibility(bool(grid.columns))
        self.status.set_text(f"{rows_text(len(grid.rows), grid.truncated)} · {ms} ms")
        if not grid.rows:
            with self.query_note:
                theme.empty("info", t(NO_RESULT))

    def stop(self) -> None:
        if self._cancel is not None:
            self._cancel.set()

    # --- "Value" dialog ------------------------------------------------------------------------------------------
    def _open_cell(self, row: int, col: int) -> None:
        grid = self.grid
        if grid is not None and 0 <= row < len(grid.rows) and 0 <= col < len(grid.columns):
            background_tasks.create(self._show_value(grid.columns[col], grid.offset + row + 1, grid.rows[row][col]),
                                    name="db-value")

    def _open_result(self, row: int, col: int) -> None:
        grid = self.result
        if grid is not None and 0 <= row < len(grid.rows) and 0 <= col < len(grid.columns):
            background_tasks.create(self._show_value(grid.columns[col], row + 1, grid.rows[row][col]),
                                    name="db-value")

    def _copy_cell(self, row: int, col: int) -> None:
        grid = self.grid
        if grid is not None and 0 <= row < len(grid.rows) and 0 <= col < len(grid.columns):
            self._copy(grid.columns[col], grid.offset + row + 1, grid.rows[row][col])

    def _copy_result(self, row: int, col: int) -> None:
        grid = self.result
        if grid is not None and 0 <= row < len(grid.rows) and 0 <= col < len(grid.columns):
            self._copy(grid.columns[col], row + 1, grid.rows[row][col])

    @staticmethod
    def _copy(column: str, n: int, value: Any) -> None:
        """Ctrl+C in the table: the same as "Copy" in the "Value" dialog (at most VALUE_CHARS, BLOB as hex)."""
        ui.clipboard.write(full_text(value)[0])
        toast.notify(t("db.value.copied", column=column, n=number(n)), type="info")

    async def _show_value(self, column: str, n: int, value: Any) -> None:
        text, note = full_text(value)
        copy = text                 # shown text (≤ VALUE_CHARS), not the whole value (maybe MBs)
        with self.root:             # a background task has no container; the dialog is deleted with the tab
            dialog, card = dialog_card(t("db.value.title", column=column, n=number(n)), size="lg",
                                       marker="db-value")
        with card:
            if note:
                ui.label(note).classes("aw-note")
            ui.label(text).classes("aw-db-value").mark("db-value-text")
            with ui.row().classes("aw-dialog-actions"):
                ui.button(t("common.copy"), icon="content_copy", color=None,
                          on_click=lambda: ui.clipboard.write(copy)) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("db-value-copy")
                ui.button(t("common.close"), color=None, on_click=dialog.close) \
                    .classes("aw-btn aw-btn--sm").props("no-caps")
        dialog.open()
        await dialog                # also resolves when the dialog is deleted with its parent (closed tab)
        if not dialog.is_deleted:
            dialog.delete()

    # --- host ----------------------------------------------------------------------------------------------------
    def set_path(self, path: Path) -> None:
        self.path = path

    def set_theme(self, cm_theme: str) -> None:
        self.schema_cm.set_theme(cm_theme)
        self.query_cm.set_theme(cm_theme)

    def close(self) -> None:
        """The tab is closing: a running query stops, a pending search does not run."""
        self.closed = True
        self.stop()
        self._cancel_search()
