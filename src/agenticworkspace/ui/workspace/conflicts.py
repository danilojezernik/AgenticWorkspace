"""Git conflicts in the main window: banner, Conflicts dialog, Merge Tool, continue and abort."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nicegui import run

from agenticworkspace.git import operation as gitoperation
from agenticworkspace.git import resolve as gitresolve
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.runner import GitError
from agenticworkspace.i18n import t
from agenticworkspace.ui.components import conflict_list, git_dialogs
from agenticworkspace.ui.components.merge_tool import MergeTab, Position

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")


class Conflicts:
    """Banner and Conflicts dialog, Merge Tool and continuing or aborting a Git operation."""

    seen: dict                                          # project's memory.CONFLICT_SEEN; set by `Workspace.build`

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.merge: MergeTab | None = None              # Merge Tool: one modal dialog at a time

    def active_merge(self) -> MergeTab | None:
        item = self.merge
        return item if item is not None and not item.closed else None

    # --- conflicts ---
    def update_conflicts(self) -> None:
        op, files = self.ws.state.op, self.ws.state.conflict_files
        waiting = [f for f in files if f.state != "resolved"]
        item = self.active_merge()
        if item is not None:
            item.update_position()
            item.mark_gone_if_absent({f.path for f in files})
            # last file resolved or operation finished/aborted: the dialog with finished work is no longer needed —
            # the next step (“Continue …”) is in the conflict list dialog
            if item.finished and not item.pending and (op is None or not waiting):
                item.dispose()
                self.merge = None
        if op is None or not files:
            if op is None:                              # operation finished/aborted: the next conflict is new again
                self.seen["notified"], self.seen["done"] = None, False
            self.ws.chrome.banner.set_visibility(False)
            self.ws.chrome.conflicts_dialog.update(None, ())
        else:
            self.ws.chrome.banner_text.set_text(t(
                "merge.ws.banner", project=self.ws.ctx.name, op=op.title, left=op.left.label, right=op.right.label,
                files=len(files), open=len(waiting)))
            self.ws.chrome.banner.set_visibility(True)
            if self.seen["notified"] != op.op_id:            # new conflict: modal dialog with the files
                self.seen["notified"], self.seen["done"] = op.op_id, not waiting
                if self.active_merge() is None:
                    self.ws.chrome.conflicts_dialog.show(op, files)
            elif not waiting and not self.seen["done"]:       # last one marked resolved: dialog with “Continue …”
                self.seen["done"] = True
                self.ws.chrome.conflicts_dialog.show(op, files)
            else:
                self.ws.chrome.conflicts_dialog.update(op, files)

    def merge_position(self, rel: str) -> Position:
        files = self.ws.state.conflict_files
        paths = [f.path for f in files]
        waiting = [f for f in files if f.state != "resolved"]
        return Position(paths.index(rel) + 1 if rel in paths else 0, len(files), len(waiting),
                        sum(f.blocks or 0 for f in waiting))

    def merge_next(self, exclude: str) -> str | None:
        f = conflict_list.next_unresolved([f for f in self.ws.state.conflict_files if f.path != exclude], after=exclude)
        return f.path if f else None

    async def open_merge(self, rel: str) -> None:
        """Merge Tool in a modal dialog over the workspace; one dialog at a time (another file replaces the first)."""
        current = self.active_merge()
        if current is not None:
            if current.rel == rel:
                current.open()
                return
            if not await current.request_close():
                return
        op = self.ws.state.op
        if op is None:
            # the Changes panel shows a conflict before `list_conflicts` ends (a click right at startup or on a new
            # conflict): without this the dialog would lack side names and commits until closed
            op = await run.io_bound(gitoperation.detect, self.ws.ctx)
            if self.active_merge() is not None:          # another call (double click) opened it meanwhile
                await self.open_merge(rel)
                return
        with self.ws.chrome.merge_host:
            item = MergeTab(self.ws.ctx, rel, op, self.ws.state.cm_theme, self.close_merge, self.ws.request_sync,
                            lambda: self.abort_op(), self.ws.centre.update_status, position=self.merge_position,
                            next_file=self.merge_next, on_next=self.open_merge, on_list=self.open_conflicts)
        self.merge = item
        await item.load()
        if not item.closed:
            item.open()

    def close_merge(self, item: MergeTab) -> None:
        if self.merge is item:
            self.merge = None
        self.ws.centre.update_status()

    async def open_change(self, change: gitstatus.FileChange) -> None:
        if change.group == "conflict":
            await self.open_merge(change.path)
        else:
            await self.ws.centre.open_diff(change)

    async def continue_op(self) -> None:
        op = self.ws.state.op
        if op is None:
            return
        try:
            included = await run.io_bound(gitresolve.included_changes, self.ws.ctx)
            default = await run.io_bound(gitresolve.default_message, self.ws.ctx)
        except GitError as exc:
            self.ws.actions.fail(exc)
            return
        text = await git_dialogs.continue_dialog(op, [c.path for c in included], default)
        if text is None:
            return
        await self.ws.actions.guarded(gitresolve.continue_operation, op, text, what=op.title,
                                      offer_push=op.kind == "merge")

    async def accept_side(self, rel: str, side: str) -> None:
        """Whole file from one side (confirmed in the Conflicts dialog). An open Merge dialog for the same file is
        closed first (it asks about an unsaved result), otherwise it would keep stale content."""
        item = self.active_merge()
        if item is not None and item.rel == rel and not await item.request_close():
            return
        if await self.ws.actions.guarded(gitresolve.resolve_with_side, rel, side,
                                         what=t("merge.ws.side_left" if side == "left" else "merge.ws.side_right",
                                                path=rel)):
            await self.ws.git_status.refresh_changes(force=True)

    async def abort_op(self) -> None:
        op = self.ws.state.op
        if op is None:
            return
        if not await git_dialogs.confirm(t("merge.ws.abort_title", op=op.title.lower()),
                                         t("merge.ws.abort_text", kind=op.kind), t("merge.abort")):
            return
        await self.ws.actions.guarded(gitresolve.abort_operation, op, what=op.title)

    async def open_conflicts(self) -> None:
        if self.ws.state.op is not None and self.ws.state.conflict_files:
            self.ws.chrome.conflicts_dialog.show(self.ws.state.op, self.ws.state.conflict_files)
        else:
            await self.ws.actions.open_gitlog()
