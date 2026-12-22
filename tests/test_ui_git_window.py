"""Bottom “Git” tool window (as in JetBrains): branch column, log with graph, commit details; it shares the bottom area
with the Terminal, the Git icon is in the left rail right above the settings."""
from __future__ import annotations

import asyncio

from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.git.branches import Branch
from agenticworkspace.git.status import RepoStatus
from agenticworkspace.projects import service
from agenticworkspace.ui.components.git_log import ALL
from agenticworkspace.ui.components.git_panel import GitData, GitPanel
from agenticworkspace.ui.components.git_window import GitWindow, branches_fit
from agenticworkspace.ui.components.layout import RAIL, PanelLayout
from conftest import git_cmd, wait_until
from test_ui_git_log import _repo

MAIN = Branch("main", False, True, "aaaaaaa")
OTHER = Branch("druga", False, False, "bbbbbbb")


async def _noop(*_a) -> None:
    return None


async def test_branch_column_click_selects_branch(user: User) -> None:
    selected: list[str] = []
    panels: list[GitPanel] = []

    @ui.page("/_test_branch_column")
    def page() -> None:
        panels.append(GitPanel(_noop, _noop, _noop, _noop, on_select=selected.append))

    await user.open("/_test_branch_column")
    panels[0].show(GitData(RepoStatus(branch="main"), [MAIN, OTHER]))
    user.find(marker="branch:druga").click()
    await wait_until(lambda: selected == ["druga"])
    user.find(marker="branch:main").trigger("keydown.space")      # role=button: Enter and space
    await wait_until(lambda: selected == ["druga", "main"])
    user.find(marker="git-group:local").trigger("keydown.space")
    await user.should_not_see(marker="branch:main")
    user.find(marker="git-group:local").trigger("keydown.space")
    await user.should_see(marker="branch:main")
    panels[0].set_selected("druga")
    row = next(iter(user.find(marker="branch:druga").elements))
    assert "aw-gtree--sel" in row.classes and row.props["aria-pressed"] == "true"
    panels[0].set_selected(None)
    assert "aw-gtree--sel" not in row.classes and row.props["aria-pressed"] == "false"
    await user.should_not_see(marker="git-commiti")
    await user.should_not_see(marker="git-odpri-log")


def test_branch_column_hides_below_threshold() -> None:
    assert branches_fit(900 + RAIL) and not branches_fit(899 + RAIL)


async def test_git_window_branch_click_filters_and_second_click_clears(user: User, tmp_path, real_git) -> None:
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    windows: list[GitWindow] = []

    @ui.page("/_test_git_window")
    def page() -> None:
        windows.append(GitWindow(ctx, PanelLayout(), on_action=_noop, on_open_conflict=_noop, on_continue=_noop,
                              on_abort=_noop, reason=lambda _k: ""))

    await user.open("/_test_git_window")
    window = windows[0]
    window.show_data(GitData(RepoStatus(branch="main"), [Branch("main", False, True, "1"),
                                                       Branch("feature", False, False, "2")]))
    await window.open()
    await user.should_see("Commitov: 4", retries=40)
    user.find(marker="branch:feature").click()
    await user.should_see("Commitov: 2", retries=40)
    await wait_until(lambda: "aw-gtree--sel" in next(iter(user.find(marker="branch:feature").elements)).classes)
    user.find(marker="branch:feature").click()
    await user.should_see("Commitov: 4", retries=40)
    await wait_until(lambda: "aw-gtree--sel" not in next(iter(user.find(marker="branch:feature").elements)).classes)
    user.find(marker="git-branches-toggle").click()              # branch column hidden by the user's choice
    await user.should_not_see(marker="branch:main")
    user.find(marker="git-branches-toggle").click()
    await user.should_see(marker="branch:main")


async def test_git_window_quick_double_click_on_branch_clears_filter(user: User, tmp_path, real_git) -> None:
    """The second click arrives before the picker (async) writes the filter: it still clears it, does not set it
    again."""
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    windows: list[GitWindow] = []

    @ui.page("/_test_git_window_double")
    def page() -> None:
        windows.append(GitWindow(ctx, PanelLayout(), on_action=_noop, on_open_conflict=_noop, on_continue=_noop,
                              on_abort=_noop, reason=lambda _k: ""))

    await user.open("/_test_git_window_double")
    window = windows[0]
    window.show_data(GitData(RepoStatus(branch="main"), [Branch("main", False, True, "1"),
                                                       Branch("feature", False, False, "2")]))
    await window.open()
    await user.should_see("Commitov: 4", retries=40)
    user.find(marker="branch:feature").click()
    user.find(marker="branch:feature").click()
    await asyncio.sleep(0.3)                                    # both clicks and the picker handled
    await user.should_see("Commitov: 4", retries=40)
    assert window.log.ref_name is None and window.log.branch.value == ALL


