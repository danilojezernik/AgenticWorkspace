"""Merge Tool in a MODAL DIALOG over the workspace: a three-pane editor (left | result | right) and views for other
conflict kinds. The workspace, terminals and agents stay visible in the background and keep running.

Everything rests on the actual Git state (`git/conflicts.py`). Four separate states: editing the result → saved to
the file → marked resolved in Git → operation finished. Only the user marks, after confirmation."""
from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from nicegui import run, ui

from agenticworkspace import events
from agenticworkspace.core import textio
from agenticworkspace.git import conflicts, oplog, resolve
from agenticworkspace.git.errors import GitError
from agenticworkspace.git.operation import Operation
from agenticworkspace.i18n import t
from agenticworkspace.merge import view as mview
from agenticworkspace.merge.session import Hunk, MergeSession, Part, Text
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import dialogs, git_dialogs, theme, toast
from agenticworkspace.ui.components.editor_tab import format_size, language_for
from agenticworkspace.ui.components.merge_links import MergeLinks

MAX_CHIPS = 7       # up to this many conflicts each has its own number button; above it a drop-down list replaces them
_NAV_KIND = {True: "done", False: "wait"}          # tag class by whether the conflict is resolved
_NAV_STATE = {True: "merge.tool.nav.resolved", False: "merge.tool.nav.unresolved"}     # catalog keys


def tab_key(path: str) -> str:
    return f"merge:{path}"


@dataclass(frozen=True)
class Draft:
    """An unsaved result kept in process memory on a lost connection or a deleted client (e.g. the window was frozen
    longer than `reconnect_timeout` and the page reloaded). Never goes to disk."""
    parts: tuple[Part, ...]     # session parts (choices, manual fixes, also the middle of unresolved parts)
    skipped: frozenset          # rejected non-conflicting changes
    base: str                   # the file content it is based on (if it changed meanwhile: no automatic restore)
    when: datetime

    def session(self) -> MergeSession:
        return MergeSession(list(self.parts), self.skipped)

    @property
    def text(self) -> str:
        """Text for the file (unresolved parts with Git's markers)."""
        return self.session().text()


DRAFTS: dict[tuple[int, str, str], Draft] = {}       # (project, path, op_id) → draft


@dataclass(frozen=True)
class Position:
    """Where the open file is in the list of conflicting files (for the dialog header)."""
    index: int                  # 1-based; 0 = the file is no longer in the list
    total: int
    waiting: int                # unresolved files (including this one)
    blocks: int                 # conflict parts in unresolved files (if known)


