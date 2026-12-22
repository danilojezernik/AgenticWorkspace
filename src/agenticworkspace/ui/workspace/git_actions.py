"""Git actions of the main window (each started only by the user): one at a time, reported in a notice and Messages."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import replace as dc_replace
from datetime import datetime
from typing import TYPE_CHECKING

from nicegui import run, ui

from agenticworkspace import events, settings
from agenticworkspace.git import actions as gitactions
from agenticworkspace.git import branches as gitbranches
from agenticworkspace.git import commit as gitcommit
from agenticworkspace.git import log as gitlog
from agenticworkspace.git import oplog
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.runner import GitError
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components import push_dialog, task_finish, toast
from agenticworkspace.ui.components.branch_menu import MenuState

from . import git_status

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")


def save_draft_now(project_id: int, title: str, body: str) -> None:
    settings.set("git.commit_title", title, project_id=project_id)
    settings.set("git.commit_body", body, project_id=project_id)


class GitActions:
    """Git actions of the window: guard and reporting, fetch/pull/push/commit/stage, branch menu and the `branch_action`
    entry."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    async def open_gitlog(self, sha: str | None = None) -> None:
        """Git window in the bottom area (⋮ menu “Git Log”, branch menu, conflicts); `sha`: selects a commit."""
        self.ws.layout.show_bottom("git")
        await self.ws.chrome.git_window.open(sha)

    # --- Git actions (each one started only by the user) ---
    def report(self, result: gitactions.ActionResult, action: toast.Action | None = None) -> None:
        toast.notify(result.summary, type="positive", caption=result.caption or None, action=action)
        self.ws.chrome.log.push(f"{datetime.now():%H:%M:%S}  {result.summary}"
                                + (f" — {result.caption}" if result.caption else ""))
        for line in result.output.splitlines()[:30]:
            self.ws.chrome.log.push(f"    {line}")
        events.publish("git.changed", project_id=self.ws.ctx.id)
        self.ws.state.sync_due = True

    def fail(self, exc: GitError) -> None:
        toast.notify(str(exc), type="negative", multi_line=True)
        self.ws.chrome.log.push(f"{datetime.now():%H:%M:%S}  {exc}")
        for line in exc.detail.splitlines()[:30]:
            self.ws.chrome.log.push(f"    {line}")
        self.ws.state.sync_due = True

    def set_busy(self, name: str | None) -> None:
        """During a Git action the trigger buttons are disabled; the running one shows a progress indicator."""
        self.ws.chrome.changes.set_busy(name is not None)
        for key, btn in self.ws.chrome.git_buttons.items():
            if name is None:
                btn.set_enabled(True)
                btn.set_text(key.capitalize())
                btn.classes(remove="aw-btn--busy")
            else:
                btn.set_enabled(False)
                if key == name:
                    btn.set_text(f"{key.capitalize()} …")
                    btn.classes(add="aw-btn--busy")
        if name is None:
            self.ws.git_status.update_push_button()

    def tracked(self, action: str, what: str, fn, *args, **kwargs):
        """Git action in a thread, logged to the “Git operations” tab (start, end, outcome; no credentials)."""
        return run.io_bound(lambda: oplog.record(self.ws.ctx.id, action, what, fn, *args, **kwargs))

    async def push_action(self, result: gitactions.ActionResult) -> tuple[gitactions.ActionResult, toast.Action | None]:
        """After a successful merge: a “Push” button in the notice (opens the Push dialog), only when a push makes
        sense. An error while reading the state does not spoil the merge — the success notice stays, just without the
        button."""
        try:
            st = await run.io_bound(gitactions.push_offer, self.ws.ctx)
        except Exception:               # noqa: BLE001 — the merge succeeded: success must be reported (notice, refresh)
            _log.warning("Could not read the state after the merge — push not offered", exc_info=True)
            return result, None
        if st is None:
            return result, None
        if st.upstream and not result.caption:
            # upstream without a commit count = the tracked branch is gone (e.g. Fetch with prune)
            caption = (tn("git.actions.push_caption", st.ahead, upstream=st.upstream) if st.ahead else
                       t("git.actions.upstream_gone", upstream=st.upstream))
            result = dc_replace(result, caption=caption)
        return result, self.push_button()

    def push_button(self) -> toast.Action:
        return toast.Action("Push", lambda: self.branch_action("push", None),
                            t("git.actions.push_button_tip", key=git_status.PUSH_KEY))

    async def offer_push_after(self) -> None:
        """“Finish task”: the push offer comes only after the “Close task” dialog — the merge notice (10 s) would expire
        during the dialog. The call is still inside `branch_action`, but the button works once the guard is released
        (right after the flow)."""
        try:
            st = await run.io_bound(gitactions.push_offer, self.ws.ctx)
        except Exception:               # noqa: BLE001 — the offer is optional: push stays in the toolbar and the Git panel
            _log.warning("Could not read the state after finishing the task — push not offered", exc_info=True)
            return
        if st is None:
            return
        caption = (tn("git.actions.push_caption", st.ahead, upstream=st.upstream) if st.upstream and st.ahead else
                   t("git.actions.upstream_gone", upstream=st.upstream) if st.upstream else
                   t("git.actions.no_upstream"))
        # the merge notice was already shown — this one only tells what is new
        toast.notify(t("git.actions.ready_to_push", branch=st.branch), type="positive", caption=caption,
                     action=self.push_button())

    async def guarded(self, fn, *args, what: str = "", offer_push: bool = False, **kwargs) -> bool:
        if self.ws.state.busy:
            toast.notify(t("git.actions.busy"), type="warning")
            return False
        self.ws.state.busy = True
        self.set_busy(getattr(fn, "__name__", ""))
        try:
            result = await self.tracked(oplog.label_for(fn), what, fn, self.ws.ctx, *args, **kwargs)
            action = None
            if offer_push and result is not None:
                result, action = await self.push_action(result)
            self.report(result, action)
            return True
        except GitError as exc:
            self.fail(exc)
            return False
        finally:
            self.ws.state.busy = False
            self.set_busy(None)

    async def run_git(self, name: str) -> None:
        if name == "fetch":
            await self.guarded(gitactions.fetch)
        elif name == "pull":
            try:
                mode = await run.io_bound(gitactions.pull_mode, self.ws.ctx)
            except GitError as exc:
                self.fail(exc)
                return
            toast.notify(t("git.actions.pull_mode", mode=mode), type="info")
            await self.guarded(gitactions.pull, what=t("git.actions.pull_mode_what", mode=mode))
        elif name == "push":
            await self.do_push()
        elif name == "commit":
            self.open_commit()

    async def do_push(self) -> None:
        """“Push commits” dialog: commits to push and their files; the push runs only on confirmation."""
        if self.ws.state.busy:
            toast.notify(t("git.actions.busy"), type="warning")
            return
        try:
            plan = await run.io_bound(gitactions.push_plan, self.ws.ctx)
        except GitError as exc:
            self.fail(exc)
            return
        if plan is None:                # io_bound returns None while the app is shutting down
            return
        if plan.branch is None:
            toast.notify(t("git.error.detached"), type="warning", caption=t("git.error.detached_push_hint"))
            return
        if not plan.remotes:
            toast.notify(t("git.actions.no_remote"), type="warning", caption=t("git.actions.no_remote_hint"))
            return

        async def load_files(sha: str) -> list:
            d = await run.io_bound(gitlog.detail, self.ws.ctx, sha)
            return d.files if d is not None else []

        choice = await push_dialog.push_dialog(
            self.ws.ctx.root.name, plan,
            lambda remote, target: run.io_bound(gitactions.outgoing, self.ws.ctx, remote, target),
            load_files)
        if choice is None:
            return
        what = f"{plan.branch} → {choice.remote}/{choice.target}" \
            + (f" ({t('git.actions.what_upstream')})" if choice.set_upstream else "") \
            + (f" · {t('git.actions.what_tags')}" if choice.tags else "") \
            + (f" · {t('git.actions.what_upto', sha=choice.upto[:7])}" if choice.upto else "")
        await self.guarded(gitactions.push, set_upstream=choice.set_upstream, remote=choice.remote, tags=choice.tags,
                           target=choice.target, upto=choice.upto, what=what)

    def open_commit(self) -> None:
        """The commit is prepared in the right panel (selection + message); the button in the top bar shows it."""
        if not self.ws.layout.shown("right"):
            self.ws.layout.toggle("right")
        self.ws.chrome.changes.focus_message()

    async def do_commit_selected(self, title: str, body: str, picks: list[gitcommit.CommitPick]) -> str | None:
        """Commit ONLY the selected changes. Returns None on success, otherwise the error text (the message stays typed
        in)."""
        if self.ws.state.busy:
            return t("git.actions.busy")
        self.ws.state.busy = True
        self.set_busy("commit")
        try:
            result = await self.tracked(oplog.label_for(gitcommit.commit_selected),
                                        t("git.actions.commit_what", title=title, n=len(picks)),
                                        gitcommit.commit_selected, self.ws.ctx,
                                        gitcommit.message_text(title, body), picks)
        except GitError as exc:
            self.fail(exc)
            if exc.kind != "index_sync":
                return str(exc)
            # the commit IS made, only staging is out of sync: the message is cleared, but the reverse "staged"
            # change of paths from the working tree is NOT selected by default — the next Commit would undo the
            # changes just committed
            await self.ws.git_status.refresh_changes(force=True)
            for p in picks:
                if p.source == "worktree":
                    self.ws.chrome.changes.select("staged", p.path, False)
            return None
        except Exception as exc:        # noqa: BLE001 — an unexpected error must not vanish silently from the panel
            _log.exception("Commit of the selected changes failed")
            toast.notify(t("git.actions.commit_failed", error=exc), type="negative", multi_line=True)
            return t("git.actions.commit_failed_unexpected", error=exc)
        finally:
            self.ws.state.busy = False
            self.set_busy(None)
        if result is None:              # io_bound returns None while the app is shutting down
            return t("git.actions.commit_closing")
        self.report(result)
        await self.ws.git_status.refresh_changes(force=True)
        return None

    def save_draft(self, title: str, body: str) -> None:
        asyncio.ensure_future(run.io_bound(save_draft_now, self.ws.ctx.id, title, body))

    async def stage_changes(self, items: list[gitstatus.FileChange], stage: bool) -> None:
        fn = gitactions.stage if stage else gitactions.unstage
        paths = [c.path for c in items]
        try:
            what = paths[0] if len(paths) == 1 else t("git.actions.files_what", n=len(paths))
            await self.tracked(oplog.label_for(fn), what, fn, self.ws.ctx, paths)
        except GitError as exc:
            self.fail(exc)
            return
        events.publish("git.changed", project_id=self.ws.ctx.id)
        await self.ws.git_status.refresh_changes(force=True)

    async def branch_action(self, key: str, name: str | None) -> None:
        """One entry for all Git actions (branch menu, Git panel, toolbar, ↑N/↓M badges, shortcuts; keys from
        `branch_menu`). One action at a time: a double click or two quick keys would open two dialogs (push first loads
        its plan, only then is it `busy`), and the panel does not know about a pull/fetch running from the toolbar
        (`busy`)."""
        if self.ws.state.acting or (self.ws.state.busy and key not in ("preview", "op_open", "open_task")):
            toast.notify(t("git.actions.busy"), type="warning")
            return
        self.ws.state.acting = True
        try:
            await self._branch_action(key, name)
        finally:
            self.ws.state.acting = False

    async def _branch_action(self, key: str, name: str | None) -> None:
        if key in ("fetch", "pull", "push", "commit"):
            await self.run_git(key)
        elif key in ("new", "new_from"):
            await self.ws.branches.new_branch(name)
        elif key == "revision":
            await self.ws.branches.checkout_revision()
        elif key == "revision_at" and name:
            await self.ws.branches.checkout_revision(name)
        elif key == "switch" and name:
            await self.ws.branches.switch_branch(name)
        elif key in ("preview", "merge") and name:
            await self.ws.branches.preview_merge(name, merge=key == "merge")
        elif key in ("cherry_pick", "revert", "rebase") and name:
            await self.ws.branches.history_action(key, name)
        elif key == "rename" and name:
            await self.ws.branches.rename_branch(name)
        elif key == "delete" and name:
            await self.ws.branches.delete_branch(name)
        elif key == "open_task" and name:
            task_id = next((t.id for t in self.ws.parallel.rows if t.branch == name), None)
            if task_id is not None and self.ws.dock is not None:
                await self.ws.dock.open_task(task_id, resume=True)
        elif key == "finish_task" and name and self.ws.dock is not None:      # `name` = task id (task tab menu)
            await task_finish.finish_task(int(name), switch=self.ws.branches.switch_branch,
                                          merge=lambda branch, into: self.ws.branches.preview_merge(
                                              branch, merge=True, expect_into=into, offer_push=False),
                                          close=self.ws.dock.close_task, offer_push=self.offer_push_after)
        elif key == "op_open":
            await self.ws.conflicts.open_conflicts()
        elif key == "op_continue":
            await self.ws.conflicts.continue_op()
        elif key == "op_abort":
            await self.ws.conflicts.abort_op()

    def menu_state(self, branch_list) -> MenuState:
        status = self.ws.state.status
        return MenuState(tuple(branch_list), status.branch if status else (self.ws.state.branch or None),
                         self.ws.state.op, len([f for f in self.ws.state.conflict_files if f.state != "resolved"]),
                         bool(self.ws.state.busy), len(status.staged) if status else 0,
                         gitactions.push_blocked(status), self.ws.parallel.task_branches())

    async def open_branch_menu(self, from_keyboard: bool = False) -> None:
        if self.ws.chrome.branch_menu is None:
            return
        try:
            branch_list = await run.io_bound(gitbranches.list_branches, self.ws.ctx)
        except GitError as exc:
            self.fail(exc)
            return
        if from_keyboard:       # Esc (Quasar) returns focus to the element focused before opening — make it the badge
            # await: NiceGUI sends updates (menu opening) before messages, so the focus would come too late otherwise
            with contextlib.suppress(TimeoutError):
                await ui.run_javascript(f"getHtmlElement({self.ws.chrome.badge.id}).focus()")
        self.ws.chrome.top_tip.run_method("hide")  # mouse stays on the badge: tooltip would hide the menu search
        self.ws.chrome.branch_menu.show(self.menu_state(branch_list))
