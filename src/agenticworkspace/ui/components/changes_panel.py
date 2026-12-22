"""The right "Changes" panel (like the Commit window in JetBrains IDEs): conflicts, staged, unstaged, untracked — each
row with a checkbox —, a summary of what goes into the commit, the commit subject and description, the Commit and
"Commit & Push…" buttons (a drop-down menu: "Push…" without a new commit).

The selection only shows intent; `git/commit.py::commit_selected` makes the commit only on a click of "Commit" (or
Ctrl+Enter in the message field). Staged rows are selected by default (Git's meaning of the stage), others are not.
The selection and the message draft belong to the project: on switching projects its own are shown."""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from nicegui import ui

from agenticworkspace.git import actions as gitactions
from agenticworkspace.git import commit as gitcommit
from agenticworkspace.git.status import FileChange, RepoStatus, partially_staged
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import tree
from agenticworkspace.ui.components import theme

_GROUPS = (("conflicts", "git.changes_panel.group.conflicts"), ("staged", "git.changes_panel.group.staged"),
           ("unstaged", "git.changes_panel.group.unstaged"), ("untracked", "git.changes_panel.group.untracked"))
_BADGE = {"M": "M", "A": "A", "D": "D", "R": "R", "C": "C", "T": "T", "?": "?", "U": "!"}
TITLE_SOFT_MAX = 72
_SELECTION: dict[int, dict[str, bool]] = {}     # selection per project (kept when switching projects)

OnCommit = Callable[[str, str, list[gitcommit.CommitPick]], Awaitable[str | None]]


def forget_project(project_id: int) -> None:
    """A closed project: the commit selection is forgotten (a reopened project starts with the default selection)."""
    _SELECTION.pop(project_id, None)


def _key(change: FileChange) -> str:
    return f"{change.group}:{change.path}"