class MergeTab:
    """One conflicting file in a modal dialog. The name stays `MergeTab` for callers' compatibility."""

    def __init__(self, ctx: ProjectContext, rel: str, op: Operation | None, cm_theme: str,
                 on_close: Callable[[MergeTab], Awaitable[None] | None],
                 on_changed: Callable[[], None], on_abort: Callable[[], Awaitable[None]],
                 on_state: Callable[[], None], *,
                 position: Callable[[str], Position] | None = None,
                 next_file: Callable[[str], str | None] | None = None,
                 on_next: Callable[[str], Awaitable[None]] | None = None,
                 on_list: Callable[[], Awaitable[None] | None] | None = None) -> None:
        self.ctx, self.rel, self.op = ctx, rel, op
        self.key = tab_key(rel)
        self.name = rel.rpartition("/")[2]
        self.cm_theme = cm_theme
        self.on_close, self.on_changed, self.on_abort, self.on_state = on_close, on_changed, on_abort, on_state
        self.position, self.next_file, self.on_next, self.on_list = position, next_file, on_next, on_list
        self.detail: conflicts.ConflictDetail | None = None
        self.session: MergeSession | None = None
        self.like: textio.TextFile | None = None
        self.saved_text = ""
        self.cur = 0
        self.finished = False
        self.resolved = False
        self.closed = False
        self._closing = False           # the close confirmation is open (guard against a double Esc)
        self.ignored_sha: str | None = None
        self._guard = False
        self._busy = False
        self.result_ed: ui.codemirror | None = None
        self.left_ed: ui.codemirror | None = None
        self.right_ed: ui.codemirror | None = None
        self.editors: list[ui.codemirror] = []
        self.real: dict[str, str | None] = {"left": None, "right": None}     # actual sides (stages 2, 3)
        self.base_text: str | None = None
        self.maps: dict[str, mview.SideMap] = {}
        self.gutters: dict[str, MergeLinks] = {}
        self.side_info: dict[str, ui.label] = {}
        self.labels = {"left": t("merge.side.left"), "right": t("merge.side.right")}
        self._ancestors: list = []      # base per conflict from Git (for the middle column)
        self._nav_sig: tuple | None = None
        self._ready_wait: set[str] = set()      # gutters that have not reported being attached since the build
        self._nav_items: list[tuple] = []      # per conflict: (button, hint, list row, state tag)
        self._relink_handle: asyncio.TimerHandle | None = None
        self._draft_note: tuple[str, Draft] | None = None     # ("auto" | "offer", draft) when the dialog is built
        with ui.dialog().props("no-esc-dismiss no-backdrop-dismiss transition-show=fade transition-hide=fade") \
                .mark("merge-dialog") as self.dialog:
            # `autofocus`: on open Quasar focuses the card (otherwise .q-dialog__inner), so Esc works right away,
            # not only after a click into the dialog
            with ui.card().classes("aw-merge-dialog aw-window") \
                    .props('role=dialog aria-modal=true tabindex=-1 autofocus') as self.card:
                self.card.on("keydown.esc", lambda _e: self.request_close())
                with ui.element("div").classes("aw-mdlg-head"):
                    ui.icon("merge_type").classes("aw-mdlg-ic")
                    with ui.column().classes("gap-0 aw-mdlg-title"):
                        with ui.row().classes("items-center gap-2 no-wrap"):
                            ui.label(t("merge.tool.title")).classes("aw-h2")
                            ui.label(ctx.name).classes("aw-tag aw-tag--scope aw-name") \
                                .tooltip(t("merge.dialog.project"))
                        ui.label(rel).classes("aw-mono aw-note aw-name").mark("merge-path")
                    ui.element("div").classes("flex-1")
                    if op is not None:
                        ui.label(op.summary).classes("aw-note aw-name aw-mdlg-op").mark("merge-operation") \
                            .tooltip(op.summary)
                    self.pos_label = ui.label().classes("aw-tag aw-tag--wait aw-mdlg-pos").mark("merge-files")
                    self.dot = ui.label(t("merge.tool.unsaved")).classes("aw-tag aw-tag--wait") \
                        .mark("merge-unsaved")
                    self.dot.set_visibility(False)
                    close = ui.button(icon="close", color=None, on_click=self.request_close) \
                        .classes("aw-btn aw-btn--icon").props("flat") \
                        .tooltip(t("merge.tool.close_tip")).mark("merge-close")
                    theme.attrs(close, {"aria-label": t("merge.dialog.close_aria")})
                with ui.row().classes("aw-banner aw-banner--warn") as self.banner:
                    ui.icon("warning")
                    self.banner_label = ui.label().classes("flex-1")
                    ui.button(t("merge.tool.reload"), color=None, on_click=self.reload).classes("aw-btn aw-btn--sm") \
                        .props("no-caps").mark("merge-reload")
                    ui.button(t("merge.tool.overwrite"), color=None, on_click=self.overwrite) \
                        .classes("aw-btn aw-btn--sm").props("no-caps").mark("merge-overwrite")
                    ui.button(t("merge.tool.keep"), color=None, on_click=self.keep).classes("aw-btn aw-btn--sm") \
                        .props("no-caps").mark("merge-keep")
                self.banner.set_visibility(False)
                with ui.row().classes("aw-banner aw-banner--info no-wrap").mark("merge-restored") as self.restored:
                    ui.icon("restore")
                    self.restored_label = ui.label().classes("flex-1")
                    self.restore_btn = ui.button(t("merge.tool.restore"), color=None, on_click=self._restore_anyway) \
                        .classes("aw-btn aw-btn--sm").props("no-caps").mark("merge-restore")
                    ui.button(t("merge.tool.discard_restored"), color=None, on_click=self._discard_draft) \
                        .classes("aw-btn aw-btn--sm").props("no-caps").mark("merge-discard-restored")
                self.restored.set_visibility(False)
                self.body = ui.column().classes("aw-merge-body gap-0 flex-nowrap w-full")
        self.update_position()

    # --- dialog -------------------------------------------------------------------------------------------------------
    def open(self) -> None:
        self.dialog.open()

    @property
    def is_open(self) -> bool:
        return bool(self.dialog.value) and not self.closed

    async def request_close(self) -> bool:
        """Closes the dialog; with an unsaved result it asks (save / discard / cancel). False = stays open."""
        if self.closed:
            return True
        if self._closing:               # double Esc / click: a single question
            return False
        if self.pending:
            self._closing = True
            try:
                text = t("merge.tool.close_unsaved" if self.dirty else "merge.tool.close_partly", name=self.name)
                if self.session is not None and self.session.has_work:
                    text += " " + t("merge.tool.close_manual")
                choice = await dialogs.confirm_unsaved(self.name, text)
                if choice == "cancel" or (choice == "save" and not await self.save()):
                    return False
            finally:
                self._closing = False
        self._drop_draft()                  # the user decided (saved or discarded)
        self.dispose()
        result = self.on_close(self)
        if result is not None:
            await result
        return True

    def dispose(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._cancel_relink()
        self.dialog.close()
        self.dialog.clear()
        self.dialog.delete()

    def set_theme(self, cm_theme: str) -> None:
        self.cm_theme = cm_theme
        for ed in self.editors:
            ed.set_theme(cm_theme)

    def update_position(self) -> None:
        if self.position is None or self.closed:
            self.pos_label.set_visibility(False)
            return
        p = self.position(self.rel)
        if p.total == 0:
            self.pos_label.set_visibility(False)
            return
        # Counts files Git has not marked resolved yet — not conflicts in the dialog (the state row shows those), hence
        # no part count from disk: that would still show a conflict at "All conflicts are resolved".
        self.pos_label.set_text(t("merge.tool.pos", index=p.index, total=p.total, waiting=p.waiting) if p.index
                                else t("merge.tool.pos_count", total=p.total, waiting=p.waiting))
        self.pos_label.classes(replace=f"aw-tag aw-mdlg-pos aw-tag--{'wait' if p.waiting else 'done'}")
        self.pos_label.set_visibility(True)

    # --- loading ------------------------------------------------------------------------------------------------------
    @property
    def dirty(self) -> bool:
        """The text for the file (with markers of unresolved parts) differs from the saved one."""
        return (self.result_ed is not None and self.session is not None and not self.finished
                and self.session.text() != self.saved_text)

    @property
    def pending(self) -> bool:
        """Work that would be lost on close: an unsaved result or a hand-edited middle of an unresolved part."""
        return self.dirty or (self.result_ed is not None and self.session is not None and not self.finished
                              and self.session.has_work)

    @property
    def _decided(self) -> bool:
        """Rejections with "×" that are not in the file (a rejected side of an unresolved conflict, a change not taken).
        On close we do not ask (the result is the same), but on a lost connection the draft keeps them."""
        s = self.session
        return (s is not None and self.result_ed is not None and not self.finished
                and (bool(s.skipped) or any(h.resolution is None and h.ignored for h in s.hunks())))

    async def load(self) -> None:
        try:
            self.detail = await run.io_bound(conflicts.load_detail, self.ctx, self.rel)
            self._ancestors = await run.io_bound(conflicts.ancestors, self.ctx, self.detail)
        except GitError as exc:
            self._gone(str(exc))
            return
        except OSError as exc:
            self._gone(t("merge.tool.read_failed", error=exc.strerror or exc))
            return
        if self.closed:                 # closed/replaced while reading: do not build into a deleted dialog
            return
        self._cancel_relink()
        self.body.clear()
        self.result_ed = self.left_ed = self.right_ed = None
        self.editors = []
        self.maps, self.gutters, self.side_info = {}, {}, {}
        self.session = None
        with self.body:
            if self.detail.view == "text":
                self._build_text()
            else:
                self._build_facts()
        self._hide_banner()
        self._show_restored()
        self._refresh()

    # --- draft on a lost connection -----------------------------------------------------------------------------------
    def _draft_key(self) -> tuple[int, str, str]:
        return (self.ctx.id, self.rel, self.op.op_id if self.op else "")

    def stash_draft(self) -> None:
        """An unsaved result stays in process memory (lost connection, deleted client). Idempotent. Without unsaved work
        an old draft is deleted (e.g. the edit was undone)."""
        if self.session is not None and (self.pending or self._decided):
            DRAFTS[self._draft_key()] = Draft(tuple(self.session.parts), self.session.skipped, self.saved_text,
                                              datetime.now())
        elif not self._offered:                 # an offered, still undecided draft stays
            DRAFTS.pop(self._draft_key(), None)

    @property
    def _offered(self) -> bool:
        """The draft is offered (the file changed meanwhile), but the user has not chosen restore or discard yet."""
        return self._draft_note is not None and self._draft_note[0] == "offer"

    def _drop_draft(self) -> None:
        DRAFTS.pop(self._draft_key(), None)
        self._draft_note = None
        if not self.closed:
            self.restored.set_visibility(False)

    def _show_restored(self) -> None:
        note = self._draft_note
        if note is None:
            self.restored.set_visibility(False)
            return
        kind, draft = note
        when = f"{draft.when:%H:%M:%S}"
        text = t("merge.tool.draft_auto" if kind == "auto" else "merge.tool.draft_offer", when=when)
        self.restored_label.set_text(text)
        self.restore_btn.set_visibility(kind == "offer")
        self.restored.set_visibility(True)

    def _restore_anyway(self) -> None:
        note = self._draft_note
        if note is None or self.session is None or self.result_ed is None:
            return
        self.session = note[1].session()
        self.cur = self._first_unresolved()
        self._set_result()
        self._draft_note = ("auto", note[1])
        self._show_restored()
        self._refresh()

    async def _discard_draft(self) -> None:
        self._drop_draft()
        await self.reload()

    def _gone(self, text: str, *, resolved: bool = False) -> None:
        """End of editing in this dialog: the state and the next step (next file / list / close)."""
        self.finished = True
        self.resolved = resolved
        self._cancel_relink()
        self._drop_draft()
        if self.closed:
            return
        self.body.clear()
        self.gutters = {}
        self.result_ed = None
        self.editors = []
        nxt = self.next_file(self.rel) if self.next_file else None
        with self.body:
            with ui.column().classes("aw-empty aw-merge-done w-full").mark("merge-done"):
                ui.icon("check_circle" if resolved else "info")
                ui.label(text).classes("aw-h2")
                if resolved:
                    ui.label(t("merge.tool.done_resolved")).classes("aw-note")
                with ui.row().classes("aw-empty-actions"):
                    if nxt and self.on_next is not None:
                        ui.button(t("merge.tool.next_file", name=nxt.rpartition("/")[2]), icon="arrow_forward",
                                  color=None, on_click=lambda: self.on_next(nxt)) \
                            .classes("aw-btn aw-btn--pri").props("no-caps").mark("merge-next-file")
                    if self.on_list is not None:
                        ui.button(t("merge.tool.conflict_list"), icon="list", color=None, on_click=self._to_list) \
                            .classes("aw-btn" + ("" if nxt else " aw-btn--pri")).props("no-caps") \
                            .mark("merge-list")
                    ui.button(t("common.close"), color=None, on_click=self.request_close).classes("aw-btn") \
                        .props("no-caps").mark("merge-close-done")
        self.dot.set_visibility(False)
        self.update_position()
        self.on_state()

    async def _to_list(self) -> None:
        if await self.request_close() and self.on_list is not None:
            result = self.on_list()
            if result is not None:
                await result

    def mark_gone_if_absent(self, active_paths: set[str]) -> None:
        """After the list refresh: the file is no longer in conflict (resolved, operation finished or aborted)."""
        if self.finished or self.rel in active_paths:
            return
        if self.pending:
            self._show_banner(t("merge.tool.gone_unsaved"))
            return
        self._gone(t("merge.tool.gone"))

    # --- text conflict ------------------------------------------------------------------------------------------------
    def _build_text(self) -> None:
        d = self.detail
        assert d is not None
        lb, rb, bb = d.blobs.get(2), d.blobs.get(3), d.blobs.get(1)
        self.real = {"left": lb.text.text if lb and lb.text else None,
                     "right": rb.text.text if rb and rb.text else None}
        self.base_text = bb.text.text if bb and bb.text else None
        self.like = d.work or (lb.text if lb else None) or (rb.text if rb else None)
        source = d.work.text if d.work else (self.like.text if self.like else "")
        self.session = MergeSession.from_text(source)
        self.session.set_ancestors(self._ancestors)
        self.saved_text = source if d.work else ""
        self._draft_note = None
        self._nav_sig = None
        draft = DRAFTS.get(self._draft_key())
        if draft is not None:
            if draft.base == self.saved_text:       # the file is the same as at the disconnect: restore automatically
                self.session = draft.session()
                self._draft_note = ("auto", draft)
            else:
                self._draft_note = ("offer", draft)
        self.cur = self._first_unresolved()
        op = self.op
        left_label = op.left.label if op else t("merge.side.left")
        right_label = op.right.label if op else t("merge.side.right")
        self.labels = {"left": left_label, "right": right_label}
        with ui.row().classes("aw-merge-bar"):
            prev = ui.button(icon="expand_less", color=None, on_click=lambda: self.goto(-1)) \
                .classes("aw-btn aw-btn--icon").props("flat").tooltip(t("merge.tool.prev_tip")).mark("merge-prev")
            theme.attrs(prev, {"aria-label": t("merge.tool.prev")})
            # the position tag is also the drop-down list of all conflicts (the only navigation above MAX_CHIPS)
            self.pos_chip = ui.button(color=None).classes("aw-chip-btn aw-tag aw-tag--scope aw-num") \
                .props("flat dense no-caps aria-haspopup=menu").mark("merge-position")
            with self.pos_chip:
                # tooltip above the tag: the list opens below it and the tooltip must not cover it
                ui.tooltip(t("merge.tool.all_list")).props('anchor="top middle" self="bottom middle"')
                self.pos_menu = ui.menu().classes("aw-merge-menu").mark("merge-conflict-menu")
            nxt = ui.button(icon="expand_more", color=None, on_click=lambda: self.goto(1)) \
                .classes("aw-btn aw-btn--icon").props("flat").tooltip(t("merge.tool.next_tip")).mark("merge-next")
            theme.attrs(nxt, {"aria-label": t("merge.tool.next")})
            self.chips = ui.row().classes("gap-1 items-center no-wrap aw-merge-chips")
            self.next_btn = ui.button(t("merge.tool.next_unresolved"), icon="arrow_forward", color=None,
                                      on_click=self.goto_unresolved) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost").props("flat no-caps").mark("merge-next-unresolved") \
                .tooltip(t("merge.tool.next_unresolved_tip"))
            ui.element("div").classes("aw-sep")
            for how, label, tip in (("left", "merge.tool.use_left", "merge.tool.use_left_tip"),
                                    ("right", "merge.tool.use_right", "merge.tool.use_right_tip"),
                                    ("both_lr", "merge.tool.use_both_lr", "merge.tool.use_both_lr_tip"),
                                    ("both_rl", "merge.tool.use_both_rl", "merge.tool.use_both_rl_tip")):
                ui.button(t(label), color=None, on_click=lambda _e, h=how: self.apply(h)) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark(f"merge-{how}").tooltip(t(tip))
            ui.button(t("merge.tool.reset"), icon="restart_alt", color=None, on_click=self.reset_current) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost").props("flat no-caps") \
                .tooltip(t("merge.tool.reset_tip")).mark("merge-reset")
            ui.element("div").classes("aw-sep")
            self.undo_btn = ui.button(icon="undo", color=None, on_click=self.undo).classes("aw-btn aw-btn--icon") \
                .props("flat").tooltip(t("merge.tool.undo_tip")).mark("merge-undo")
            theme.attrs(self.undo_btn, {"aria-label": t("merge.tool.undo")})
            self.redo_btn = ui.button(icon="redo", color=None, on_click=self.redo).classes("aw-btn aw-btn--icon") \
                .props("flat").tooltip(t("merge.tool.redo_tip")).mark("merge-redo")
            theme.attrs(self.redo_btn, {"aria-label": t("merge.tool.redo")})
            ui.element("div").classes("flex-1")
            wand = ui.button(icon="auto_fix_high", color=None, on_click=self.auto).classes("aw-btn aw-btn--icon") \
                .props("flat").mark("merge-wand").tooltip(t("merge.tool.auto_tip"))
            theme.attrs(wand, {"aria-label": t("merge.tool.auto")})
            ui.button(t("merge.tool.base"), icon="difference", color=None, on_click=self.show_base) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost").props("flat no-caps").mark("merge-show-base") \
                .tooltip(t("merge.tool.base_tip"))
        with ui.row().classes("aw-merge-hintrow no-wrap"):
            self.hint = ui.label().classes("aw-note aw-merge-hint").mark("merge-hint")
            ui.element("div").classes("flex-1")
            with theme.attrs(ui.row().classes("aw-merge-legend no-wrap"), {"aria-label": t("merge.tool.legend")}):
                for cls, text in (("conf", "merge.tool.legend_conflict"), ("modified", "merge.tool.legend_modified"),
                                  ("added", "merge.tool.legend_added"), ("deleted", "merge.tool.legend_deleted"),
                                  ("ok", "merge.tool.legend_ok")):
                    with ui.row().classes("aw-merge-leg no-wrap"):
                        ui.element("span").classes(f"aw-merge-swatch aw-merge-swatch--{cls}")
                        ui.label(t(text)).classes("aw-note")
        kw = {"language": language_for(self.name)} if language_for(self.name) else {}
        with ui.splitter(value=31, limits=(12, 45)).classes("aw-merge-split") as outer:
            with outer.before:
                self.left_ed = self._side_panel("left", kw)
            with outer.after:
                with ui.splitter(value=55, limits=(30, 85)).classes("aw-merge-split") as inner:
                    with inner.before:
                        with ui.row().classes("aw-merge-mid no-wrap gap-0"):
                            gl_host = ui.element("div").classes("aw-mg-host")
                            with ui.column().classes("aw-merge-col aw-merge-col--res gap-0"):
                                with ui.row().classes("aw-merge-colhead aw-merge-colhead--res no-wrap"):
                                    ui.label(t("merge.tool.result")).classes("font-semibold")
                                    ui.element("div").classes("flex-1")
                                    self.res_state = ui.label().classes("aw-tag aw-tag--wait").mark("merge-state")
                                # a sub-row as for the sides, so the first lines of all three panes line up
                                with ui.row().classes("aw-merge-detail aw-merge-detail--res no-wrap"):
                                    ui.label(t("merge.tool.result_detail")).classes("aw-note aw-name") \
                                        .tooltip(t("merge.tool.result_detail_tip"))
                                    ui.element("div").classes("flex-1")
                                    self.res_info = ui.label().classes("aw-note aw-mono")
                                self.result_ed = ui.codemirror(
                                    self.session.shown_text(), theme=self.cm_theme,
                                    on_change=lambda _: self._edited(),
                                    keymap={"Mod-s": lambda _: self.save(), "Mod-z": lambda _: self.undo(),
                                            "Mod-y": lambda _: self.redo(), "Mod-Shift-z": lambda _: self.redo(),
                                            "Alt-ArrowDown": lambda _: self.goto(1),
                                            "Alt-ArrowUp": lambda _: self.goto(-1)},
                                    **kw).classes("aw-editor aw-merge-ed").mark("merge-result")
                                self.editors.append(self.result_ed)
                            gr_host = ui.element("div").classes("aw-mg-host")
                    with inner.after:
                        self.right_ed = self._side_panel("right", kw)
        with gl_host:
            self.gutters["left"] = MergeLinks(self.left_ed, self.result_ed, "left", self._act, self._gutter_ready) \
                .mark("merge-links-left")
        with gr_host:
            self.gutters["right"] = MergeLinks(self.right_ed, self.result_ed, "right", self._act, self._gutter_ready) \
                .mark("merge-links-right")
        self._ready_wait = {"left", "right"}
        self._footer()
        self._relink()
        self._refresh()

    def _set_hint(self, text: str) -> None:
        """The hint is one line with an ellipsis; the full text stays reachable on hover."""
        self.hint.set_text(text)
        self.hint.props["title"] = text
        self.hint.update()

    def _footer(self, *, text: bool = True) -> None:
        with ui.row().classes("aw-merge-foot"):
            ui.button(t("merge.tool.abort"), color=None, on_click=self.on_abort).classes("aw-btn aw-btn--danger") \
                .props("no-caps").mark("merge-abort").tooltip(t("merge.tool.abort_tip"))
            ui.element("div").classes("flex-1")
            if text:
                ui.label(t("merge.tool.saved_note")).classes("aw-note aw-name")
                ui.button(t("merge.tool.save"), icon="save", color=None, on_click=self.save) \
                    .classes("aw-btn").props("no-caps").tooltip(t("merge.tool.save_tip")).mark("merge-save")
                ui.button(t("merge.tool.mark"), icon="check", color=None, on_click=self.mark_resolved) \
                    .classes("aw-btn aw-btn--pri").props("no-caps").mark("merge-mark-resolved") \
                    .tooltip(t("merge.tool.mark_tip"))

    def _side_panel(self, side: str, kw: dict) -> ui.codemirror:
        op = self.op
        info = (op.left if side == "left" else op.right) if op else None
        title = self.labels[side]
        stage = 2 if side == "left" else 3
        with ui.column().classes(f"aw-merge-col aw-merge-col--{side} gap-0"):
            with ui.row().classes(f"aw-merge-colhead aw-merge-colhead--{side} no-wrap"):
                ui.element("span").classes(f"aw-merge-swatch aw-merge-swatch--{side}")
                ui.label(title).classes("font-semibold aw-name").tooltip(title).mark(f"merge-head-{side}")
                ui.element("div").classes("flex-1")
                self.side_info[side] = ui.label().classes("aw-note aw-num")
            detail = info.detail if info else ""
            sub = t("merge.tool.stage_ro", stage=stage) + (f" · {detail}" if detail else "")
            ui.label(sub).classes("aw-note aw-mono aw-merge-detail aw-name").tooltip(sub)
            ed = ui.codemirror(self.real[side] or "", theme=self.cm_theme, **kw) \
                .classes("aw-editor aw-merge-ed aw-ro").mark(f"merge-side-{side}")
            ed.disable()
            self.editors.append(ed)
        return ed

    def _first_unresolved(self) -> int:
        assert self.session is not None
        for i, h in enumerate(self.session.hunks()):
            if h.resolution is None:
                return i
        return 0

    # --- links and decorations ----------------------------------------------------------------------------------------
    def _relink(self) -> None:
        """Side ↔ result links, decorations of all three panes and data for the gutters (arrows, synchronized
        scrolling)."""
        s = self.session
        if s is None or self.result_ed is None or self.left_ed is None or self.right_ed is None:
            return
        current = f"k{self.cur}"
        for side, ed in (("left", self.left_ed), ("right", self.right_ed)):
            m = mview.build(s, side, self.real.get(side), self.base_text)
            self.maps[side] = m
            if not m.exact:                 # too large or no side content: the pane shows the side from the markers
                text = s.left_text() if side == "left" else s.right_text()
                if ed.value != text:
                    ed.set_value(text)
            classes = mview.side_lines(m)
            sel = next((k for k in m.links if k.id == current), None)
            if sel is not None:
                for n in range(sel.side[0], sel.side[1]):
                    classes[n + 1] = classes.get(n + 1, "") + " aw-cm-sel"
            ed.decorations = [{"kind": "line", "line": n, "class": c.strip()} for n, c in sorted(classes.items())]
            changes = sum(1 for k in m.links if k.kind == "change")
            self.side_info[side].set_text(t("merge.tool.changes", count=changes) if m.exact
                                          else t("merge.tool.marker_view"))
            gutter = self.gutters.get(side)
            if gutter is not None:
                gutter.show(m, current)
        self.result_ed.decorations = self._result_decorations()

    def _result_decorations(self) -> list[dict]:
        s = self.session
        assert s is not None
        total = len(s.shown_text().split("\n"))
        out: list[dict] = []
        r = k = 0
        for p in s.parts:
            if isinstance(p, Text):
                r += len(p.lines)
                continue
            assert isinstance(p, Hunk)
            sel = " aw-cm-sel" if k == self.cur else ""
            shown = p.shown()
            if p.resolution is None:
                cls = f"aw-cm-unres{sel}"                   # unresolved: the base or the hand-edited middle
            else:
                tag = {"left": "l", "right": "r", "both_lr": "b", "both_rl": "b"}.get(p.resolution, "m")
                cls = f"aw-cm-done aw-cm-done--{tag}{sel}"
            if shown:
                out.extend({"kind": "line", "line": r + i + 1, "class": cls} for i in range(len(shown)))
            elif r < total:                 # no lines: a line at the conflict's place
                gap = "aw-cm-gap-above" + (" aw-cm-gap--unres" if p.resolution is None else "")
                out.append({"kind": "line", "line": r + 1, "class": f"{gap}{sel}"})
            r += len(shown)
            k += 1
        for side, m in self.maps.items():
            for link in m.links:
                if link.kind == "change" and link.state == "applied" and link.result[1] > link.result[0]:
                    cls = f"aw-cm-ap aw-cm-ap--{side} aw-cm-ap--{link.change}"      # tone by change kind
                    out.extend({"kind": "line", "line": n + 1, "class": cls}
                               for n in range(*link.result))
        return out

    def _act(self, side: str, link_id: str, act: str) -> None:
        """An arrow in the gutter: applies only to the marked part (a conflict or a non-conflicting change)."""
        s = self.session
        if s is None or act not in ("apply", "ignore") or self.finished:
            return
        stale = self._relink_handle is not None     # edited less than 0.3 s ago: the gutters show old links
        if stale:
            self._cancel_relink()
            self._relink()
        if re.fullmatch(r"k\d{1,6}", link_id):
            n = int(link_id[1:])
            if n >= len(s.hunks()):
                return
            self.cur = n
            if act == "ignore":
                if not s.ignore_side(n, side):
                    return
                if s.hunks()[n].resolution is None:
                    self._set_result()
                    toast.notify(t("merge.tool.rejected_left" if side == "left" else "merge.tool.rejected_right",
                                   n=n + 1), type="info")
                else:                               # both rejected: resolved with what is in the middle
                    self._after_apply(n, "ignored")
                return
            how = s.apply_side(n, side)
            if how is None:
                return
            self._after_apply(n, how)
            return
        if stale:       # change numbers may have shifted: the click is for a display the user did not see
            return
        m = self.maps.get(side)
        link = next((k for k in m.links if k.id == link_id), None) if m else None
        real = self.real.get(side)
        if link is None or link.kind != "change" or link.state != "missing" or real is None:
            return
        if act == "ignore":
            if s.skip_change(side, *link.side):
                self._set_result()
                toast.notify(t("merge.tool.skip_left" if side == "left" else "merge.tool.skip_right"), type="info")
            return
        s.replace_lines(link.result[0], link.result[1], real.split("\n")[link.side[0]:link.side[1]])
        self._set_result()
        toast.notify(t("merge.tool.took_left" if side == "left" else "merge.tool.took_right",
                       start=link.result[0] + 1, end=max(link.result[0] + 1, link.result[1])), type="info")

    def auto(self) -> None:
        """Magic wand: all missing non-conflicting changes and simple conflicts, one undo step."""
        s = self.session
        if s is None or self.finished:
            return
        self._cancel_relink()
        with s.batch():
            moved = mview.apply_missing(s, self.real, self.base_text)
            solved = s.auto_resolve()
        left = s.unresolved_count
        if not moved and not solved:
            toast.notify(t("merge.tool.auto_nothing_left", left=left) if left else t("merge.tool.auto_nothing"),
                         type="info")
            return
        self.cur = self._first_unresolved()
        self._set_result()
        self._reveal()
        toast.notify(t("merge.tool.auto_done_left" if left else "merge.tool.auto_done_all",
                       moved=moved, solved=solved, left=left), type="positive")

    def _refresh(self) -> None:
        s = self.session
        if s is None or self.result_ed is None:
            return
        n = len(s.hunks())
        self.cur = max(0, min(self.cur, max(n - 1, 0)))
        unresolved = s.unresolved_count
        self.pos_chip.set_text(t("merge.tool.pos_chip", index=self.cur + 1, total=n) if n
                               else t("merge.tool.no_parts"))
        self.undo_btn.set_enabled(s.can_undo())
        self.redo_btn.set_enabled(s.can_redo())
        self.pos_chip.set_enabled(n > 0)
        self.next_btn.set_visibility(n > MAX_CHIPS)
        self.next_btn.set_enabled(unresolved > 0)
        self._nav(s)
        if n == 0:
            self._set_hint(t("merge.tool.hint_none"))
        elif unresolved:
            self._set_hint(t("merge.tool.hint_open", left=unresolved, total=n))
        else:
            self._set_hint(t("merge.tool.hint_done"))
        marks = len(resolve.remaining_markers(s.text()))
        self.res_info.set_text(self._info_text())
        if self.dirty:
            self.res_state.set_text(t("merge.tool.unsaved"))
            self.res_state.classes(replace="aw-tag aw-tag--wait")
        elif marks:
            self.res_state.set_text(t("merge.tool.markers_left"))
            self.res_state.classes(replace="aw-tag aw-tag--wait")
        else:
            self.res_state.set_text(t("merge.tool.saved_unmarked"))
            self.res_state.classes(replace="aw-tag aw-tag--ready")
        self.dot.set_visibility(self.dirty)
        self.on_state()

    def _nav(self, s: MergeSession) -> None:
        """Number buttons (up to MAX_CHIPS) and a drop-down list of all conflicts.

        The widgets are built only when the number of conflicts changes (or after the dialog is rebuilt); otherwise only
        those whose state changed (current / resolved) are updated, so typing in the result does not redraw the list.
        """
        hunks = s.hunks()
        states = [(i == self.cur, h.resolution is not None) for i, h in enumerate(hunks)]
        if self._nav_sig is None or len(self._nav_sig) != len(states):
            self._nav_build(states)
        else:
            for i, (old, new) in enumerate(zip(self._nav_sig, states, strict=True)):
                if old != new:
                    self._nav_update(i, old, new)
        self._nav_sig = tuple(states)

    def _nav_build(self, states: list[tuple[bool, bool]]) -> None:
        self.chips.clear()
        self.pos_menu.clear()
        self._nav_items = []
        with_chips = len(states) <= MAX_CHIPS
        for i, (on, done) in enumerate(states):
            kind, state = _NAV_KIND[done], t(_NAV_STATE[done])
            chip = tip = None
            if with_chips:
                with self.chips:
                    chip = ui.button(str(i + 1), color=None, on_click=lambda _e, i=i: self.select(i)) \
                        .classes(f"aw-chip-btn aw-tag aw-tag--{kind}" + (" aw-chip-btn--on" if on else "")) \
                        .props("flat dense")
                    theme.attrs(chip, {"aria-label": t("merge.tool.nav.chip", n=i + 1, state=state)})
                    with chip:
                        tip = ui.tooltip(t("merge.tool.nav.chip", n=i + 1, state=state))
            with self.pos_menu:
                with ui.menu_item(on_click=lambda _e, i=i: self.select(i)) \
                        .classes("aw-merge-menu-item" + (" aw-merge-menu-item--on" if on else "")) \
                        .mark(f"merge-conflict:{i + 1}") as item:
                    ui.label(t("merge.tool.nav.item", n=i + 1)).classes("aw-num")
                    tag = ui.label(state).classes(f"aw-tag aw-tag--{kind}")
            self._nav_items.append((chip, tip, item, tag))

    def _nav_update(self, i: int, old: tuple[bool, bool], new: tuple[bool, bool]) -> None:
        chip, tip, item, tag = self._nav_items[i]
        on, done = new
        if old[0] != on:
            if chip is not None:
                chip.classes(add="aw-chip-btn--on") if on else chip.classes(remove="aw-chip-btn--on")
            item.classes(add="aw-merge-menu-item--on") if on else item.classes(remove="aw-merge-menu-item--on")
        if old[1] != done:
            kind, state = _NAV_KIND[done], t(_NAV_STATE[done])
            gone = f"aw-tag--{_NAV_KIND[not done]}"
            if chip is not None and tip is not None:
                theme.attrs(chip, {"aria-label": t("merge.tool.nav.chip", n=i + 1, state=state)})
                chip.classes(remove=gone, add=f"aw-tag--{kind}")
                tip.set_text(t("merge.tool.nav.chip", n=i + 1, state=state))
            tag.set_text(state)
            tag.classes(remove=gone, add=f"aw-tag--{kind}")

    def _info_text(self) -> str:
        if self.like is None:
            return ""
        eol = "CRLF" if self.like.eol == "\r\n" else "LF"
        mixed = f" · {t('merge.tool.mixed_eol')}" if self.like.mixed_eol else ""
        return f"{self.like.encoding.upper()} · {eol}{mixed}"

    # --- actions on the result ----------------------------------------------------------------------------------------
    def _set_result(self) -> None:
        assert self.session is not None and self.result_ed is not None
        self._guard = True
        try:
            self.result_ed.set_value(self.session.shown_text())
        finally:
            self._guard = False
        self._cancel_relink()
        self._relink()
        self._refresh()

    def _edited(self) -> None:
        if self._guard or self.session is None or self.result_ed is None:
            return
        if self.session.apply_edit(self.result_ed.value):
            self._schedule_relink()
        self._refresh()

    def _schedule_relink(self) -> None:
        """Manual editing: the links are recalculated after a short pause (not on every key press)."""
        self._cancel_relink()
        self._relink_handle = asyncio.get_running_loop().call_later(0.3, self._relink_later)

    def _cancel_relink(self) -> None:
        if self._relink_handle is not None:
            self._relink_handle.cancel()
            self._relink_handle = None

    def _relink_later(self) -> None:
        self._relink_handle = None
        if not self.closed and not self.finished:
            self._relink()

    def apply(self, how: str) -> None:
        if self.session is None or not self.session.hunks():
            toast.notify(t("merge.tool.no_part"), type="warning")
            return
        done = self.cur
        self.session.resolve(done, how)
        self._after_apply(done, how)

    def _after_apply(self, done: int, how: str) -> None:
        assert self.session is not None
        nxt = self._next_unresolved(done)
        if nxt is not None:             # as in JetBrains: on to the next unresolved part
            self.cur = nxt
        self._set_result()
        self._reveal()
        then = t("merge.tool.next_conflict", n=nxt + 1) if nxt is not None else t("merge.tool.all_parts_resolved")
        toast.notify(t(f"merge.tool.applied.{how}", n=done + 1) + " " + then, type="info")

    def _next_unresolved(self, after: int) -> int | None:
        assert self.session is not None
        hunks = self.session.hunks()
        for k in range(1, len(hunks) + 1):
            i = (after + k) % len(hunks)
            if hunks[i].resolution is None:
                return i
        return None

    def reset_current(self) -> None:
        if self.session is None or not self.session.hunks():
            return
        self.session.reset(self.cur)
        self._set_result()

    def undo(self) -> None:
        if self.session is not None and self.session.undo():
            self._set_result()

    def redo(self) -> None:
        if self.session is not None and self.session.redo():
            self._set_result()

    def select(self, n: int) -> None:
        self.cur = n
        self._cancel_relink()
        self._relink()
        self._refresh()
        self._reveal()

    def goto(self, step: int) -> None:
        if self.session is None or not self.session.hunks():
            return
        self.select((self.cur + step) % len(self.session.hunks()))

    def goto_unresolved(self) -> None:
        if self.session is None or not self.session.hunks():
            return
        nxt = self._next_unresolved(self.cur)
        if nxt is None:
            toast.notify(t("merge.tool.all_resolved"), type="info")
            return
        self.select(nxt)

    def _gutter_ready(self, side: str) -> None:
        """A gutter is attached to the editors: on open show the first unresolved conflict (otherwise the panes stay at
        the top and a conflict lower in the file is not visible). Only once per gutter after a build — a later attach
        must not move the view the user set up."""
        if side not in self._ready_wait:
            return
        self._ready_wait.discard(side)
        self._reveal()

    def _reveal(self) -> None:
        """Show the current conflict: it is revealed only in the result, the sides follow by the same anchor mapping as
        when scrolling. Revealing each pane separately fought with following (the side pane stopped even > 100 px off,
        depending on where the user jumped from)."""
        if self.session is None or self.result_ed is None or not self.session.hunks():
            return
        regions = self.session.regions("result")
        if self.cur >= len(regions):
            return
        self.result_ed.reveal_line(max(1, regions[self.cur].start))
        for gutter in self.gutters.values():        # also when the result does not move (the anchors may have changed)
            gutter.run_method("sync")

    async def show_base(self) -> None:
        d = self.detail
        base = d.blobs.get(1) if d else None
        with ui.dialog() as dialog, ui.card().classes("aw-dialog").style("min-width:560px"):
            ui.label(t("merge.tool.base_title")).classes("aw-h2")
            if base is None:
                ui.label(t("merge.tool.base_missing")).classes("aw-note")
            elif base.text is None:
                ui.label(t("merge.tool.base_binary", size=format_size(base.size))).classes("aw-note")
            else:
                ui.codemirror(base.text.text, theme=self.cm_theme).classes("aw-editor aw-ro") \
                    .style("height:320px").disable()
            ui.button(t("common.close"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
        dialog.open()

    # --- saving and marking -------------------------------------------------------------------------------------------
    async def save(self) -> bool:
        if self.session is None or self.like is None or self._busy or self.finished:
            return False
        self._busy = True
        try:
            text = self.session.text()          # unresolved parts go into the file with markers and both sides
            try:
                fp = await run.io_bound(resolve.save_result, self.ctx, self.rel, text, self.like,
                                        self.like.fingerprint)
            except textio.ExternalChange:
                self._show_banner(t("merge.tool.external_kept"))
                return False
            except (OSError, GitError) as exc:
                toast.notify(t("merge.tool.save_failed", error=getattr(exc, "strerror", None) or exc), type="negative")
                return False
            self._saved(text, fp)
            if self.session.has_work:           # else "saved" misleads: an unresolved middle is not in the file
                toast.notify(t("merge.tool.saved_manual"), type="warning")
            return True
        finally:
            self._busy = False

    def _saved(self, text: str, fp: textio.Fingerprint) -> None:
        assert self.like is not None
        self.like = textio.TextFile(text, self.like.encoding, self.like.eol, self.like.mixed_eol,
                                    text.endswith("\n"), fp)
        self.saved_text = text
        self._drop_draft()
        self._hide_banner()
        self._refresh()
        events.publish("message", project_id=self.ctx.id, level="info", text=t("merge.tool.saved_msg", path=self.rel))
        self.on_changed()

    async def overwrite(self) -> None:
        if self.session is None or self.like is None:
            return
        text = self.session.text()
        try:
            fp = await run.io_bound(resolve.save_result, self.ctx, self.rel, text, self.like, None)
        except (OSError, GitError) as exc:
            toast.notify(t("merge.tool.save_failed", error=exc), type="negative")
            return
        self._saved(text, fp)

    async def reload(self) -> None:
        """Discards the edit and reads the file and the stages from Git again."""
        self.ignored_sha = None
        if not self._offered:                   # a discarded edit must not come back on the next load
            DRAFTS.pop(self._draft_key(), None)
        await self.load()

    def keep(self) -> None:
        fp = textio.fingerprint(resolve.worktree_path(self.ctx, self.rel))
        self.ignored_sha = fp.sha1 if fp else "deleted"
        self._hide_banner()

    def _show_banner(self, text: str) -> None:
        self.banner_label.set_text(text)
        self.banner.set_visibility(True)

    def _hide_banner(self) -> None:
        self.banner.set_visibility(False)

    async def check_external(self) -> None:
        if self.finished or self.like is None or self.like.fingerprint is None or self._busy:
            return
        path = resolve.worktree_path(self.ctx, self.rel)
        known = self.like.fingerprint
        try:
            stat = os.stat(path)
        except OSError:
            stat = None
        if stat is not None and stat.st_mtime_ns == known.mtime_ns and stat.st_size == known.size:
            return
        fp = await run.io_bound(textio.fingerprint, path)
        if fp is None:
            if self.ignored_sha != "deleted":
                self._show_banner(t("merge.tool.external_gone"))
            return
        if fp.sha1 == known.sha1 and fp.size == known.size:
            self.like = textio.TextFile(self.like.text, self.like.encoding, self.like.eol, self.like.mixed_eol,
                                        self.like.final_newline, fp)
            return
        if fp.sha1 == self.ignored_sha:
            return
        if not self.pending:
            await self.reload()
            events.publish("message", project_id=self.ctx.id, level="info",
                           text=t("merge.tool.external_reloaded", path=self.rel))
            return
        self._show_banner(t("merge.tool.external_unsaved"))

    async def mark_resolved(self) -> None:
        if self.session is None or self.finished:
            return
        msg = t("merge.tool.mark_text", path=self.rel)
        if resolve.remaining_markers(self.session.text()):
            left = self.session.unresolved_count
            msg += "\n\n" + (t("merge.tool.mark_warn_open", left=left) if left else t("merge.tool.mark_warn_markers"))
        if not await git_dialogs.confirm(t("merge.tool.mark_title"), msg, t("merge.tool.mark_ok")):
            return
        if self.dirty and not await self.save():
            return
        try:
            result = await run.io_bound(oplog.record, self.ctx.id, oplog.label_for(resolve.mark_resolved), self.rel,
                                        resolve.mark_resolved, self.ctx, self.rel)
        except GitError as exc:
            toast.notify(str(exc), type="negative", multi_line=True)
            return
        toast.notify(result.summary, type="positive")
        events.publish("message", project_id=self.ctx.id, level="info", text=result.summary)
        self._gone(t("merge.tool.marked"), resolved=True)
        self.on_changed()

    # --- other conflict kinds -----------------------------------------------------------------------------------------
    def _build_facts(self) -> None:
        d = self.detail
        assert d is not None
        with ui.column().classes("gap-3 p-4 w-full aw-merge-facts"):
            sentence = conflicts.kind_label(d.kind)
            if d.view == "binary":
                sentence = t("merge.tool.binary")
            elif d.view == "too_large":
                sentence = t("merge.tool.too_large")
            ui.label(sentence + ".").classes("aw-h2").mark("merge-description")
            ui.label(t("merge.tool.facts_note")).classes("aw-note")
            with ui.row().classes("gap-3 w-full items-stretch"):
                for stage, title, side in ((2, self.op.left.label if self.op else t("merge.side.left"), "left"),
                                           (3, self.op.right.label if self.op else t("merge.side.right"), "right")):
                    self._fact_card(stage, title, side)
            base = d.blobs.get(1)
            ui.label(t("merge.tool.base_info", size=format_size(base.size), id=base.sha[:10]) if base
                     else t("merge.tool.base_none")).classes("aw-note")
            if self.op is not None:
                ui.label(self.op.summary).classes("aw-note")
        self._footer(text=False)

    def _fact_card(self, stage: int, title: str, side: str) -> None:
        d = self.detail
        assert d is not None
        blob = d.blobs.get(stage)
        with ui.card().classes("aw-card aw-merge-fact").mark(f"merge-side-{side}"):
            ui.label(title).classes("font-semibold")
            if blob is None:
                ui.label(t("merge.tool.side_missing")).classes("aw-note")
            else:
                ui.label(t("merge.tool.blob_text" if blob.text else "merge.tool.blob_binary",
                           size=format_size(blob.size))).classes("aw-note aw-mono")
                ui.label(t("merge.tool.blob_id", id=blob.sha[:12], mode=blob.mode)).classes("aw-note aw-mono")
            with ui.row().classes("gap-2"):
                if blob is not None and blob.text is not None:
                    ui.button(t("merge.tool.preview"), color=None, on_click=lambda _e, b=blob: self.preview(b)) \
                        .classes("aw-btn aw-btn--sm").props("no-caps").mark(f"merge-preview-{side}")
                label = (t("merge.tool.keep_left" if side == "left" else "merge.tool.keep_right") if blob is not None
                         else t("merge.tool.confirm_delete"))
                ui.button(label, color=None, on_click=lambda _e, s=side, b=blob: self.pick_side(s, b is None)) \
                    .classes("aw-btn aw-btn--pri aw-btn--sm").props("no-caps").mark(f"merge-pick-{side}")

    async def preview(self, blob: conflicts.Blob) -> None:
        assert blob.text is not None
        with ui.dialog() as dialog, ui.card().classes("aw-dialog").style("min-width:560px"):
            ui.label(t("merge.tool.content", id=blob.sha[:10])).classes("aw-h2")
            ui.codemirror(blob.text.text, theme=self.cm_theme,
                          **({"language": language_for(self.name)} if language_for(self.name) else {})) \
                .classes("aw-editor aw-ro").style("height:320px").disable()
            ui.button(t("common.close"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
        dialog.open()

    async def pick_side(self, side: str, delete: bool) -> None:
        key = ("merge.tool.pick_delete" if delete
               else "merge.tool.pick_left" if side == "left" else "merge.tool.pick_right")
        if not await git_dialogs.confirm(t("merge.tool.pick_title"), t(key, path=self.rel),
                                         t("merge.tool.confirm_delete" if delete else "merge.tool.keep_version")):
            return
        try:
            result = await run.io_bound(oplog.record, self.ctx.id,
                                        t("merge.tool.oplog_keep_side" if not delete else "merge.tool.confirm_delete"),
                                        t("merge.ws.side_left" if side == "left" else "merge.ws.side_right",
                                          path=self.rel),
                                        resolve.resolve_with_side, self.ctx, self.rel, side)
        except GitError as exc:
            toast.notify(str(exc), type="negative", multi_line=True)
            return
        toast.notify(result.summary, type="positive")
        events.publish("message", project_id=self.ctx.id, level="info", text=result.summary)
        self._gone(t("merge.tool.side_resolved"), resolved=True)
        self.on_changed()

    @property
    def status_text(self) -> str:
        return self._info_text()

