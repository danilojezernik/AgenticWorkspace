"""List of conflicted files (in the left "Git" panel): operation, counter, filter, next unresolved."""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from nicegui import ui

from agenticworkspace.git.conflicts import ConflictFile
from agenticworkspace.git.operation import Operation, Side
from agenticworkspace.i18n import t
from agenticworkspace.projects import tree
from agenticworkspace.ui.components import git_dialogs, theme

FILTERS = {"all": "merge.filter.all", "waiting": "merge.filter.waiting", "saved": "merge.filter.saved",
           "resolved": "merge.filter.resolved"}     # filter value → catalog key (translated when drawn)
_TAG = {"waiting": "wait", "saved": "ready", "resolved": "done"}


def remaining(files: tuple[ConflictFile, ...] | list[ConflictFile]) -> list[ConflictFile]:
    return [f for f in files if f.state != "resolved"]


def next_unresolved(files, after: str | None = None) -> ConflictFile | None:
    """The first unresolved file (first one in the "waiting" state), preferably after `after`."""
    todo = [f for f in files if f.state == "waiting"] or [f for f in files if f.state == "saved"]
    if after:
        later = [f for f in todo if f.path > after]
        todo = later or todo
    return todo[0] if todo else None


def render(op: Operation | None, files: tuple[ConflictFile, ...], flt: str, *,
           on_open: Callable[[str], Awaitable[None] | None], on_filter: Callable[[str], None],
           on_continue: Callable[[], Awaitable[None]], on_abort: Callable[[], Awaitable[None]]) -> None:
    if op is None and not files:
        return
    with ui.row().classes("aw-ghead"):
        ui.label(t("merge.title"))
        ui.label(str(len(remaining(files)))).classes("aw-count").mark("conflicts-remaining")
    with ui.column().classes("gap-1 px-3 py-2 w-full"):
        if op is not None:
            ui.label(t("merge.list.operation", op=op.title)).classes("font-semibold").mark("conflicts-operation")
            ui.label(op.left.label).classes("aw-note aw-mono")
            ui.label(op.right.label).classes("aw-note aw-mono")
        left = len(remaining(files))
        ui.label(t("merge.list.remaining", left=left, total=len(files))).classes("aw-note").mark("conflicts-count")
        ui.label(t("merge.list.saved_note")).classes("aw-note")
        ui.toggle({k: t(v) for k, v in FILTERS.items()}, value=flt, on_change=lambda e: on_filter(e.value)) \
            .props("dense no-caps").classes("aw-seg").mark("conflicts-filter")
    shown = [f for f in files if flt == "all" or f.state == flt]
    if not shown:
        ui.label(t("merge.list.no_state")).classes("aw-note px-3 py-1")
    for f in shown:
        clickable = f.state != "resolved"
        with ui.element("div").classes("aw-row").mark(f"conflict:{f.path}").props("tabindex=0 role=button") as row:
            theme.attrs(row, {"aria-label": f"{f.path}: {f.state_text}"})
            ui.icon(tree.icon_for(f.name))
            ui.label(f.name).classes("aw-name")
            if f.folder:
                ui.label(f.folder).classes("aw-note aw-mono aw-name aw-dim")
            ui.element("div").classes("flex-1")
            theme.tag(f.state_text, _TAG[f.state])
            row.tooltip(f.kind_text)
            if clickable:
                row.on("click", lambda _e, p=f.path: on_open(p))
                row.on("keydown.enter", lambda _e, p=f.path: on_open(p))
    with ui.row().classes("gap-2 px-3 py-2 flex-wrap"):
        nxt = next_unresolved(files)
        ui.button(t("merge.next_unresolved"), color=None, on_click=lambda: on_open(nxt.path) if nxt else None) \
            .classes("aw-btn aw-btn--sm").props("no-caps").mark("conflicts-next").set_enabled(nxt is not None)
        if op is not None:
            ui.button(op.continue_label, color=None, on_click=on_continue).classes("aw-btn aw-btn--pri aw-btn--sm") \
                .props("no-caps").mark("conflicts-continue").set_enabled(not remaining(files))
            ui.button(t("merge.abort"), color=None, on_click=on_abort).classes("aw-btn aw-btn--sm") \
                .props("no-caps").mark("conflicts-abort")