async def test_git_window_first_head_change_after_open_refreshes_log(user: User, tmp_path, real_git) -> None:
    """The branch/HEAD signature reported before the window opens is the baseline: the very first change after opening
    refreshes the log."""
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    windows: list[GitWindow] = []

    @ui.page("/_test_git_window_signature")
    def page() -> None:
        windows.append(GitWindow(ctx, PanelLayout(), on_action=_noop, on_open_conflict=_noop, on_continue=_noop,
                              on_abort=_noop, reason=lambda _k: ""))

    await user.open("/_test_git_window_signature")
    window = windows[0]
    await window.changed(("glava-1", ()))                         # Git refresh at startup, window still closed
    await window.open()
    await user.should_see("Commitov: 4", retries=40)
    (repo / "n.txt").write_text("n\n", encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, "commit", "-q", "-m", "nov commit")
    await window.changed(("glava-2", ()))                         # first commit after the window opens
    await user.should_see("Commitov: 5", retries=40)


# --- workspace ---

def _el(user: User, marker: str) -> ui.element:
    return next(iter(user.find(marker=marker).elements))


async def test_left_rail_git_right_above_settings(user: User, git_project) -> None:
    await user.open("/work")
    rail = next(e for e in user.client.elements.values() if "aw-rail" in e.classes)
    marks = [m for c in rail.default_slot.children for m in c._markers]
    assert marks[-3:] == ["rail-terminal", "rail-git", "rail-settings"] and "view-git" not in marks


async def test_git_and_terminal_share_bottom_area(user: User, git_project) -> None:
    await user.open("/work")
    git, term = _el(user, "rail-git"), _el(user, "rail-terminal")
    user.find(marker="rail-git").click()
    await user.should_see(marker="git-window")
    await user.should_see(marker="gitlog-table")              # the log is read only when the window first opens
    await wait_until(lambda: "aw-rail-btn--pressed" in git.classes and "aw-rail-btn--pressed" not in term.classes)
    assert git.props["aria-pressed"] == "true" and "aw-rail-btn--on" not in git.classes
    await user.should_not_see(marker="terminal-pane")         # hidden, not removed (sessions keep running)
    user.find(marker="rail-terminal").click()
    await wait_until(lambda: "aw-rail-btn--pressed" in term.classes and "aw-rail-btn--pressed" not in git.classes)
    await user.should_see(marker="terminal-pane")
    await user.should_not_see(marker="git-window")
    user.find(marker="rail-terminal").click()                   # same window: hide
    await wait_until(lambda: settings.get("ui.panel.bottom.visible") is False)
    assert "aw-rail-btn--pressed" not in term.classes


async def test_git_log_menu_opens_git_window_not_tab(user: User, git_project) -> None:
    await user.open("/work")
    user.find(marker="menu-gitlog").click()
    await user.should_see(marker="git-window")
    await user.should_see(marker="gitlog-table")
    await user.should_not_see(marker="zavihek-gitlog")


async def test_git_window_in_folder_without_git(user: User, tmp_path) -> None:
    settings.set("app.first_run_done", True)
    folder = tmp_path / "brez gita"
    folder.mkdir()
    ctx = service.open_project(str(folder))
    await user.open(f"/work?project={ctx.id}")
    alt9 = {"action": "keydown", "repeat": False, "altKey": True, "ctrlKey": False, "metaKey": False,
            "shiftKey": False, "key": "9", "code": "Digit9", "location": 0}
    await user.should_not_see(marker="git-window")
    user.find(kind=ui.keyboard).trigger("key", alt9)            # Alt+9 and the Git icon work the same (DESIGN §4.10)
    await user.should_see(marker="git-window")
    await user.should_see("Mapa ni Git repozitorij.")
    user.find(kind=ui.keyboard).trigger("key", alt9)            # the second time hides the bottom panel
    await wait_until(lambda: settings.get("ui.panel.bottom.visible") is False)
    user.find(marker="rail-git").click()
    await wait_until(lambda: settings.get("ui.panel.bottom.visible") is True)
    await user.should_see(marker="git-window")
    await user.should_see("Mapa ni Git repozitorij.")
    await user.should_not_see(marker="gitlog-table")
