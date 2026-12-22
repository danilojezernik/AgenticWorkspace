"""Git state in the main window: right panel, branch name, Push button, ↑N/↓M badges and the GitHub menu."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nicegui import run, ui

from agenticworkspace.git import actions as gitactions
from agenticworkspace.git import branches as gitbranches
from agenticworkspace.git import conflicts as gitconflicts
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.runner import GitError
from agenticworkspace.github import links as githublinks
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import service
from agenticworkspace.ui.components import browser, theme
from agenticworkspace.ui.components.branch_menu import SHORTCUTS, truncated_tooltip
from agenticworkspace.ui.components.git_panel import GitData

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")

PUSH_KEY = SHORTCUTS["push"]


def state_text(status: gitstatus.RepoStatus | None) -> str:
    """Short state for the status bar: only what is actually known from Git."""
    if status is None:
        return ""
    if not status.is_repo:
        return t("git.status.no_repo")
    if status.conflicts:
        return tn("git.conflicts", len(status.conflicts))
    if status.total == 0:
        return t("git.status.clean")
    return tn("git.changes", status.total)


def git_data(ctx: service.ProjectContext):
    return gitbranches.list_branches(ctx), gitbranches.remotes(ctx), gitbranches.last_fetch(ctx)


class GitStatus:
    """Git state in the window: changes, branch name, Push button, ↑↓ badges and the GitHub menu."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        # --- ⋮ menu › GitHub: URLs from the remotes (no network), opened by the system browser ---
        self.github_shown: dict[str, object] = {}

    def set_branch(self, name: str) -> None:
        self.ws.state.branch = name
        self.ws.chrome.branch_label.set_text(name)
        if self.ws.chrome.top_branch is not None:
            self.ws.chrome.top_branch.set_text(name)
            self.ws.chrome.top_tip.set_text(t("chrome.branch_tip", branch=name))

    async def refresh_changes(self, force: bool = False) -> None:
        """State from Git (in a thread); refreshes the right panel and open diff tabs."""
        try:
            status = await run.io_bound(gitstatus.get_status, self.ws.ctx)
        except GitError as exc:
            self.ws.chrome.changes.show(None, str(exc))
            return
        if status is None:
            return
        changed = self.ws.chrome.changes.last is None or self.ws.chrome.changes.last[0] != status
        self.ws.state.status = status
        self.update_push_button()
        self.update_sync_chips(status)
        if status.is_repo:
            self.set_branch(status.branch or (t("git.status.detached_at", head=status.head) if status.head
                                              else t("git.status.detached")))
        self.ws.chrome.status_state.set_text(state_text(status))
        self.ws.chrome.status_state.classes(add="aw-status--warn" if status.conflicts else "",
                                            remove="" if status.conflicts else "aw-status--warn")
        if self.ws.chrome.changes.last is None or self.ws.chrome.changes.last[0] != status or force:
            for item in list(self.ws.centre.diffs.values()):
                await item.load()
        self.ws.chrome.changes.show(status)
        op, files = self.ws.state.op, self.ws.state.conflict_files
        if status.is_repo and (force or status.conflicts or op is not None or changed):
            try:
                listed = await run.io_bound(gitconflicts.list_conflicts, self.ws.ctx)
            except GitError as exc:
                self.ws.actions.fail(exc)
            else:
                if listed is None:      # io_bound returns None while the app is shutting down
                    return
                op, files = listed[0], tuple(listed[1])
                self.ws.state.op, self.ws.state.conflict_files = op, files
                self.ws.conflicts.update_conflicts()
        last = self.ws.chrome.git_window.panel.last if self.ws.chrome.git_window.panel is not None else None
        if status.is_repo and (force or not last or last[0] is None or last[0].status != status
                               or last[0].operation != op or last[0].conflicts != files
                               or last[0].tasks != self.ws.parallel.task_branches()):
            await self.refresh_git(status, op, files)

    async def refresh_git(self, status: gitstatus.RepoStatus, op=None, files=()) -> None:
        try:
            data = await run.io_bound(git_data, self.ws.ctx)
        except GitError as exc:
            self.ws.chrome.git_window.show_data(None, str(exc))
            return
        if data is None:                # io_bound returns None while the app is shutting down
            return
        branch_list, remotes, fetched = data
        self.ws.chrome.git_window.show_data(GitData(status, branch_list, remotes, fetched, op, tuple(files),
                                                    self.ws.parallel.task_branches()))
        self.ws.chrome.github_panel.set_remotes(remotes)
        try:
            self.update_github_menu(status, remotes)
        except Exception:       # the section is an extra: its error must not stop the Git refresh (Git Log below)
            _log.warning("Could not render the GitHub section of the ⋮ menu", exc_info=True)
        # an open Git Log refreshes when branches or HEAD change (also from outside, e.g. in a terminal)
        await self.ws.chrome.git_window.changed((status.head, tuple((b.name, b.sha) for b in branch_list)))

    def update_github_menu(self, status: gitstatus.RepoStatus, remotes: dict[str, str]) -> None:
        # upstream without "branch.ab" = the branch is gone on the remote (e.g. after a PR merge and Fetch with prune):
        # do not open a 404 page
        gone = status.upstream is not None and status.ahead is None
        if status.detached:
            no_branch = t("git.status.gh_detached")
        elif gone:
            no_branch = t("git.status.gh_gone")
        else:
            no_branch = t("git.status.gh_not_pushed")
        self.render_github_menu(githublinks.links_for(remotes, None if gone else status.upstream), no_branch)

    def render_github_menu(self, links: githublinks.GitHubLinks | None, no_branch: str) -> None:
        """`no_branch`: detail of the Code entry when the selected remote lacks the branch (the repository home page
        opens)."""
        key = (links, no_branch)
        if self.ws.chrome.github_menu is None or self.github_shown.get("key") == key:
            return
        self.github_shown["key"] = key
        self.ws.chrome.github_menu.clear()
        self.ws.chrome.github_menu.set_visibility(links is not None)
        if links is None:
            return
        code_detail = links.branch or no_branch        # branch name as elsewhere: mono
        with self.ws.chrome.github_menu:
            ui.separator()
            ui.label(f"GitHub · {links.slug}").classes("aw-bm-group aw-bm-head").mark("menu-github-repo")
            for name, label, url, detail in (("code", t("git.status.gh_code"), links.code, code_detail),
                                             ("pulls", t("git.status.gh_pulls"), links.pulls, None),
                                             ("actions", t("git.status.gh_actions"), links.actions, None)):
                with ui.menu_item(on_click=lambda u=url: self.open_github(u)).classes("aw-bm-item") \
                        .mark(f"menu-github:{name}"):
                    ui.icon("open_in_new").classes("aw-bm-ic").props("aria-hidden=true")
                    if not detail:
                        ui.label(label).classes("aw-bm-name")
                        continue
                    with ui.element("div").classes("aw-bm-text"):      # second line: the code branch
                        ui.label(label).classes("aw-bm-name")
                        detail_label = ui.label(detail).classes("aw-bm-detail").mark("menu-github-branch")
                        if links.branch:
                            detail_label.classes("aw-mono")
                        truncated_tooltip(detail_label, detail)

    async def open_github(self, url: str) -> None:
        if url.startswith(githublinks.GITHUB):      # the browser only gets github.com, never another URL
            await browser.open_url(url)

    def update_push_button(self) -> None:
        """Push is disabled when there is nothing to send (branch equals upstream) or HEAD is detached; ↑N = commits."""
        btn = self.ws.chrome.git_buttons.get("push")
        status = self.ws.state.status
        if btn is None or self.ws.state.busy or status is None:
            return
        why = gitactions.push_blocked(status)
        ahead = status.ahead or 0
        btn.set_enabled(not why)
        btn.set_text(f"Push ↑{ahead}" if ahead and not why else "Push")
        if not why:
            tip = (tn("git.status.push_tip", ahead, upstream=status.upstream, key=PUSH_KEY)
                   if status.upstream and ahead else t("chrome.push_tip", key=PUSH_KEY))
        elif status.branch:             # the Push dialog opens now too (publishing to another branch or remote)
            tip = t("git.status.push_elsewhere", why=why, key=PUSH_KEY)
        else:                           # detached HEAD: the shortcut only notifies too
            tip = why
        self.ws.chrome.git_tips["push"].set_text(tip)

    def update_sync_chips(self, status) -> None:
        """↑N / ↓M next to the branch in the status bar: visible only when there is something to push or pull (as of the
        last fetch)."""
        if not self.ws.chrome.sync_chips:
            return
        upstream = status.upstream if status.is_repo and status.branch else None
        counts = {"push": (status.ahead or 0) if upstream else 0, "pull": (status.behind or 0) if upstream else 0}
        for key, (chip, tip) in self.ws.chrome.sync_chips.items():
            n = counts[key]
            chip.set_visibility(bool(n))
            if not n:
                continue
            chip.set_text(f"↑{n}" if key == "push" else f"↓{n}")
            text = (tn("git.sync.ahead_tip", n, upstream=upstream, key=PUSH_KEY) if key == "push" else
                    tn("git.sync.behind_tip", n, upstream=upstream, key=SHORTCUTS["pull"]))
            tip.set_text(text)
            theme.attrs(chip, {"aria-label": text})