class ConflictsDialog:
    """The "Conflicts" window (modelled on JetBrains): all conflicted files in a table with the state of both sides
    relative to the base, search, grouping by folders and the number of unresolved ones. A click selects a file, a
    double click / Enter / "Resolve …" opens the three-way window; "Accept left/right" applies to the WHOLE selected
    file and runs only after confirmation. Nothing is resolved automatically; when all are resolved, the window shows
    the next step of the operation."""

    def __init__(self, on_open: Callable[[str], Awaitable[None] | None],
                 on_continue: Callable[[], Awaitable[None]], on_abort: Callable[[], Awaitable[None]], *,
                 project_name: str = "",
                 on_accept: Callable[[str, str], Awaitable[object]] | None = None) -> None:
        self.on_open, self.on_continue, self.on_abort, self.on_accept = on_open, on_continue, on_abort, on_accept
        self.project_name = project_name
        self.op: Operation | None = None
        self.files: tuple[ConflictFile, ...] = ()
        self.selected: str | None = None
        self._drawn = False                     # the window is drawn for the current (op, files)
        self._row_els: dict[str, ui.element] = {}
        self.query = ""
        self.grouped = True
        with ui.dialog() as self.dialog, ui.card().classes("aw-dialog aw-cdlg aw-window").mark("conflicts-window") \
                .props("role=dialog aria-modal=true aria-labelledby=aw-cdlg-title"):
            with ui.row().classes("aw-cdlg-head no-wrap"):
                ui.icon("merge_type").classes("aw-mdlg-ic")
                self.title = ui.label(t("merge.title")).classes("aw-h2").props("id=aw-cdlg-title")
                if project_name:
                    ui.label(project_name).classes("aw-tag aw-tag--scope aw-name").tooltip(t("merge.dialog.project")) \
                        .mark("conflicts-project")
                ui.element("div").classes("flex-1")
                self.count = ui.label().classes("aw-tag aw-tag--wait").mark("conflicts-window-count")
                close = ui.button(icon="close", color=None, on_click=self.dialog.close) \
                    .classes("aw-btn aw-btn--icon").props("flat").tooltip(t("merge.dialog.close_tip"))
                theme.attrs(close, {"aria-label": t("merge.dialog.close_aria")})
            self.op_label = ui.label().classes("aw-note aw-mono aw-name").mark("conflicts-window-operation")
            self.summary = ui.label().classes("aw-note").mark("conflicts-window-summary")
            with ui.row().classes("aw-cdlg-tools no-wrap"):
                self.search = ui.input(placeholder=t("merge.dialog.search"),
                                       on_change=lambda e: self._set_query(e.value)) \
                    .props("dense outlined clearable").classes("aw-input aw-cdlg-search").mark("conflicts-search")
                theme.attrs(self.search, {"aria-label": t("merge.dialog.search_aria")})
                with self.search.add_slot("prepend"):
                    ui.icon("search")
                self.group_btn = ui.button(t("merge.dialog.by_folder"), icon="folder", color=None,
                                           on_click=self._toggle_group) \
                    .classes("aw-btn aw-btn--sm aw-btn--ghost aw-btn--pressed") \
                    .props("flat no-caps aria-pressed=true").mark("conflicts-folders") \
                    .tooltip(t("merge.dialog.by_folder_tip"))
            with theme.attrs(ui.element("div").classes("aw-ctable").props("role=grid"),
                             {"aria-label": t("merge.dialog.table_aria")}):
                with ui.element("div").classes("aw-ctable-head").props("role=row"):
                    ui.label(t("merge.dialog.col_file")).props("role=columnheader")
                    self.head_left = ui.label(t("merge.side.left")).classes("aw-name") \
                        .props("role=columnheader").mark("conflicts-head-left")
                    self.head_right = ui.label(t("merge.side.right")).classes("aw-name") \
                        .props("role=columnheader").mark("conflicts-head-right")
                    ui.label(t("merge.dialog.col_state")).props("role=columnheader")
                self.rows = ui.element("div").classes("aw-ctable-body").mark("conflicts-rows")
            with ui.row().classes("aw-cdlg-acts no-wrap"):
                self.accept_left = ui.button(t("merge.dialog.accept_left"), color=None,
                                             on_click=lambda: self._accept("left")) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("conflicts-accept-left")
                self.accept_right = ui.button(t("merge.dialog.accept_right"), color=None,
                                              on_click=lambda: self._accept("right")) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("conflicts-accept-right")
                self.scope_note = ui.label(t("merge.dialog.scope_selected")).classes("aw-note aw-name")
                ui.element("div").classes("flex-1")
                self.open_btn = ui.button(t("merge.dialog.resolve"), icon="call_merge", color=None,
                                          on_click=self._open_selected) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("conflicts-resolve") \
                    .tooltip(t("merge.dialog.resolve_tip"))
            self.next_step = ui.row().classes("aw-banner aw-banner--ok no-wrap").mark("conflicts-next-step")
            with self.next_step:
                ui.icon("check_circle")
                self.next_text = ui.label().classes("flex-1")
            self.next_step.set_visibility(False)
            with ui.row().classes("aw-dialog-actions aw-cdlg-foot"):
                ui.button(t("merge.abort_more"), color=None, on_click=lambda: self._run(self.on_abort)) \
                    .classes("aw-btn aw-btn--sm aw-btn--danger").props("flat no-caps").mark("conflicts-window-abort")
                ui.element("div").classes("flex-1")
                ui.button(t("common.close"), color=None, on_click=self.dialog.close).classes("aw-btn aw-btn--sm") \
                    .props("flat no-caps").mark("conflicts-window-close")
                self.continue_btn = ui.button(t("merge.dialog.continue"), color=None,
                                              on_click=lambda: self._run(self.on_continue)) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("conflicts-window-continue")

    @property
    def is_open(self) -> bool:
        return bool(self.dialog.value)

    def show(self, op: Operation, files: tuple[ConflictFile, ...] | list[ConflictFile]) -> None:
        self.update(op, files)
        if self.op is not None and self.files:
            self.dialog.open()

    def update(self, op: Operation | None, files: tuple[ConflictFile, ...] | list[ConflictFile]) -> None:
        files = tuple(files)
        # refreshing the Git state calls this on every file change: without an actual change the rows are not drawn
        # again (the focus and the second click of a double click would be lost)
        same = self._drawn and op == self.op and files == self.files
        self.op, self.files = op, files
        if op is None or not self.files:
            self._drawn = False
            self.dialog.close()
            return
        if same:
            return
        self._drawn = True
        active = {f.path for f in self.files if f.state != "resolved"}
        if self.selected not in active:
            nxt = next_unresolved(self.files, after=self.selected)
            self.selected = nxt.path if nxt else None
        self._render()

    def close(self) -> None:
        self.dialog.close()

    async def _run(self, action: Callable[[], Awaitable[None] | None]) -> None:
        self.dialog.close()
        result = action()
        if result is not None:
            await result

    def _set_query(self, value: str | None) -> None:
        self.query = (value or "").strip().lower()
        self._render_rows()

    def _toggle_group(self) -> None:
        self.grouped = not self.grouped
        self.group_btn.props(f"aria-pressed={'true' if self.grouped else 'false'}")
        if self.grouped:
            self.group_btn.classes(add="aw-btn--pressed")
        else:
            self.group_btn.classes(remove="aw-btn--pressed")
        self._render_rows()

    def _file(self, path: str | None) -> ConflictFile | None:
        return next((f for f in self.files if f.path == path), None)

    def _render(self) -> None:
        op, files = self.op, self.files
        assert op is not None
        left = remaining(files)
        self.title.set_text(t("merge.dialog.title_op", op=op.title))
        self.op_label.set_text(f"{op.left.label} ← {op.right.label}")
        self.count.set_text(t("merge.dialog.count", left=len(left), total=len(files)))
        self.count.classes(replace="aw-tag " + ("aw-tag--wait" if left else "aw-tag--done"))
        self.head_left.set_text(side_head(op.left))
        self.head_right.set_text(side_head(op.right))
        if left:
            total = sum(f.blocks or 0 for f in left)
            self.summary.set_text(t("merge.dialog.summary_blocks" if total else "merge.dialog.summary",
                                    files=len(files), left=len(left), blocks=total))
            self.next_step.set_visibility(False)
        else:
            self.summary.set_text(t("merge.dialog.all_resolved"))
            self.next_text.set_text(t("merge.dialog.next_step", label=op.continue_label))
            self.next_step.set_visibility(True)
        self.continue_btn.set_text(op.continue_label)
        self.continue_btn.set_enabled(not left)
        if left:
            self.continue_btn.classes(remove="aw-btn--pri")
            self.open_btn.classes(add="aw-btn--pri")
        else:
            self.continue_btn.classes(add="aw-btn--pri")
            self.open_btn.classes(remove="aw-btn--pri")
        self._render_rows()

    def _render_rows(self) -> None:
        if self.op is None:
            return
        shown = [f for f in self.files if not self.query or self.query in f.path.lower()]
        if self.grouped:
            shown.sort(key=lambda x: (x.folder.lower(), x.name.lower()))
        self.rows.clear()
        self._row_els = {}
        with self.rows:
            if not shown:
                ui.label(t("merge.dialog.no_match")).classes("aw-note aw-ctable-empty")
            folder: str | None = None
            for f in shown:
                if self.grouped and f.folder != folder:
                    folder = f.folder
                    n = sum(1 for x in shown if x.folder == folder and x.state != "resolved")
                    with ui.element("div").classes("aw-ctable-folder").props("role=row") \
                            .mark(f"conflicts-folder:{folder}"):
                        ui.icon("folder")
                        ui.label(folder or t("merge.dialog.repo_root")).classes("aw-mono aw-name")
                        if n:
                            ui.label(str(n)).classes("aw-count")
                self._row(f, indent=self.grouped)
        self._update_actions()

    def _row(self, f: ConflictFile, *, indent: bool) -> None:
        clickable = f.state != "resolved"
        on = f.path == self.selected
        cls = "aw-ctable-row" + (" aw-ctable-row--in" if indent else "") + (" aw-row--on" if on else "")
        if not clickable:
            cls += " aw-row--muted"
        with ui.element("div").classes(cls).mark(f"conflicts-window:{f.path}") as row:
            self._row_els[f.path] = row
            with ui.element("div").classes("aw-ctable-name"):
                ui.icon(tree.icon_for(f.name))
                ui.label(f.name).classes("aw-name")
                if not indent and f.folder:
                    ui.label(f.folder).classes("aw-note aw-mono aw-name aw-dim")
            for side, state in (("left", f.left), ("right", f.right)):
                with ui.element("div").classes("aw-ctable-side").mark(f"conflicts-side-{side}:{f.path}"):
                    if state is None:
                        ui.label("—").classes("aw-note")
                    else:
                        ui.icon(state.icon).classes(f"aw-side-ic aw-side-ic--{state.state}")
                        ui.label(state.text).classes("aw-name")
            with ui.element("div").classes("aw-ctable-state"):
                if clickable:
                    ui.label(f.blocks_text).classes("aw-note aw-name").mark(f"conflicts-window-blocks:{f.path}")
                theme.tag(f.state_text, _TAG[f.state])
        if f.left and f.right:
            label = t("merge.dialog.row_aria_sides", path=f.path, blocks=f.blocks_text, state=f.state_text,
                      left=f.left.text, right=f.right.text)
        else:
            label = f"{f.path}: {f.blocks_text}, {f.state_text}"
        row.props(f'role=row tabindex=0 aria-selected={"true" if on else "false"}')
        theme.attrs(row, {"aria-label": label})
        row.tooltip(f.kind_text)
        if clickable:
            row.on("click", lambda _e, p=f.path: self._select(p))
            row.on("dblclick", lambda _e, p=f.path: self._open(p))
            row.on("keydown.enter", lambda _e, p=f.path: self._open(p))
            row.on("keydown.space", lambda _e, p=f.path: self._select(p))

    def _select(self, path: str) -> None:
        # Rows are not redrawn: the click is the first part of a double click and "dblclick" must find the same element.
        if self.selected == path:
            return
        old, self.selected = self.selected, path
        if path not in self._row_els:
            self._render_rows()
            return
        for p, on in ((old, False), (path, True)):
            el = self._row_els.get(p) if p else None
            if el is not None:
                el.classes(**({"add": "aw-row--on"} if on else {"remove": "aw-row--on"}))
                el.props(f"aria-selected={'true' if on else 'false'}")
        self._update_actions()

    def _update_actions(self) -> None:
        f = self._file(self.selected)
        active = f is not None and f.state != "resolved"
        self.open_btn.set_enabled(active)
        op = self.op
        for side, btn in (("left", self.accept_left), ("right", self.accept_right)):
            info = (op.left if side == "left" else op.right) if op else None
            name = (info.name or info.short) if info else ""
            state = (f.left if side == "left" else f.right) if f else None
            key = ("merge.dialog.accept_delete" if state is not None and not state.exists
                   else "merge.dialog.accept_left" if side == "left" else "merge.dialog.accept_right")
            btn.set_text(t(key) + (f" · {name}" if name else ""))
            btn.set_enabled(active and self.on_accept is not None)
        self.scope_note.set_text(t("merge.dialog.scope_file", name=f.name) if f else t("merge.dialog.pick_file"))

    async def _open(self, path: str) -> None:
        self.selected = path
        await self._run(lambda: self.on_open(path))

    async def _open_selected(self) -> None:
        f = self._file(self.selected)
        if f is not None and f.state != "resolved":
            await self._open(f.path)

    async def _accept(self, side: str) -> None:
        f, op = self._file(self.selected), self.op
        if f is None or op is None or self.on_accept is None or f.state == "resolved":
            return
        info = op.left if side == "left" else op.right
        state = f.left if side == "left" else f.right
        who = info.label + (f" (commit {info.short})" if info.sha and info.name else "")
        if state is not None and not state.exists:
            what = t("merge.dialog.accept_delete_text", who=who, state=state.text, path=f.path)
            ok = t("merge.dialog.accept_delete")
        else:
            what = t("merge.dialog.accept_side_text", path=f.path, who=who)
            ok = t("merge.dialog.use_left_version" if side == "left" else "merge.dialog.use_right_version")
        if not await git_dialogs.confirm(t("merge.dialog.accept_file_title"), what, ok):
            return
        await self.on_accept(f.path, side)


def side_head(side: Side) -> str:
    """Column header: e.g. "Current branch · main" (the branch name when known)."""
    return f"{side.title} · {side.name or side.short or t('merge.dialog.unknown')}"
