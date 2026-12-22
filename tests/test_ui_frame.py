"""The /work frame (run 409, §18.6): an empty centre, the empty states of Changes, the status bar, the Git button
lock."""
import asyncio
import subprocess

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.git import actions as gitactions
from agenticworkspace.git.runner import GitError
from agenticworkspace.projects import service
from agenticworkspace.ui.workspace import git_status
from conftest import git_cmd, wait_until


def test_state_text_wording() -> None:
    from agenticworkspace.git.status import RepoStatus
    assert git_status.state_text(RepoStatus(is_repo=False)) == "Ni Git repozitorij"
    assert git_status.state_text(RepoStatus()) == "čisto"


@pytest.fixture
def no_git(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Brez gita"
    root.mkdir()
    (root / "a.txt").write_text("x\n")
    return service.open_project(str(root))


@pytest.fixture
def git_project(tmp_path, real_git):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Git projekt"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    git_cmd(root, "config", "user.name", "Test")
    git_cmd(root, "config", "user.email", "test@example.com")
    (root / "a.txt").write_text("ena\n")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-qm", "x")
    return service.open_project(str(root))


async def test_empty_centre_has_actions(user: User, no_git) -> None:
    await user.open("/work")
    await user.should_see("Nova naloga")
    await user.should_see("Nov terminal")
    await user.should_see("Odpri datoteko")
    user.find(marker="open-file").click()      # focus into the tree search; must not raise
    await user.should_see("Poišči datoteko")


async def test_no_git_empty_state_and_status(user: User, no_git) -> None:
    await user.open("/work")
    await user.should_see("Mapa ni Git repozitorij")
    assert [e.text for e in user.find(marker="status-state").elements] == ["Ni Git repozitorij"]
    with pytest.raises(AssertionError):
        user.find(marker="git-fetch")


async def test_clean_repository_and_status(user: User, git_project) -> None:
    await user.open("/work")
    await user.should_see("Ni sprememb")
    await wait_until(lambda: [e.text for e in user.find(marker="status-state").elements] == ["čisto"])
    await user.should_see("main")


async def test_status_change_count(user: User, git_project) -> None:
    (git_project.root / "b.txt").write_text("1\n")
    (git_project.root / "a.txt").write_text("dva\n")
    await user.open("/work")
    await wait_until(lambda: [e.text for e in user.find(marker="status-state").elements] == ["2 spremembi"])
    await user.should_see("main")


async def test_status_conflict(user: User, git_project) -> None:
    root = git_project.root
    git_cmd(root, "checkout", "-q", "-b", "druga")
    (root / "a.txt").write_text("druga\n")
    git_cmd(root, "commit", "-qam", "d")
    git_cmd(root, "checkout", "-q", "main")
    (root / "a.txt").write_text("main\n")
    git_cmd(root, "commit", "-qam", "m")
    subprocess.run(["git", "merge", "druga"], cwd=root, capture_output=True)
    await user.open("/work")
    await wait_until(lambda: [e.text for e in user.find(marker="status-state").elements] == ["1 konflikt"])


async def test_button_disabled_during_git_action_failure_reported(user: User, git_project, monkeypatch) -> None:
    started = asyncio.Event()
    proceed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow_fetch(ctx):
        loop.call_soon_threadsafe(started.set)
        import time
        t = time.monotonic()
        while not proceed.is_set() and time.monotonic() - t < 5:
            time.sleep(0.02)
        raise GitError("remote", "Oddaljenega repozitorija ni.", "Dodajte remote.")

    slow_fetch.__name__ = "fetch"
    monkeypatch.setattr(gitactions, "fetch", slow_fetch)
    await user.open("/work")
    button = next(iter(user.find(marker="git-fetch").elements))
    user.find(marker="git-fetch").click()
    await asyncio.wait_for(started.wait(), 5)
    assert not button.enabled
    assert not next(iter(user.find(marker="git-push").elements)).enabled
    proceed.set()
    await user.should_see("Oddaljenega repozitorija ni.")
    await wait_until(lambda: button.enabled)


async def test_right_panel_button_exists(user: User, git_project) -> None:
    await user.open("/work")
    assert any(isinstance(e, ui.button) for e in user.find(marker="right-panel").elements)
