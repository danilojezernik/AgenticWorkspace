"""Branch actions in the main window: switch, merge with preview, history, new/rename/delete."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from nicegui import run

from agenticworkspace import events
from agenticworkspace.git import actions as gitactions
from agenticworkspace.git import branches as gitbranches
from agenticworkspace.git import history as githistory
from agenticworkspace.git import log as gitlog
from agenticworkspace.git import operation as gitoperation
from agenticworkspace.git import oplog
from agenticworkspace.git import preview as gitpreview
from agenticworkspace.git.runner import GitError, GitRunner
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components import git_dialogs, toast

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")


class BranchOps:
    """Branch switch, merge with preview, cherry-pick/revert/rebase and new, renamed or deleted branch."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    async def switch_branch(self, name: str) -> bool:
        """True only on an actual switch (“Finish task” continues with the merge)."""
        try:        # `origin/x` switches to local `x` — the notice names the actual branch
            actual = await self.ws.actions.tracked(oplog.label_for(gitbranches.switch_branch), name,
                                                   gitbranches.switch_branch, self.ws.ctx, name)
        except GitError as exc:
            if exc.kind != "dirty":
                self.ws.actions.fail(exc)
                return False
            if not await git_dialogs.confirm(t("git.branch_ops.dirty_title"), f"{exc.message}\n{exc.hint}",
                                             t("git.branch_ops.switch_anyway"), detail=exc.detail):
                return False
            try:
                actual = await self.ws.actions.tracked(oplog.label_for(gitbranches.switch_branch),
                                                       t("git.branch_ops.dirty_what", name=name),
                                                       gitbranches.switch_branch, self.ws.ctx, name, confirmed=True)
            except GitError as exc2:
                self.ws.actions.fail(exc2)
                return False
        if actual is None:          # `run.io_bound` while the app is shutting down
            return False
        toast.notify(t("git.branch_ops.switched", name=actual), type="positive")
        events.publish("git.changed", project_id=self.ws.ctx.id)
        await self.ws.git_status.refresh_changes(force=True)
        return True

    async def branch_changed(self, text: str) -> None:
        toast.notify(text, type="positive")
        self.ws.chrome.log.push(f"{datetime.now():%H:%M:%S}  {text}")
        events.publish("git.changed", project_id=self.ws.ctx.id)
        await self.ws.git_status.refresh_changes(force=True)

    async def preview_merge(self, name: str, merge: bool, *, expect_into: str | None = None,
                            offer_push: bool = True) -> bool:
        """The preview changes nothing; the merge runs only after “Merge” is clicked in the same dialog. True only when
        the merge succeeded (cancel, conflict or error = False). `expect_into` (“Finish task”): merge only if the main
        folder is still on this branch right before it — an agent or terminal can switch it while the dialog is open.
        `offer_push=False`: notice without a “Push” button (“Finish task” offers it after the “Close task” dialog)."""
        try:
            p = await run.io_bound(gitpreview.merge_preview, self.ws.ctx, name)
        except GitError as exc:
            if not merge or exc.kind in ("detached", "same_branch", "bad_rev", "no_commits", "unrelated"):
                self.ws.actions.fail(exc)
                return False
            p = gitpreview.MergePreview("unavailable", name, self.ws.state.branch, reason=str(exc))
        if not (await git_dialogs.preview_dialog(p, merge=merge) and merge):
            return False
        if expect_into is not None:
            try:
                now = await run.io_bound(lambda: gitoperation.current_branch(GitRunner(self.ws.ctx)))
            except GitError as exc:
                self.ws.actions.fail(exc)
                return False
            if now != expect_into:
                text = (t("git.branch_ops.moved_branch", expected=expect_into, now=now) if now
                        else t("git.branch_ops.moved_detached", expected=expect_into))
                toast.notify(text, type="warning", caption=t("git.branch_ops.finish_again"))
                return False
        return await self.ws.actions.guarded(gitactions.merge, name, what=f"{name} → {self.ws.state.branch or 'HEAD'}",
                                             offer_push=offer_push)

    async def history_action(self, key: str, value: str) -> None:
        """Cherry-pick, revert (Git Log) and rebase (branch menu, Git Log): a dialog with the consequences, then the
        same as merge (`guarded`, “Git operations”). A conflict leaves the operation in progress; the Git panel shows it
        (Continue / Abort)."""
        if key == "rebase":
            try:
                plan = await run.io_bound(githistory.rebase_plan, self.ws.ctx, value)
            except GitError as exc:
                self.ws.actions.fail(exc)
                return
            if plan is None:            # `run.io_bound` while the app is shutting down
                return
            if plan.problem:
                toast.notify(plan.problem, type="warning", multi_line=True)
                return
            if plan.fast_forward:
                text = tn("git.branch_ops.rebase_ff", plan.incoming, branch=plan.branch, onto=plan.onto)
            else:
                text = t("git.branch_ops.rebase_text", branch=plan.branch, onto=plan.onto, moving=plan.moving,
                         incoming=plan.incoming)
                if plan.merges:
                    text += " " + t("git.branch_ops.rebase_merges", n=plan.merges)
            text += "\n" + t("git.branch_ops.conflict_stop", op="rebase")
            if await git_dialogs.confirm(t("git.branch_ops.rebase_title", branch=plan.branch, onto=plan.onto), text,
                                         "Rebase"):
                await self.ws.actions.guarded(githistory.rebase, value,
                                              what=t("git.branch_ops.rebase_what", branch=plan.branch, onto=plan.onto))
            return
        why = await run.io_bound(githistory.blocked, self.ws.ctx, "Cherry-pick" if key == "cherry_pick" else "Revert")
        if why:
            toast.notify(why, type="warning", multi_line=True)
            return
        sha, mainline = githistory.parse_spec(value)
        short, branch = sha[:8], self.ws.state.branch or "HEAD"
        if key == "cherry_pick":
            title, fn, kind = "Cherry-pick", githistory.cherry_pick, "pick"
        else:
            title, fn, kind = "Revert", githistory.revert_commit, "revert"
        text = t(f"git.branch_ops.{kind}_text_parent" if mainline else f"git.branch_ops.{kind}_text",
                 sha=short, branch=branch, m=mainline)
        text += "\n" + t("git.branch_ops.conflict_stop", op=title.lower())
        if await git_dialogs.confirm(f"{title} {short}", text, title):
            await self.ws.actions.guarded(fn, sha, mainline, what=f"{short} → {branch}")

    async def new_branch(self, start: str | None = None) -> None:
        # during an operation (merge, rebase …) only `git branch`: a switch would interfere; cstate may be stale
        op = self.ws.state.op or await run.io_bound(gitoperation.detect, self.ws.ctx)

        async def create(name: str, switch: bool) -> str | None:
            switch = switch and op is None
            try:
                what = t("git.branch_ops.new_what_switch" if switch else "git.branch_ops.new_what",
                         name=name, start=start or "HEAD")
                await self.ws.actions.tracked(oplog.label_for(gitbranches.create_branch), what,
                                              gitbranches.create_branch, self.ws.ctx, name, start, switch)
            except GitError as exc:
                return str(exc)
            return None

        status = self.ws.state.status
        detached = start is None and status is not None and status.is_repo and not status.branch and bool(status.head)
        base = status.head if detached else (start or self.ws.state.branch or "HEAD")
        base = base[:8] if gitlog.is_full_sha(base) else base
        name = await git_dialogs.new_branch_dialog(base, create, detached=detached,
                                                   operation=op.title if op is not None else None)
        if name:
            await self.branch_changed(t("git.branch_ops.created", name=name))

    async def rename_branch(self, old: str) -> None:
        async def rename(new: str) -> str | None:
            try:
                await self.ws.actions.tracked(oplog.label_for(gitbranches.rename_branch), f"{old} → {new}",
                                              gitbranches.rename_branch,
                                              self.ws.ctx, old, new)
            except GitError as exc:
                return str(exc)
            return None

        new = await git_dialogs.rename_dialog(old, rename)
        if new:
            await self.branch_changed(t("git.branch_ops.renamed", old=old, new=new))
            await self.ws.parallel.rename_in_tasks(old, new)

    async def delete_branch(self, name: str) -> None:
        try:
            lost = await run.io_bound(gitbranches.lost_commits, self.ws.ctx, name)
        except GitError as exc:
            self.ws.actions.fail(exc)
            return
        if lost:
            text = t("git.branch_ops.delete_unmerged", name=name, n=lost)
            ok, force = t("git.branch_ops.delete_anyway"), True
        else:
            text, ok, force = t("git.branch_ops.delete_text", name=name), t("common.delete"), False
        if not await git_dialogs.confirm(t("git.branch_ops.delete_title"), text, ok):
            return
        try:
            await self.ws.actions.tracked(oplog.label_for(gitbranches.delete_branch), name, gitbranches.delete_branch,
                                          self.ws.ctx, name, force=force)
        except GitError as exc:         # `-d` is stricter than the count (only HEAD and upstream count)
            if exc.kind != "unmerged":
                self.ws.actions.fail(exc)
                return
            if not await git_dialogs.confirm(t("git.branch_ops.delete_title"), exc.message,
                                             t("git.branch_ops.delete_anyway")):
                return
            try:
                await self.ws.actions.tracked(oplog.label_for(gitbranches.delete_branch),
                                              t("git.branch_ops.unmerged_what", name=name), gitbranches.delete_branch,
                                              self.ws.ctx, name, force=True)
            except GitError as exc2:
                self.ws.actions.fail(exc2)
                return
        await self.branch_changed(t("git.branch_ops.deleted", name=name))

    async def checkout_revision(self, rev: str | None = None) -> None:
        """Without `rev`: a dialog to pick a tag or commit. With `rev` (Git Log): confirm the detached HEAD."""
        if rev is None:
            try:
                tags = await run.io_bound(gitbranches.list_tags, self.ws.ctx)
            except GitError as exc:
                self.ws.actions.fail(exc)
                return
            rev = await git_dialogs.revision_dialog(tags)
        elif not await git_dialogs.confirm(t("git.branch_ops.checkout_title"),
                                           t("git.branch_ops.checkout_text", sha=rev[:8]),
                                           t("git.dialog.revision.go")):
            return
        if not rev:
            return
        try:
            short = await self.ws.actions.tracked(oplog.label_for(gitbranches.checkout_revision), rev,
                                                  gitbranches.checkout_revision, self.ws.ctx, rev)
        except GitError as exc:
            if exc.kind != "dirty":
                self.ws.actions.fail(exc)
                return
            if not await git_dialogs.confirm(t("git.branch_ops.dirty_title"), f"{exc.message}\n{exc.hint}",
                                             t("git.branch_ops.switch_anyway"), detail=exc.detail):
                return
            try:
                short = await self.ws.actions.tracked(oplog.label_for(gitbranches.checkout_revision),
                                                      t("git.branch_ops.dirty_what", name=rev),
                                                      gitbranches.checkout_revision, self.ws.ctx, rev, confirmed=True)
            except GitError as exc2:
                self.ws.actions.fail(exc2)
                return
        shown = rev[:8] if gitlog.is_full_sha(rev) else rev
        await self.branch_changed(t("git.branch_ops.checked_out", rev=shown, short=short))
