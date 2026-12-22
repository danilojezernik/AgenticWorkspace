"""The "Push commits" window (modelled on JetBrains): on the left branch → remote : target branch (remote in a
drop-down, target editable with suggestions of known branches) and the commits push will send; on the right the files
of the selected commit by folder; below Push ▾ (Push / Push with tags / Push up to the selected commit) and Cancel. A
right click on a commit: push only up to it.

The window sends nothing itself: it returns the choice (`PushChoice`), the caller runs the push. When there is nothing
to send or the target branch name is not valid, Push is disabled."""
from __future__ import annotations

import asyncio
import posixpath
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nicegui import background_tasks, ui

from agenticworkspace.core import proc
from agenticworkspace.git.actions import OutgoingCommit, PushPlan, target_problem
from agenticworkspace.git.errors import GitError
from agenticworkspace.git.log import ChangedFile
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import tree
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.git_log import fmt_short

LoadCommits = Callable[[str, str], Awaitable[list[OutgoingCommit]]]        # (remote, target branch)
LoadFiles = Callable[[str], Awaitable[list[ChangedFile]]]
TYPING_PAUSE = 0.25                     # s: loads the commits for a new target name only after a pause in typing


@dataclass(frozen=True)
class PushChoice:
    remote: str
    target: str                 # branch name on the remote
    set_upstream: bool          # the branch has no upstream yet: push sets it to `remote`/`target`
    tags: bool = False          # --follow-tags
    upto: str | None = None     # sends only up to this commit (full id); None = all


def by_folder(files: list[ChangedFile]) -> list[tuple[str, list[ChangedFile]]]:
    """Files by folder (alphabetical; root first) — for the tree in the right part of the window."""
    groups: dict[str, list[ChangedFile]] = {}
    for f in files:
        groups.setdefault(posixpath.dirname(f.path), []).append(f)
    return [(d, sorted(groups[d], key=lambda f: f.path.lower())) for d in sorted(groups, key=lambda d: (d != "", d))]


def upto_count(commits: list[OutgoingCommit], sha: str) -> int:
    """How many commits of the list "Push up to `sha`" sends: `sha` and its ancestors among them (with merge commits the
    log order is not topological, so not simply the position in the list)."""
    known = {c.sha: c for c in commits}
    seen: set[str] = set()
    todo = [sha] if sha in known else []
    while todo:
        cur = todo.pop()
        if cur in seen or cur not in known:
            continue
        seen.add(cur)
        todo.extend(known[cur].parents)
    return len(seen)


