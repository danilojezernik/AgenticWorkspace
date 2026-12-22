"""Git Log in the bottom "Git" window (modelled on JetBrains): commit history with a branch graph from the actual
parents, search, branch filter, the changed files of the selected commit with diffs (for a merge commit against the
chosen parent), its details (message, hash with copying, author, date, parents, branches and tags) and Git actions on
the commit and its branches.

Cherry-pick is offered for a commit the current branch does not have, revert for a commit from its history, and rebase
of the current branch onto every branch of the commit (`git.history`). Each action is started only by the user and goes
the same way as the branch menu (`on_action`), which asks before a change and records it in "Git operations"."""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime

from nicegui import run, ui

from agenticworkspace.git import branches as gitbranches
from agenticworkspace.git import history as githistory
from agenticworkspace.git import log as gitlog
from agenticworkspace.git.errors import GitError
from agenticworkspace.i18n import t
from agenticworkspace.projects import tree
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import theme, toast
from agenticworkspace.ui.components.diff_tab import highlight, render_images, render_split, render_unified

ALL = "__all_branches__"
_STATUS = {"A": "git.log.file.added", "M": "git.log.file.modified", "D": "git.log.file.deleted",
           "R": "git.log.file.renamed", "C": "git.log.file.copied", "T": "git.log.file.type_changed"}
_REF_KIND = {"local": "git.log.ref.local", "remote": "git.log.ref.remote", "tag": "git.log.ref.tag",
             "head": "git.log.ref.head"}

OnAction = Callable[[str, "str | None"], Awaitable[None]]


def fmt_date(d: datetime, *, year: bool = True) -> str:
    """A date in the UI language: `21. 11. 2026` / `Nov 21, 2026`; without the year `21. 11.` / `Nov 21`."""
    mon = t(f"format.month_short.{d.month}")
    if year:
        return t("format.date", d=d.day, m=d.month, y=d.year, mon=mon)
    return t("format.date_short", d=d.day, m=d.month, mon=mon)


def fmt_time(ts: int, now: datetime | None = None) -> str:
    """Date in the Git Log (JetBrains: "Today 12:23"): "today 12:23", "yesterday 18:50", "21. 11. 2026 19:47"."""
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    days = ((now or datetime.now()).date() - d.date()).days
    if days == 0:
        return t("format.today_at", time=f"{d:%H:%M}")
    if days == 1:
        return t("format.yesterday_at", time=f"{d:%H:%M}")
    return f"{fmt_date(d)} {d:%H:%M}"


