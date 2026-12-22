"""The "Search everywhere" dialog (Shift twice, after JetBrains Search Everywhere): files by name and text in the files
of the open project. The arrows select, Enter opens, Esc closes."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nicegui import background_tasks, run, ui

from agenticworkspace.i18n import t
from agenticworkspace.projects import tree
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import theme

MODES = {"all": "search.mode.all", "files": "search.mode.files", "text": "search.mode.text"}    # mode → label key
_LIST_ID, _OPTION_ID = "aw-se-results", "aw-se-opt-"  # sl-ok: element ids
ALL_FILES, ALL_TEXT, ONE_KIND = 12, 20, 50       # most results: in "all" in order, otherwise of one kind


@dataclass(frozen=True)
class Found:
    rel_path: str
    line: int | None        # None = a file, otherwise the line of a match in the text
    text: str               # the line's text (only for a match in the text)


def search(ctx: ProjectContext, query: str, mode: str, *, known: list[str] | None = None,
           stale: Callable[[], bool] = lambda: False) -> tuple[list[Found], list[Found]]:
    """(files, matches in text) for a query; blocks (disk, Git) — call from a worker thread. `known`: the project's file
    list already read; `stale()` tells that nobody waits for the answer any more (newer query, dialog closed) — the
    heavier part then does not start."""
    files: list[str] = []
    hits: list[tree.Hit] = []
    if stale():
        return [], []
    if mode in ("all", "files"):
        files = tree.find_files(ctx, query, ALL_FILES if mode == "all" else ONE_KIND, known)
    if mode in ("all", "text") and not stale():
        hits = tree.find_text(ctx, query, ALL_TEXT if mode == "all" else ONE_KIND)
    return ([Found(rel, None, "") for rel in files], [Found(h.rel_path, h.line, h.text) for h in hits])


# an Enter that only confirms composing a character (input method) does not pick a result
_ENTER_JS = "(e) => { if (!e.isComposing && e.keyCode !== 229) emit(e.target.value); }"


class SearchEverywhere:
    def __init__(self, ctx: ProjectContext, on_open: Callable[[str, int | None], Awaitable[None]]) -> None:
        self.ctx = ctx
        self.on_open = on_open
        self.home = ui.context.client.content  # created on the page, not in the slot that fired the event
        self.mode = "all"                   # stays between openings of the dialog (like a tab in JetBrains)
        self.dialog: ui.dialog | None = None
        self.items: list[Found] = []
        self.rows: list[ui.element] = []
        self.index = 0
        self._seq = 0
        self._shown_for: tuple[str, str] | None = None      # the (query, mode) the list is drawn for
        self._files: list[str] | None = None                # the project's files, read once per opening of the dialog
        self._pending: str | None = None                    # the query whose list a pressed Enter is waiting for

    @property
    def shown(self) -> bool:
        return self.dialog is not None and bool(self.dialog.value)

    def open(self) -> None:
        if self.shown:
            return
        if self.dialog is not None:         # the previous dialog is closed: the new one is built with an empty field
            self.dialog.delete()
        self.items, self.rows, self.index = [], [], 0
        self._seq += 1
        self._files, self._pending, self._shown_for = None, None, None
        # no-refocus: after closing, Quasar does not refocus the previous element — the open file's editor gets it
        with self.home, ui.dialog().props("position=top no-shake no-refocus") as dialog, \
                ui.card().classes("aw-dialog aw-se").mark("search-everywhere"):
            with ui.row().classes("aw-se-head"):
                ui.toggle({mode: t(key) for mode, key in MODES.items()}, value=self.mode,
                          on_change=lambda e: self._set_mode(e.value)) \
                    .props("no-caps dense unelevated").classes("aw-toggle").mark("search-mode")
                ui.label("2× Shift").classes("aw-kbd")
            self.field = ui.input(placeholder=t("search.placeholder"),
                                  on_change=lambda _e: self._changed()) \
                .props("outlined dense autofocus clearable debounce=200 autocomplete=off spellcheck=false "
                       f"role=combobox aria-controls={_LIST_ID} aria-expanded=true").classes("w-full") \
                .mark("search-field")
            theme.attrs(self.field, {"aria-label": t("search.aria")})
            self.field.on("keydown.down.prevent", lambda: self._move(1))
            self.field.on("keydown.up.prevent", lambda: self._move(-1))
            self.field.on("keydown.enter.prevent", self._enter, js_handler=_ENTER_JS)   # without args=[]
            self.box = theme.attrs(ui.column().classes("aw-se-list gap-0").props(f"role=listbox id={_LIST_ID}"),
                                   {"aria-label": t("search.results_aria")})
            self.foot = ui.label("").classes("aw-se-foot aw-note aw-mono").props('aria-live="polite"')
        self.dialog = dialog
        self._render("")
        dialog.open()

    def close(self) -> None:
        self._seq += 1                      # the answer of a search still running is discarded
        if self.dialog is not None:
            self.dialog.close()

    # --- search --------------------------------------------------------------------------------------------------
    def _set_mode(self, mode: str) -> None:
        self.mode = mode if mode in MODES else "all"
        self.field.run_method("focus")
        self._changed()

    def _changed(self) -> None:
        background_tasks.create(self._search(), name="search-everywhere")

    async def _search(self, typed: str | None = None) -> None:
        query = (self.field.value or "" if typed is None else typed).strip()
        self._seq += 1
        seq = self._seq
        asked = (query, self.mode)
        if self._pending is not None and self._pending != query:
            self._pending = None            # the user keeps typing: an Enter for the previous query no longer applies
        if not query:
            self.items = []
            self._render(query)
            self._shown_for = asked
            return
        self.foot.set_text(t("search.searching"))
        try:
            if self._files is None and self.mode != "text":
                self._files = await run.io_bound(tree.project_files, self.ctx)
            files, hits = await run.io_bound(
                lambda: search(self.ctx, query, self.mode, known=self._files,
                               stale=lambda: seq != self._seq or not self.shown))
        except Exception as exc:  # noqa: BLE001 — the dialog must not hang without a message
            if seq == self._seq:
                self._render(query, error=t("search.failed", error=exc))
            return
        if seq != self._seq or not self.shown:      # stale answer or dialog closed
            return
        self.items = files + hits
        self._render(query, n_files=len(files))
        self._shown_for = asked
        if self._pending == query:          # Enter was waiting for this list
            await self._open_selected()

    # --- drawing -------------------------------------------------------------------------------------------------
    def _render(self, query: str, *, n_files: int = 0, error: str = "") -> None:
        self.box.clear()
        self.rows, self.index = [], 0
        with self.box:
            if error:
                self.items = []
                theme.empty("error_outline", error)
            elif not query:
                theme.empty("search", t("search.hint"))
            elif not self.items:
                short = self.mode == "text" and len(query) < tree.TEXT_MIN
                theme.empty("search_off", t("search.too_short", n=tree.TEXT_MIN) if short
                            else t("search.no_results", query=query))
            else:
                for i, item in enumerate(self.items):
                    if self.mode == "all" and i in (0, n_files):
                        ui.label(t(MODES["files" if item.line is None else "text"])).classes("aw-se-group") \
                            .props("role=presentation")
                    self._row(i, item)
        self._mark()

    def _row(self, i: int, item: Found) -> None:
        folder, _sep, name = item.rel_path.rpartition("/")
        row = ui.row().classes("aw-row aw-se-row").props(f"role=option id={_OPTION_ID}{i}") \
            .mark(f"search-result:{i}")
        row._props["title"] = item.rel_path if item.line is None else f"{item.rel_path}:{item.line}"
        with row:
            if item.line is None:
                ui.icon(tree.icon_for(name))
                ui.label(name).classes("aw-se-name")
                ui.label(folder).classes("aw-note aw-mono aw-name")
            else:
                ui.icon("article")
                ui.label(item.text or t("search.empty_line")).classes("aw-mono aw-name aw-se-text")
                ui.label(f"{name}:{item.line}").classes("aw-note aw-mono aw-se-where")
        row.on("click", lambda _e, n=i: self._activate(n))
        self.rows.append(row)

    def _mark(self) -> None:
        for i, row in enumerate(self.rows):
            on = i == self.index
            row.classes(add="aw-row--on" if on else "", remove="" if on else "aw-row--on")
            row.props(f"aria-selected={'true' if on else 'false'}")
        active = f"{_OPTION_ID}{self.index}" if self.rows else ""
        self.field.props(f'aria-activedescendant="{active}"')
        if not self.rows:
            self.foot.set_text("")
            return
        item = self.items[self.index]
        self.foot.set_text(item.rel_path if item.line is None else f"{item.rel_path}:{item.line}")
        row_id = self.rows[self.index].id  # no `ui.run_javascript`: the search runs in its own task (no slot)
        self.home.client.run_javascript(f"getHtmlElement({row_id})?.scrollIntoView({{block: 'nearest'}})")

    def _move(self, step: int) -> None:
        if self.rows:
            self.index = (self.index + step) % len(self.rows)
            self._mark()

    async def _activate(self, index: int) -> None:
        """Click on a result."""
        self.index = index
        await self._open_selected()

    async def _enter(self, event) -> None:
        """Enter in the field. The field sends its value only after a delay (debounce), so the event brings it; the list
        may still be from the previous query — first it searches for what is really typed. (The parameter is required:
        NiceGUI does not pass the event to a handler with an optional parameter.)"""
        sent = getattr(event, "args", None)
        if isinstance(sent, (list, tuple)) and sent:        # `emit(x)` can arrive as a list of arguments
            sent = sent[0]
        typed = (sent if isinstance(sent, str) else self.field.value or "").strip()
        if self._shown_for == (typed, self.mode):
            await self._open_selected()
            return
        # The field's debounced value can meanwhile start another search of the same query and cancel this one:
        # whichever of the two draws the list for `typed` opens the first result (`_search`).
        self._pending = typed
        await self._search(typed)

    async def _open_selected(self) -> None:
        self._pending = None
        if not self.shown or not self.rows or not 0 <= self.index < len(self.items):
            return
        item = self.items[self.index]
        self.close()
        with self.home:                     # the call can come from the search task, which has no page slot
            await self.on_open(item.rel_path, item.line)