class ChangesPanel:
    def __init__(self, on_open: Callable[[FileChange], object],
                 on_stage: Callable[[list[FileChange], bool], object] | None = None, *,
                 on_commit: OnCommit | None = None, on_push: Callable[[], Awaitable[None]] | None = None,
                 on_draft: Callable[[str, str], None] | None = None, project_id: int | None = None,
                 draft: tuple[str, str] = ("", "")) -> None:
        """`on_stage(changes, stage)`: `True` = add to staging, `False` = remove from the stage. `on_commit(subject,
        description, selection)` returns None on success or the error text (the message stays entered)."""
        self.on_open, self.on_stage = on_open, on_stage
        self.on_commit, self.on_push, self.on_draft = on_commit, on_push, on_draft
        self.last: object = None
        self.status: RepoStatus | None = None
        self.selected: dict[str, bool] = _SELECTION.setdefault(project_id, {}) if project_id is not None else {}
        self._boxes: dict[str, ui.checkbox] = {}
        self._group_boxes: dict[str, ui.checkbox] = {}
        self._sync = False
        self._busy = False
        self._committing = False
        self._pushing = False
        self.body = ui.column().classes("aw-pbody gap-0").mark("changes-list")
        self.box: ui.element | None = None
        if on_commit is not None:
            self._build_commit_box(draft)

    # --- list -----------------------------------------------------------------------------------------------------
    def show(self, status: RepoStatus | None, error: str | None = None) -> None:
        state = (status, error)
        if state == self.last:
            return
        self.last = state
        self.status = status if status is not None and status.is_repo and not error else None
        self._prune()
        self.body.clear()
        self._boxes.clear()
        self._group_boxes.clear()
        with self.body:
            if error:
                theme.empty("error", error)
            elif status is None or not status.is_repo:
                theme.empty("folder_off", t("git.error.no_repo"))
            elif status.total == 0:
                theme.empty("check_circle", t("git.changes_panel.no_changes"))
            else:
                partial = partially_staged(status)
                for attr, key in _GROUPS:
                    items: list[FileChange] = getattr(status, attr)
                    if items:
                        self._group(attr, t(key), items, partial)
        self._update_box()

    def _prune(self) -> None:
        """The selection applies only to rows that exist; a new row gets the default (staged = selected). Without a
        status (a read error, e.g. a locked index) the selection stays: a transient error must not wipe it."""
        st = self.status
        if st is None:
            return
        rows = [*st.staged, *st.unstaged, *st.untracked]
        present = {_key(c) for c in rows}
        for k in [k for k in self.selected if k not in present]:
            del self.selected[k]
        for c in rows:
            self.selected.setdefault(_key(c), c.group == "staged")

    def _group(self, group: str, label: str, items: list[FileChange], partial: set[str]) -> None:
        selectable = self.on_commit is not None and group != "conflicts"
        with ui.row().classes("aw-ghead aw-chg-head").mark(f"group:{group}"):
            if selectable:
                gb = ui.checkbox(value=self._group_value(items)).props("dense size=xs") \
                    .classes("aw-chk").mark(f"select-all:{group}")
                theme.attrs(gb, {"aria-label": t("git.changes_panel.select_all", group=label)})
                gb.on_value_change(lambda e, i=items: self._toggle_group(i, e.value))
                self._group_boxes[group] = gb
            ui.label(label)
            ui.label(str(len(items))).classes("aw-count")
            if self.on_stage and group in ("staged", "unstaged", "untracked"):
                ui.element("div").classes("flex-1")
                stage = group != "staged"
                text = t("git.changes_panel.stage_all" if stage else "git.changes_panel.unstage_all")
                theme.attrs(ui.button(icon="add" if stage else "remove", color=None,
                                      on_click=lambda _e, i=items, st=stage: self.on_stage(i, st))
                            .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat"), {"aria-label": text}) \
                    .tooltip(text).mark(f"all:{group}")
        for change in items:
            self._row(change, label, selectable, change.path in partial)

    def _row(self, change: FileChange, label: str, selectable: bool, partial: bool) -> None:
        with ui.element("div").classes("aw-row aw-chg-row").mark(f"change:{change.group}:{change.path}") \
                .props("tabindex=0 role=button") \
                .on("click", lambda _e, c=change: self.on_open(c)) \
                .on("keydown.enter", lambda _e, c=change: self.on_open(c)) as row:
            theme.attrs(row, {"aria-label": f"{label}: {change.path}"})
            if selectable:
                key = _key(change)
                cb = ui.checkbox(value=self.selected.get(key, False)).props("dense size=xs") \
                    .classes("aw-chk").mark(f"select:{change.group}:{change.path}")
                theme.attrs(cb, {"aria-label": t("git.changes_panel.include", path=change.path)})
                cb.on("click.stop", lambda: None)                   # a click on the checkbox does not open the diff
                cb.on_value_change(lambda e, k=key: self._toggle(k, e.value))
                self._boxes[key] = cb
            ui.icon(tree.icon_for(change.name))
            ui.label(change.name).classes("aw-name")
            if change.folder:
                ui.label(change.folder).classes("aw-note aw-mono aw-name aw-dim")
            ui.element("div").classes("flex-1")
            if partial:
                ui.label(t("git.changes_panel.partial")).classes("aw-tag aw-tag--scope aw-chg-part") \
                    .tooltip(t("git.changes_panel.partial_tip"))
            if self.on_stage and change.group in ("staged", "unstaged", "untracked"):
                stage = change.group != "staged"
                verb = t("git.changes_panel.stage" if stage else "git.changes_panel.unstage")
                btn = ui.button(icon="add" if stage else "remove", color=None,
                                on_click=lambda _e, c=change, st=stage: self.on_stage([c], st))
                theme.attrs(btn, {"aria-label": f"{verb}: {change.path}"}) \
                    .classes("aw-btn aw-btn--ghost aw-btn--sm aw-chg-act") \
                    .props("flat dense") \
                    .on("click.stop", lambda: None) \
                    .mark(f"{'stage' if stage else 'unstage'}:{change.path}") \
                    .tooltip(verb)
            kind = change.code.lower() if change.code.isalpha() else "q"
            ui.label(_BADGE.get(change.code, change.code)).classes(f"aw-badge aw-badge--{kind}")
            row.tooltip(change.word + (" " + t("git.changes_panel.from_path", path=change.orig_path)
                                       if change.orig_path else "")
                        + (f" — {change.conflict}" if change.conflict else ""))

    # --- selection ------------------------------------------------------------------------------------------------
    def _group_value(self, items: list[FileChange]) -> bool | None:
        values = {self.selected.get(_key(c), False) for c in items}
        return values.pop() if len(values) == 1 else None

    def _toggle(self, key: str, value: object) -> None:
        if self._sync:
            return
        self.selected[key] = bool(value)
        self._refresh_groups()
        self._update_box()

    def _toggle_group(self, items: list[FileChange], value: object) -> None:
        if self._sync:
            return
        on = value is not False          # undecided (None) → a click selects all
        self._sync = True
        try:
            for c in items:
                self.selected[_key(c)] = on
                box = self._boxes.get(_key(c))
                if box is not None:
                    box.set_value(on)
        finally:
            self._sync = False
        self._refresh_groups()
        self._update_box()

    def _refresh_groups(self) -> None:
        if self.status is None:
            return
        self._sync = True
        try:
            for group, box in self._group_boxes.items():
                box.set_value(self._group_value(getattr(self.status, group)))
        finally:
            self._sync = False

    def select(self, group: str, path: str, value: bool = True) -> None:
        """Selecting a row from code (tests, shortcuts) — the same as a click on the checkbox."""
        key = f"{group}:{path}"
        box = self._boxes.get(key)
        if box is not None:
            box.set_value(value)
        else:
            self._toggle(key, value)

    def picks(self) -> list[gitcommit.CommitPick]:
        st = self.status
        if st is None:
            return []
        out = []
        for c in [*st.staged, *st.unstaged, *st.untracked]:
            if self.selected.get(_key(c)):
                source = "index" if c.group == "staged" else "worktree"
                out.append(gitcommit.CommitPick(c.path, source, c.orig_path,
                                                c.index_sha if source == "index" else ""))
        return out

    # --- commit -----------------------------------------------------------------------------------------------------
    def _build_commit_box(self, draft: tuple[str, str]) -> None:
        with ui.element("div").classes("aw-commit").mark("commit-box") as self.box:
            with ui.row().classes("aw-commit-sum no-wrap items-center"):
                ui.icon("playlist_add_check")
                self.summary = ui.label().classes("aw-name flex-1").mark("commit-summary")
                self.detail_btn = ui.button(t("common.show"), color=None, on_click=self._toggle_detail) \
                    .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps").mark("commit-show")
            self.detail = ui.column().classes("aw-commit-detail gap-0").mark("commit-list")
            self.detail.set_visibility(False)
            self.notes = ui.column().classes("aw-commit-notes gap-0")
            self.title = ui.input(value=draft[0], placeholder=t("git.changes_panel.title_placeholder")) \
                .props("outlined dense maxlength=200") \
                .classes("w-full aw-commit-title").mark("commit-subject")
            theme.attrs(self.title, {"aria-label": t("git.changes_panel.title_label")})
            self.text = ui.textarea(value=draft[1], placeholder=t("git.changes_panel.body_placeholder")) \
                .props("outlined dense autogrow") \
                .classes("w-full aw-commit-body").mark("commit-description")
            theme.attrs(self.text, {"aria-label": t("git.changes_panel.body_label")})
            self.hint = ui.label().classes("aw-note aw-commit-hint").mark("commit-hint")
            self.error = ui.label().classes("aw-error-text").mark("commit-error")
            self.error.set_visibility(False)
            with ui.row().classes("aw-commit-actions items-center"):
                self.commit_btn = ui.button("Commit", icon="check", color=None, on_click=self.commit) \
                    .classes("aw-btn aw-btn--pri").props("no-caps").mark("commit-button")
                with self.commit_btn:
                    self.commit_tip = ui.tooltip(t("git.changes_panel.commit_tip"))
                with ui.element("div").classes("aw-splitbtn"):
                    self.commit_push_btn = ui.button(t("git.changes_panel.commit_push"), color=None,
                                                     on_click=lambda: self.commit(push=True)) \
                        .classes("aw-btn aw-splitbtn-main").props("no-caps").mark("commit-push-button")
                    with self.commit_push_btn:
                        self.commit_push_tip = ui.tooltip(t("git.changes_panel.commit_push_tip"))
                    with theme.attrs(ui.button(icon="expand_more", color=None).classes("aw-btn aw-splitbtn-more")
                                     .props("no-caps aria-haspopup=menu").mark("push-menu"),
                                     {"aria-label": t("git.changes_panel.push_only")}):
                        theme.menu_tip(t("git.changes_panel.push_only"))
                        with ui.menu().classes("aw-bm aw-bm-sub"):
                            with ui.menu_item(on_click=self._push).classes("aw-bm-item").mark("push-button") \
                                    as self.push_item:
                                ui.icon("upload").classes("aw-bm-ic")
                                self.push_label = ui.label("Push…").classes("aw-bm-name")
                                self.push_tip = ui.tooltip("")
                ui.label("Ctrl+Enter").classes("aw-kbd aw-commit-kbd").tooltip(t("git.changes_panel.kbd_tip"))
        self.title.on_value_change(lambda _e: self._on_text())
        self.text.on_value_change(lambda _e: self._on_text())
        for field in (self.title, self.text):
            field.on("keydown.ctrl.enter", lambda _e: self.commit())
            field.on("blur", lambda _e: self._save_draft())

    def _toggle_detail(self) -> None:
        self.detail.set_visibility(not self.detail.visible)
        self.detail_btn.set_text(t("common.hide" if self.detail.visible else "common.show"))

    def _on_text(self) -> None:
        if self.error.visible and (self.title.value or "").strip():
            self.error.set_visibility(False)
        self._update_hint()

    def _update_hint(self) -> None:
        n = len((self.title.value or "").strip())
        if n > TITLE_SOFT_MAX:
            self.hint.set_text(tn("git.changes_panel.title_long", n, max=TITLE_SOFT_MAX))
            self.hint.classes(add="aw-warn-text", remove="aw-note")
        else:
            self.hint.set_text("")
            self.hint.classes(add="aw-note", remove="aw-warn-text")

    def _save_draft(self) -> None:
        if self.on_draft is not None and self.box is not None:
            self.on_draft(self.title.value or "", self.text.value or "")

    def draft(self) -> tuple[str, str]:
        return (self.title.value or "", self.text.value or "") if self.box is not None else ("", "")

    def focus_message(self) -> None:
        if self.box is not None:
            self.title.run_method("focus")

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_box()

    def _blocked(self) -> str | None:
        st = self.status
        if st is None:
            return t("git.error.no_repo") if self.last and self.last[0] is not None \
                else t("git.changes_panel.state_unknown")
        if st.conflicts:
            return t("git.changes_panel.conflicts_first")
        return None

    def _update_box(self) -> None:
        if self.box is None:
            return
        st = self.status
        self.box.set_visibility(st is not None)
        if st is None:
            return
        picks = self.picks()
        plan = gitcommit.plan(st, picks)
        blocked = self._blocked()
        n = len(plan.paths)
        if blocked:
            self.summary.set_text(blocked)
        elif not n:
            self.summary.set_text(t("git.changes_panel.nothing_selected"))
        else:
            parts = []
            if plan.from_index:
                parts.append(t("git.changes_panel.from_index", n=plan.from_index))
            if plan.from_worktree:
                parts.append(t("git.changes_panel.from_worktree", n=plan.from_worktree))
            self.summary.set_text(tn("git.changes_panel.summary", n, parts=", ".join(parts)))
        self.detail_btn.set_visibility(bool(n))
        self.detail.clear()
        with self.detail:
            for p in plan.paths:
                ui.label(p).classes("aw-mono aw-note aw-name")
        self.notes.clear()
        with self.notes:
            for note in plan.notes:
                ui.label(note).classes("aw-note aw-commit-note")
            left = [c for c in st.staged if not self.selected.get(_key(c))]
            if left and n:
                ui.label(tn("git.changes_panel.left_staged", len(left))) \
                    .classes("aw-note aw-commit-note").mark("commit-left-staged")
        can = not blocked and not self._busy and not self._committing
        self.commit_btn.set_enabled(can and bool(n))
        self.commit_tip.set_text(blocked or t("git.changes_panel.commit_tip" if n else "git.changes_panel.mark_first"))
        why = gitactions.push_blocked(st)
        # detached HEAD: a commit would be made, but no push — so only a plain Commit ("no commits" does not apply here:
        # after the commit there will be a new one)
        detached = why if st.is_repo and not st.branch else ""
        self.commit_push_btn.set_enabled(can and bool(n) and not detached)
        self.commit_push_tip.set_text(blocked or detached or t("git.changes_panel.commit_push_tip" if n
                                                               else "git.changes_panel.mark_first"))
        ahead = st.ahead or 0
        self.push_label.set_text(f"Push… ↑{ahead}" if ahead and not why else "Push…")
        self.push_item.set_enabled(not self._busy and not why)
        self.push_tip.set_text(why or t("git.changes_panel.push_tip"))

    def _show_error(self, text: str) -> None:
        self.error.set_text(text)
        self.error.set_visibility(True)

    async def commit(self, push: bool = False) -> None:
        """Commit of the selected changes; `push=True` ("Commit & Push…") opens the Push window after success."""
        if self.on_commit is None or self._committing:
            return
        blocked = self._blocked()
        if blocked:
            self._show_error(blocked)
            return
        picks = self.picks()
        if not picks:
            self._show_error(t("git.changes_panel.pick_one"))
            return
        title = " ".join((self.title.value or "").split())
        if not title:
            self._show_error(t("git.changes_panel.title_missing"))
            self.title.run_method("focus")
            return
        self.error.set_visibility(False)
        self._committing = True
        self._update_box()
        try:
            err = await self.on_commit(title, self.text.value or "", picks)
        finally:
            self._committing = False
        if err:
            self._show_error(err)                # the message stays entered
        else:
            self.title.set_value("")
            self.text.set_value("")
            self._save_draft()
        self._update_box()
        if push and not err:
            await self._push()

    async def _push(self) -> None:
        if self.on_push is None or self._pushing:       # a double click does not open two windows for the upstream
            return
        self._pushing = True
        try:
            await self.on_push()
        finally:
            self._pushing = False