def fmt_short(ts: int, now: datetime | None = None) -> str:
    """Short time for the Git panel: "9 min ago", "19:11" (today), "yesterday", "22. 11.", "3. 5. 2025"."""
    if not ts:
        return ""
    now = now or datetime.now()
    d = datetime.fromtimestamp(ts)
    secs = (now - d).total_seconds()
    if 0 <= secs < 3600:
        return t("format.now") if secs < 60 else t("format.minutes_ago", n=int(secs // 60))
    days = (now.date() - d.date()).days
    if days == 0:
        return f"{d:%H:%M}"
    if days == 1:
        return t("format.yesterday")
    return fmt_date(d, year=d.year != now.year)


def head_ancestors(page: gitlog.LogPage) -> set[str] | None:
    """Commits of the page that are in the current branch (HEAD and its ancestors). `--topo-order` lists children before
    parents, so one pass is enough. Without a graph (search) or without HEAD on the page: `None` (nothing is dimmed)."""
    if page.rows is None or not page.head or not any(c.sha == page.head for c in page.commits):
        return None
    reach = {page.head}
    for c in page.commits:
        if c.sha in reach:
            reach.update(c.parents)
    return reach


def table_rows(page: gitlog.LogPage) -> list[dict]:
    """Rows for `git_log_table.js` (graph in compact form: [column, colour, width, [[x1,y1,x2,y2,colour]…]]). `dim`: the
    commit is not in the current branch (JetBrains draws it dimmed)."""
    rows = []
    reach = head_ancestors(page)
    now = datetime.now()
    for i, c in enumerate(page.commits):
        r = page.rows[i] if page.rows else None
        rows.append({
            "sha": c.sha, "short": c.short, "subject": c.subject or t("git.log.no_message"), "author": c.author,
            "date": fmt_time(c.time, now), "dshort": fmt_short(c.time, now), "head": c.sha == page.head,
            "merge": c.is_merge, "dim": reach is not None and c.sha not in reach,
            "refs": [[f.name, f.kind, f.current] for f in c.refs],
            "g": [r.col, r.color, r.width, [[e.x1, e.y1, e.x2, e.y2, e.color] for e in r.edges]] if r else None,
        })
    return rows


class GitLogTable(ui.element, component="git_log_table.js"):
    def __init__(self, on_select: Callable[[str], object], on_open: Callable[[str], object],
                 on_more: Callable[[], object]) -> None:
        super().__init__()
        self._props["rows"] = []
        self._props["selected"] = ""
        self._props["graph"] = True
        self.on("select", lambda e: on_select(str((e.args or {}).get("sha", ""))))
        self.on("open", lambda e: on_open(str((e.args or {}).get("sha", ""))))
        self.on("more", lambda _e: on_more())

    def set_rows(self, rows: list[dict], graph: bool) -> None:
        self._props["rows"] = rows
        self._props["graph"] = graph
        self.update()

    def set_selected(self, sha: str) -> None:
        self._props["selected"] = sha
        self.update()


class GitLogView:
    """Git Log without a tab: the host builds `render_list()` (search, branch filter, table with the graph) and
    `render_detail()` (changed files and details of the selected commit) in its own containers (the Git window).

    `reason(key)` says why an action is currently disabled; `on_ref(branch | None)` reports a change of the branch
    filter."""

    def __init__(self, ctx: ProjectContext, *, on_action: OnAction, reason: Callable[[str], str],
                 on_ref: Callable[[str | None], object] | None = None) -> None:
        self.ctx = ctx
        self.on_action, self.reason, self.on_ref = on_action, reason, on_ref
        self.ref: str = ALL
        self.query = ""
        self.limit = gitlog.PAGE
        self.page: gitlog.LogPage | None = None
        self.selected: str | None = None
        self.detail: gitlog.CommitDetail | None = None
        self.signature: object = None
        self.mode = "unified"
        self.loaded = False                     # at least one load has started (the Git window was open)
        self._search_task: asyncio.Task | None = None
        self._loading = False
        self._again: bool | None = None         # a load request during a load (`keep`)
        self.closed = False

    @property
    def ref_name(self) -> str | None:
        """The branch the log is filtered by (None = all branches)."""
        return None if self.ref == ALL else self.ref

    def render_list(self) -> None:
        with ui.element("div").classes("aw-glog-list"):
            with ui.row().classes("aw-filebar aw-glog-bar no-wrap"):
                self.search = ui.input(placeholder=t("git.log.search_placeholder"),
                                       on_change=lambda e: self._on_query(e.value)) \
                    .props("dense outlined clearable") \
                    .classes("aw-input aw-glog-search").mark("gitlog-search")
                theme.attrs(self.search, {"aria-label": t("git.log.search_label")})
                with self.search.add_slot("prepend"):
                    ui.icon("search")
                self.branch = ui.select({ALL: t("git.log.all_branches")}, value=ALL,
                                        on_change=lambda e: self._on_ref(e.value)) \
                    .props("dense outlined options-dense").classes("aw-input aw-glog-branch") \
                    .mark("gitlog-branch")
                theme.attrs(self.branch, {"aria-label": t("git.log.branch_label")})
                ui.element("div").classes("flex-1")
                self.count = ui.label().classes("aw-note aw-name").mark("gitlog-count")
            with ui.element("div").classes("aw-lg-head").props("role=row"):
                for key, cls in (("git.log.col.message", ""), ("git.log.col.author", "aw-lg-author"),
                                 ("git.log.col.date", "aw-lg-date"), ("git.log.col.hash", "aw-lg-hash")):
                    ui.label(t(key)).classes(cls).props("role=columnheader")
            self.table = GitLogTable(self._select, self._open, self._more).mark("gitlog-table")
            self.note = ui.label().classes("aw-note aw-glog-note").mark("gitlog-note")
            self.note.set_visibility(False)
            self.more_btn = ui.button(t("git.log.load_older"), icon="expand_more", color=None, on_click=self._more) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost aw-glog-more").props("flat no-caps") \
                .mark("gitlog-older")
            self.more_btn.set_visibility(False)

    def render_detail(self) -> None:
        self.side = ui.column().classes("aw-glog-detail").mark("gitlog-details").props("role=region")
        theme.attrs(self.side, {"aria-label": t("git.log.detail_label")})

    async def set_ref(self, name: str | None) -> None:
        """Filters the log to branch `name` (None = all branches), like the choice in the selector (a click on a branch
        in the Git window)."""
        ref = name or ALL
        if ref not in self.branch.options:          # the branch was created after the list was last read
            await self._load_branches()
            if ref not in self.branch.options:
                return
        self.ref = ref                  # now: `_on_ref` runs async, a fast second click must see the new branch
        self.branch.set_value(ref)                  # the selector triggers `_on_ref` (loading and `on_ref`)

    # --- loading ---------------------------------------------------------------------------------------------------
    async def load(self, keep: bool = True) -> None:
        """Loads the history (in a thread). `keep`: keeps the selection if the commit still exists; otherwise selects
        HEAD.

        A request during a load is not dropped: after the end the load repeats with the latest search/branch."""
        self.loaded = True
        if self._loading:
            self._again = keep if self._again is None else (self._again and keep)
            return
        self._loading = True
        try:
            await self._load(keep)
        finally:
            self._loading = False
        again, self._again = self._again, None
        if again is not None and not self.closed:
            await self.load(again)

    async def _load(self, keep: bool) -> None:
        await self._load_branches()
        ref = None if self.ref == ALL else self.ref
        try:
            page = await run.io_bound(lambda: gitlog.load(self.ctx, ref=ref, limit=self.limit, query=self.query))
        except GitError as exc:
            self.page = None
            self.table.set_rows([], False)
            self._show_note(str(exc))
            self.count.set_text("")
            return
        if page is None:            # io_bound returns None while the app is stopping
            return
        self.page = page
        self.table.set_rows(table_rows(page), page.rows is not None)
        self._update_count()
        shas = {c.sha for c in page.commits}
        if not (keep and self.selected in shas):
            self.selected = page.head if page.head in shas else (page.commits[0].sha if page.commits else None)
            self.detail = None
        self.table.set_selected(self.selected or "")
        if self.selected:
            # the same commit again too: branch labels and actions (e.g. "Switch") may have changed
            same = self.detail is not None and self.detail.sha == self.selected
            await self._load_detail(self.selected, self.detail.parent_index if same and self.detail else 0)
        else:
            self._render_detail()

    def dispose(self) -> None:
        """The page is removed (closed, another project): a delayed search and reload no longer run."""
        self.closed = True
        self._again = None
        if self._search_task is not None:
            self._search_task.cancel()
            self._search_task = None

    async def _load_branches(self) -> None:
        try:
            items = await run.io_bound(gitbranches.list_branches, self.ctx)
        except GitError:
            return
        if items is None:
            return
        opts = {ALL: t("git.log.all_branches")}
        for b in items:
            opts[b.name] = t("git.log.branch_current", name=b.name) if b.current else b.name
        if self.ref not in opts:
            self.ref = ALL
        self.branch.set_options(opts, value=self.ref)

    async def maybe_reload(self, signature: object) -> None:
        """On a change of branches or HEAD (signature from the Git panel) the history refreshes."""
        if signature != self.signature:
            first = self.signature is None
            self.signature = signature
            if not first:
                await self.load(keep=True)

    def _update_count(self) -> None:
        page = self.page
        if page is None:
            return
        n = len(page.commits)
        if self.query:
            text = t("git.log.matches_more" if page.more else "git.log.matches", n=n)
            self._show_note(t("git.log.search_no_graph") if n else
                            t("git.log.no_matches", query=self.query, limit=gitlog.SEARCH_SCAN))
        else:
            text = t("git.log.count_more" if page.more else "git.log.count", n=n)
            self._show_note("" if n else t("git.log.empty"))
        self.count.set_text(text)
        self.more_btn.set_visibility(page.more and not self.query)

    def _show_note(self, text: str) -> None:
        self.note.set_text(text)
        self.note.set_visibility(bool(text))

    def _on_query(self, value: str | None) -> None:
        self.query = (value or "").strip()
        if self._search_task is not None:
            self._search_task.cancel()
        self._search_task = asyncio.ensure_future(self._debounced())

    async def _debounced(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(0.3)
            self.limit = gitlog.PAGE
            await self.load(keep=True)

    async def _on_ref(self, value: str | None) -> None:
        self.ref = value or ALL
        self.limit = gitlog.PAGE
        if self.on_ref is not None:
            self.on_ref(self.ref_name)
        await self.load(keep=True)

    async def _more(self) -> None:
        if self.page is None or not self.page.more or self.query:
            return
        self.limit += gitlog.PAGE
        await self.load(keep=True)

    # --- selection and details ---------------------------------------------------------------------------------------
    async def _select(self, sha: str) -> None:
        if not sha or sha == self.selected:
            return
        self.selected = sha
        self.table.set_selected(sha)
        await self._load_detail(sha)

    async def select(self, sha: str) -> None:
        """Selects a commit from outside (opening the Git window with a commit: `GitWindow.open(sha)`)."""
        await self._select(sha)

    async def _open(self, sha: str) -> None:
        await self._select(sha)
        d = self.detail
        if d is not None and d.sha == sha and d.files:
            await self.show_file(d.files[0])

    async def _load_detail(self, sha: str, parent_index: int = 0) -> None:
        try:
            d = await run.io_bound(gitlog.detail, self.ctx, sha, parent_index)
        except GitError as exc:
            if self.selected != sha:                # an error of the old selection does not overwrite the new one
                return
            self.detail = None
            self.side.clear()
            with self.side:
                theme.empty("error", str(exc))
            return
        if d is None or self.selected != sha:       # another commit was selected while reading
            return
        self.detail = d
        self._render_detail()

    def _commit(self, sha: str) -> gitlog.LogCommit | None:
        page = self.page
        return next((c for c in page.commits if c.sha == sha), None) if page else None

    def _render_detail(self) -> None:
        d = self.detail
        self.side.clear()
        with self.side:
            if d is None:
                theme.empty("account_tree", t("git.log.pick"))
                return
            # JetBrains: the commit's changed files on top, the details below them
            self._render_files(d)
            ui.element("div").classes("aw-glog-divider").props("aria-hidden=true")
            subject, _, body = d.message.partition("\n")
            ui.label(subject or t("git.log.no_message")).classes("aw-h2 aw-glog-subject").mark("gitlog-subject")
            if body.strip():
                ui.label(body.strip()).classes("aw-glog-body")
            with ui.row().classes("aw-glog-hash no-wrap"):
                ui.label(d.sha).classes("aw-mono aw-name").mark("gitlog-hash")
                copy = ui.button(icon="content_copy", color=None, on_click=lambda: self._copy(d.sha)) \
                    .classes("aw-btn aw-btn--icon aw-btn--sm").props("flat") \
                    .tooltip(t("git.log.copy_hash_tip")).mark("gitlog-copy")
                theme.attrs(copy, {"aria-label": t("git.log.copy_hash")})
            facts = [(t("git.log.col.author"), f"{d.author} <{d.author_email}>"),
                     (t("git.log.col.date"), fmt_time(d.author_time))]
            if d.committer != d.author or abs(d.commit_time - d.author_time) > 60:
                facts.append((t("git.log.committer"), f"{d.committer} · {fmt_time(d.commit_time)}"))
            with ui.element("div").classes("aw-glog-facts"):
                for k, v in facts:
                    ui.label(k).classes("aw-note")
                    ui.label(v).classes("aw-name")
            if d.refs:
                with ui.row().classes("aw-glog-refs"):
                    for f in d.refs:
                        ui.label(f.name).classes(f"aw-lg-ref aw-lg-ref--{f.kind}"
                                                 + (" aw-lg-ref--cur" if f.current else "")) \
                            .tooltip((t(_REF_KIND[f.kind]) if f.kind in _REF_KIND else f.kind)
                                     + (" (HEAD)" if f.current else ""))
            self._render_parents(d)
            self._render_actions(d)

    def _render_parents(self, d: gitlog.CommitDetail) -> None:
        if not d.parents:
            ui.label(t("git.log.first_commit")).classes("aw-note")
            return
        ui.label(t("git.log.parents" if len(d.parents) > 1 else "git.log.parent")).classes("aw-glog-sec")
        if len(d.parents) > 1:
            opts = {i: f"{i + 1}. {p[:8]}" + (f" · {c.subject[:40]}" if (c := self._commit(p)) else "")
                    for i, p in enumerate(d.parents)}
            ui.label(t("git.log.merge_note")).classes("aw-note")
            ui.toggle(opts, value=d.parent_index,
                      on_change=lambda e: self._load_detail(d.sha, int(e.value or 0))) \
                .props("no-caps dense unelevated").classes("aw-toggle aw-glog-parents").mark("gitlog-parent")
        else:
            p = d.parents[0]
            c = self._commit(p)
            with ui.row().classes("aw-row aw-glog-parent no-wrap").props("tabindex=0 role=button") \
                    .mark("gitlog-parent-link") as row:
                ui.label(p[:8]).classes("aw-mono")
                if c:
                    ui.label(c.subject).classes("aw-name aw-note")
            row.tooltip(t("git.log.pick_parent"))
            row.on("click", lambda _e, s=p: self._select(s))
            row.on("keydown.enter", lambda _e, s=p: self._select(s))

    def _btn(self, label: str, icon: str, key: str, name: str | None, mark: str, tip: str = "") -> None:
        why = self.reason(key)
        btn = ui.button(label, icon=icon, color=None, on_click=lambda: self._act(key, name)) \
            .classes("aw-btn aw-btn--sm").props("no-caps").mark(mark)
        if why:
            btn.set_enabled(False)
        if why or tip:
            btn.tooltip(why or tip)

    async def _act(self, key: str, name: str | None) -> None:
        """The reason is checked on click too: an operation (e.g. merge) may have started after the buttons were
        drawn."""
        why = self.reason(key)
        if why:
            toast.notify(why, type="warning")
            self._render_detail()
            return
        await self.on_action(key, name)

    def _render_actions(self, d: gitlog.CommitDetail) -> None:
        ui.label(t("git.log.actions")).classes("aw-glog-sec")
        with ui.row().classes("aw-glog-acts"):
            self._btn(t("git.log.act.new_branch"), "add", "new_from", d.sha, "gitlog-new-branch")
            head = self.page.head if self.page else None
            if d.sha != head:
                self._btn(t("git.log.act.checkout"), "call_split", "revision_at", d.sha, "gitlog-checkout-commit")
            # for a merge commit the change is taken against the parent chosen above (default the 1st, as in JetBrains)
            pick = githistory.spec(d.sha, d.parent_index + 1 if len(d.parents) > 1 else None)
            if d.in_head is False:
                self._btn(t("git.log.act.cherry_pick"), "move_down", "cherry_pick", pick, "gitlog-cherry-pick",
                          t("git.log.act.cherry_pick_tip"))
            elif d.in_head and d.parents:
                self._btn(t("git.log.act.revert"), "undo", "revert", pick, "gitlog-revert",
                          t("git.log.act.revert_tip"))
        for f in d.refs:
            if f.kind not in ("local", "remote") or f.current:
                continue
            with ui.row().classes("aw-glog-acts aw-glog-branch-acts"):
                ui.label(f.name).classes(f"aw-lg-ref aw-lg-ref--{f.kind}")
                self._btn(t("git.log.act.switch"), "fork_right", "switch", f.name, f"gitlog-checkout:{f.name}")
                self._btn(t("git.log.act.compare"), "compare_arrows", "preview", f.name,
                          f"gitlog-compare:{f.name}")
                self._btn(t("git.log.act.merge"), "merge", "merge", f.name, f"gitlog-merge:{f.name}")
                self._btn(t("git.log.act.rebase"), "move_up", "rebase", f.name, f"gitlog-rebase:{f.name}",
                          t("git.log.act.rebase_tip", name=f.name))
        if len(d.parents) > 1 and d.in_head is not None:
            key = "git.log.parent_note.revert" if d.in_head else "git.log.parent_note.cherry_pick"
            ui.label(t(key, n=d.parent_index + 1)).classes("aw-note").mark("gitlog-parent-note")

    def _render_files(self, d: gitlog.CommitDetail) -> None:
        ui.label(t("git.log.files", n=len(d.files))).classes("aw-glog-sec")
        if not d.files:
            ui.label(t("git.log.no_files")).classes("aw-note")
            return
        with ui.column().classes("aw-glog-files gap-0").props("role=list"):
            for f in d.files:
                name = f.path.rsplit("/", 1)[-1]
                with ui.element("div").classes("aw-row aw-glog-file").props("tabindex=0 role=listitem") \
                        .mark(f"gitlog-file:{f.path}") as row:
                    status = t(_STATUS[f.status]) if f.status in _STATUS else f.status
                    theme.attrs(row, {"aria-label": f"{f.path}: {status}"})
                    ui.label(f.status).classes(f"aw-glog-st aw-glog-st--{f.status}")
                    ui.icon(tree.icon_for(name))
                    ui.label(name).classes("aw-name")
                    folder = f.path.rsplit("/", 1)[0] if "/" in f.path else ""
                    if folder:
                        ui.label(folder).classes("aw-note aw-mono aw-name aw-dim")
                row.tooltip(t("git.log.file_tip", file=f"{f.old_path} → {f.path}" if f.old_path else f.path))
                row.on("click", lambda _e, x=f: self.show_file(x))
                row.on("keydown.enter", lambda _e, x=f: self.show_file(x))

    async def _copy(self, sha: str) -> None:
        ui.clipboard.write(sha)
        toast.notify(t("git.log.copied", sha=sha[:8]), type="positive")

    # --- file diffs --------------------------------------------------------------------------------------------------
    async def show_file(self, f: gitlog.ChangedFile) -> None:
        d = self.detail
        if d is None:
            return
        parent = d.parents[d.parent_index] if d.parents else None
        try:
            model = await run.io_bound(gitlog.file_diff, self.ctx, d.sha, f, parent)
        except GitError as exc:
            toast.notify(str(exc), type="negative")
            return
        if model is None:
            return
        hl = await run.io_bound(highlight, model)
        files = d.files
        idx = files.index(f) if f in files else 0
        with ui.dialog() as dialog, ui.card().classes("aw-dialog aw-glog-diff aw-window").mark("gitlog-diffs") \
                .props("role=dialog aria-modal=true"):
            bar = ui.row().classes("aw-filebar no-wrap")
            body = ui.column().classes("aw-fill gap-0 flex-nowrap aw-diff aw-glog-diffbody")

            def draw(mode: str) -> None:
                self.mode = mode
                body.clear()
                with body:
                    if model.image:
                        render_images(model)
                    elif model.note and not model.hunks:
                        theme.empty("block" if model.binary else "info", model.note)
                    else:
                        html = render_split(model, hl) if mode == "split" else render_unified(model, hl)
                        ui.html(html, sanitize=False).classes("aw-diffbox")

            async def step(delta: int) -> None:
                dialog.close()
                await self.show_file(files[(idx + delta) % len(files)])

            with bar:
                ui.icon(tree.icon_for(f.path.rsplit("/", 1)[-1])).classes("text-base")
                ui.label(model.title).classes("aw-mono aw-name aw-fill")
                if model.hunks:
                    ui.label(f"+{model.added} −{model.removed}").classes("aw-note aw-mono")
                if not model.image:
                    ui.toggle({"unified": t("diff.mode.unified"), "split": t("diff.mode.split")}, value=self.mode,
                              on_change=lambda e: draw(e.value)).props("no-caps dense unelevated") \
                        .classes("aw-toggle")
                for icon, delta, text in (("arrow_upward", -1, t("diff.prev_file")),
                                          ("arrow_downward", 1, t("diff.next_file"))):
                    nav = ui.button(icon=icon, color=None, on_click=lambda _e, k=delta: step(k)) \
                        .classes("aw-btn aw-btn--icon aw-btn--sm").props("flat").tooltip(text)
                    theme.attrs(nav, {"aria-label": text}).set_enabled(len(files) > 1)
                close = ui.button(icon="close", color=None, on_click=dialog.close).classes("aw-btn aw-btn--icon") \
                    .props("flat")
                theme.attrs(close, {"aria-label": t("common.close")})
            draw(self.mode)
        dialog.on("hide", lambda: dialog.delete())
        dialog.open()