class PushDialog:
    def __init__(self, repo: str, plan: PushPlan, load_commits: LoadCommits, load_files: LoadFiles) -> None:
        self.plan, self.load_commits, self.load_files = plan, load_commits, load_files
        self.remote = plan.default_remote or ""
        self.target = plan.default_target(self.remote) or ""
        self.commits: list[OutgoingCommit] = []
        self.selected = ""
        self._token = 0
        self._edit = 0                  # the last typing in the target field (pause before loading)
        self._ready = False             # Push (also Ctrl+Enter) only when the commits of the CURRENT target are loaded
        self._rows: dict[str, ui.element] = {}
        with ui.dialog() as self.dialog, ui.card().classes("aw-dialog aw-push aw-window").mark("push-dialog") as card:
            with ui.row().classes("aw-push-head no-wrap items-center"):
                ui.icon("upload").classes("aw-push-head-ic")
                theme.attrs(ui.label(t("git.push.dialog.title", repo=repo)), {"title": repo}) \
                    .classes("aw-h2 aw-name flex-1")
                theme.attrs(ui.button(icon="close", color=None, on_click=lambda: self.dialog.submit(None))
                            .classes("aw-btn aw-btn--icon").props("flat"), {"aria-label": t("common.close")})
            with ui.element("div").classes("aw-push-body"):
                with ui.column().classes("aw-push-left gap-0"):
                    with ui.row().classes("aw-push-target no-wrap items-center").mark("push-target"):
                        ui.icon("fork_right").classes("aw-push-ic")
                        theme.attrs(ui.label(plan.branch or ""), {"title": plan.branch or ""}) \
                            .classes("aw-mono font-semibold aw-name aw-push-src")
                        ui.label("→").classes("aw-mute")
                        self.remote_sel = ui.select(plan.remotes, value=self.remote,
                                                    on_change=lambda e: self._on_remote(e.value)) \
                            .props("dense borderless options-dense aria-label='Remote'") \
                            .classes("aw-push-remote aw-mono").mark("push-remote")
                        ui.label(":").classes("aw-mute")
                        self.target_in = ui.input(value=self.target, autocomplete=plan.branches_on(self.remote),
                                                  on_change=lambda e: self._on_target(e.value)) \
                            .props("dense borderless spellcheck=false") \
                            .classes("aw-push-branch aw-mono").mark("push-target-branch")
                        theme.attrs(self.target_in, {"aria-label": t("git.push.dialog.target_label")})
                        # tooltip on ▾, not on the field: while typing it would cover the error and the note below
                        with ui.button(icon="arrow_drop_down", color=None) \
                                .classes("aw-btn aw-btn--icon aw-push-pick") \
                                .props("flat aria-haspopup=menu") \
                                .mark("push-target-choice") as self.pick_btn:
                            theme.attrs(self.pick_btn, {"aria-label": t("git.push.dialog.known_label")})
                            theme.menu_tip(t("git.push.dialog.known_tip"))
                            self.pick_menu = ui.menu().classes("aw-bm aw-bm-sub").props("max-height=50vh")
                        self.new_tag = ui.label(t("git.push.dialog.new_tag")).classes("aw-tag aw-tag--ready") \
                            .mark("push-new").tooltip(t("git.push.dialog.new_tag_tip"))
                    # polite, not role=alert: the error changes while typing; the reader should not interrupt each key
                    self.target_err = theme.attrs(ui.label(""), {"aria-live": "polite"}) \
                        .classes("aw-error-text aw-push-hint").mark("push-target-error")
                    self.up_hint = ui.label("").classes("aw-note aw-push-hint").mark("push-upstream")
                    self.other_hint = ui.label("").classes("aw-note aw-push-hint").mark("push-other-target")
                    self.list = ui.column().classes("aw-push-list gap-0").mark("push-commits")
                with ui.column().classes("aw-push-right gap-0"):
                    with ui.row().classes("aw-ghead aw-push-files-head no-wrap"):
                        ui.label(t("git.push.dialog.files"))
                        self.files_count = ui.label("").classes("aw-count")
                    self.files = ui.column().classes("aw-push-files gap-0").mark("push-files")
            with ui.row().classes("aw-push-foot no-wrap items-center"):
                self.note = ui.label("").classes("aw-note aw-name flex-1").mark("push-summary")
                with ui.element("div").classes("aw-splitbtn"):
                    self.push_btn = ui.button("Push", color=None, on_click=lambda: self._submit(False)) \
                        .classes("aw-btn aw-btn--pri aw-splitbtn-main").props("no-caps").mark("push-confirm")
                    with ui.button(icon="expand_more", color=None) \
                            .classes("aw-btn aw-btn--pri aw-splitbtn-more") \
                            .props("no-caps aria-haspopup=menu") \
                            .mark("push-more") as self.more_btn:
                        theme.attrs(self.more_btn, {"aria-label": t("git.push.dialog.more_label")})
                        with ui.menu().classes("aw-bm aw-bm-sub"):
                            ui.menu_item("Push", on_click=lambda: self._submit(False)).classes("aw-bm-item") \
                                .mark("push-plain")
                            ui.menu_item(t("git.push.dialog.with_tags"), on_click=lambda: self._submit(True)) \
                                .classes("aw-bm-item").mark("push-tags")
                            with ui.menu_item(on_click=lambda: self._submit(False, self.selected)) \
                                    .classes("aw-bm-item").mark("push-upto") as self.upto_item:
                                self.upto_label = ui.item_section(t("git.push.dialog.upto_selected"))
                                self.upto_tip = ui.tooltip("")
                ui.button(t("common.cancel"), color=None, on_click=lambda: self.dialog.submit(None)) \
                    .classes("aw-btn").props("no-caps").mark("push-cancel")
        card.on("keydown.ctrl.enter", lambda: self._submit(False))
        self._fill_pick()
        self._update_target_ui()
        self._update_upto()

    # --- target --------------------------------------------------------------------------------------------------
    def _fill_pick(self) -> None:
        """Suggestions and ▾ next to the target field: known branches of the chosen remote."""
        names = self.plan.branches_on(self.remote)
        self.target_in.set_autocomplete(names)
        self.pick_menu.clear()
        with self.pick_menu:
            for name in names:
                ui.menu_item(name, on_click=lambda n=name: self.target_in.set_value(n)) \
                    .classes("aw-bm-item aw-mono").mark(f"push-target:{name}")
        self.pick_btn.set_visibility(bool(names))

    def _update_target_ui(self) -> str:
        """Name error, the "new" badge and notes about the upstream for the current remote and target. Returns the error
        (empty = OK)."""
        problem = target_problem(self.target)
        self.target_err.set_text(problem)
        self.target_err.set_visibility(bool(problem))
        if problem:
            self.target_in.classes(add="aw-push-branch--err")
        else:
            self.target_in.classes(remove="aw-push-branch--err")
        self.new_tag.set_visibility(not problem and self.plan.is_new(self.remote, self.target))
        where = f"{self.remote}/{self.target}"
        self.up_hint.set_text(t("git.push.dialog.set_upstream", branch=self.plan.branch, where=where))
        self.up_hint.set_visibility(self.plan.needs_upstream and not problem)
        other = bool(self.plan.upstream) and not problem and \
            (self.remote, self.target) != (self.plan.upstream_remote, self.plan.target_branch)
        self.other_hint.set_text(t("git.push.dialog.other_target", where=where, upstream=self.plan.upstream))
        self.other_hint.set_visibility(other)
        return problem

    async def _on_remote(self, value: object) -> None:
        old, self.remote = self.remote, str(value or "")
        follow = self.target == (self.plan.default_target(old) or "")      # target unchanged: follow the remote
        self._fill_pick()
        if follow:
            self.target = self.plan.default_target(self.remote) or ""
            self.target_in.set_value(self.target)                           # same target: _on_target does not reload
        await self.reload()

    async def _on_target(self, value: object) -> None:
        value = str(value or "").strip()
        if value == self.target:
            return
        self.target = value
        self._edit += 1
        edit = self._edit
        self._token += 1                # loading for the previous target no longer applies
        self._set_ready(False)
        if self._update_target_ui():
            self.commits = []
            self.selected = ""
            self._rows.clear()
            self.list.clear()
            self.files.clear()
            self.files_count.set_text("")
            self.note.set_text("")
            self._update_upto()
            return
        await asyncio.sleep(TYPING_PAUSE)
        if edit == self._edit:
            await self.reload()

    # --- state ---------------------------------------------------------------------------------------------------
    async def reload(self) -> None:
        self._token += 1
        token = self._token
        self.commits = []
        self._rows.clear()
        self.list.clear()
        self._set_ready(False)
        if self._update_target_ui():
            self.note.set_text("")
            return
        with self.list:
            ui.label(t("git.push.dialog.loading")).classes("aw-note aw-push-empty")
        try:
            commits = await self.load_commits(self.remote, self.target)
        except Exception as exc:        # Git, process or stopping: the window must not stay on "Loading …"
            if token == self._token:
                self.list.clear()
                with self.list:
                    ui.label(_error_text(exc)).classes("aw-error-text aw-push-empty").mark("push-error")
                self.note.set_text("")
            return
        if token != self._token or commits is None:     # None: io_bound while the app is stopping
            return
        self.commits = commits
        self._render_commits()
        await self._select(self.commits[0].sha if self.commits else "")

    def _set_ready(self, ready: bool) -> None:
        self._ready = ready
        self.push_btn.set_enabled(ready)
        self.more_btn.set_enabled(ready)

    def _upto_text(self, sha: str) -> str:
        short = next((c.short for c in self.commits if c.sha == sha), sha[:7])
        return tn("git.push.dialog.upto", upto_count(self.commits, sha), short=short)

    def _update_upto(self) -> None:
        """▾ "Push up to …": enabled when an older commit is selected (the newest = a plain push)."""
        on = bool(self.commits) and bool(self.selected) and self.selected != self.commits[0].sha
        self.upto_label.set_text(self._upto_text(self.selected) if on else t("git.push.dialog.upto_selected"))
        self.upto_item.set_enabled(on)
        self.upto_tip.set_text(t("git.push.dialog.upto_tip"))
        self.upto_tip.set_visibility(not on)

    def _render_commits(self) -> None:
        self.list.clear()
        self._rows.clear()
        n = len(self.commits)
        where = f"{self.remote}/{self.target}"
        create = not n and self.plan.is_new(self.remote, self.target)   # a new branch from already published commits
        with self.list:
            if create:
                ui.label(t("git.push.dialog.create_branch", where=where, branch=self.plan.branch)) \
                    .classes("aw-note aw-push-empty").mark("push-new-empty")
            elif not n:
                ui.label(t("git.push.dialog.nothing", where=where)).classes("aw-note aw-push-empty") \
                    .mark("push-empty")
            for i, c in enumerate(self.commits):
                with ui.element("div").classes("aw-row aw-push-commit").props("tabindex=0") \
                        .mark(f"push-commit:{c.short}") as row:
                    theme.attrs(row, {"title": f"{c.short} · {c.author} · {fmt_short(c.time)}"})
                    ui.element("span").classes("aw-push-dot")
                    ui.label(c.subject or t("git.log.no_message")).classes("aw-name flex-1")
                    ui.label(c.short).classes("aw-mono aw-note")
                    row.on("click", lambda _e, s=c.sha: self._select(s))
                    row.on("keydown.enter", lambda _e, s=c.sha: self._select(s))
                    row.on("contextmenu", lambda _e, s=c.sha: self._select(s))
                    with ui.context_menu().classes("aw-bm"):
                        ui.menu_item(tn("git.push.dialog.all", n) if i == 0 else self._upto_text(c.sha),
                                     on_click=lambda s=c.sha: self._submit(False, s)) \
                            .classes("aw-bm-item").mark(f"push-upto:{c.short}")
                self._rows[c.sha] = row
        self.note.set_text(tn("git.push.dialog.note", n, where=where) if n
                           else t("git.push.dialog.note_new", where=where) if create else "")
        self._set_ready(bool(n) or create)

    async def _select(self, sha: str) -> None:
        token = self._token
        self.selected = sha
        for key, row in self._rows.items():
            if key == sha:
                row.classes(add="aw-row--on")
            else:
                row.classes(remove="aw-row--on")
        self._update_upto()
        self.files.clear()
        self.files_count.set_text("")
        if not sha:
            return
        try:
            files = await self.load_files(sha)
        except Exception as exc:        # as with commits; a stale error (another choice, another remote) is not shown
            if sha == self.selected and token == self._token:
                with self.files:
                    ui.label(_error_text(exc)).classes("aw-error-text aw-push-empty")
            return
        if sha != self.selected or token != self._token or files is None:
            return
        self.files_count.set_text(str(len(files)))
        with self.files:
            for folder, items in by_folder(files):
                if folder:
                    with ui.element("div").classes("aw-row aw-push-folder"):
                        ui.icon("folder")
                        theme.attrs(ui.label(folder), {"title": folder}).classes("aw-name")
                        ui.label(str(len(items))).classes("aw-note")
                for f in items:
                    with ui.element("div").classes("aw-row aw-push-file" + (" aw-push-file--in" if folder else "")):
                        ui.icon(tree.icon_for(posixpath.basename(f.path)))
                        theme.attrs(ui.label(posixpath.basename(f.path)), {"title": f.path}).classes("aw-name")
                        ui.element("div").classes("flex-1")
                        ui.label(f.status).classes(f"aw-badge aw-badge--{f.status.lower()}")

    def _submit(self, tags: bool, upto: str | None = None) -> None:
        if not self._ready or target_problem(self.target):  # _ready: commits or a new branch for the CURRENT target
            return
        if upto is not None and upto not in self._rows:     # commit not (or no longer) in the list: send nothing else
            return
        if self.commits and upto == self.commits[0].sha:    # up to the newest = a plain push
            upto = None
        self.dialog.submit(PushChoice(self.remote, self.target, set_upstream=self.plan.needs_upstream, tags=tags,
                                      upto=upto))


def _error_text(exc: Exception) -> str:
    """GitError is already masked and has a text for the user; other exceptions get an intro and credential masking."""
    if isinstance(exc, GitError):
        return str(exc)
    return t("git.push.dialog.load_failed", error=proc.redact(str(exc)) or type(exc).__name__)


async def push_dialog(repo: str, plan: PushPlan, load_commits: LoadCommits, load_files: LoadFiles) -> PushChoice | None:
    # In the page root, not in the trigger's slot: "Push…" is also in menus (▾, branch menu) that close on click.
    with ui.context.client.layout:
        dlg = PushDialog(repo, plan, load_commits, load_files)
    background_tasks.create(dlg.reload(), name="push-dialog")      # the window is open already while commits load
    try:
        return await dlg.dialog
    finally:
        dlg._token += 1                 # late load results are not drawn into a deleted window
        dlg._edit += 1                  # ... and pending typing in the target field does not load again
        dlg.dialog.delete()             # like the other windows: no duplicate markers on the next opening
