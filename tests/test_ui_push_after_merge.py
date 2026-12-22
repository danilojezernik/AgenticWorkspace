"""Push after a merge: a notice with one action (the “Push” button) and the push offer after a successful merge."""
from __future__ import annotations

import subprocess

from nicegui import ui
from nicegui.testing import User

from agenticworkspace.git import actions as gitactions
from agenticworkspace.git.runner import GitError, GitRunner
from agenticworkspace.projects import service
from agenticworkspace.ui.components import toast
from conftest import git_cmd, wait_until
from test_ui_branch_menu import _open_menu

# --- notice with an action ---


async def test_notice_with_action(user: User) -> None:
    calls: list[int] = []

    @ui.page("/_test_notice")
    def page() -> None:
        ui.button("x", on_click=lambda: toast.notify(
            "Veja »dev« je združena v »test«.", type="positive", caption="2 commita za push na origin/test",
            action=toast.Action("Push", lambda: calls.append(1), "Push — odpre okno Push (Ctrl+Shift+K)"))
        ).mark("trigger")

    await user.open("/_test_notice")
    user.find(marker="trigger").click()
    await user.should_see(marker="toast-action")
    n = next(iter(user.find(marker="toast-action").elements))
    o = n.props["options"]
    assert o["message"] == "Veja »dev« je združena v »test«."
    assert o["caption"] == "2 commita za push na origin/test"
    assert o["classes"] == "aw-toast aw-toast--positive" and o["position"] == "bottom-right"
    assert o["timeout"] == toast.ACTION_TIMEOUT_MS == 10000
    [a] = o["actions"]
    assert a["label"] == "Push" and a["aria-label"] == "Push — odpre okno Push (Ctrl+Shift+K)"
    assert "aw-toast__action" in a["class"] and f"getElement({n.id})" in a[":handler"]
    assert user.notify.messages == []               # does not go through ui.notify
    user.find(marker="toast-action").trigger("action")
    await wait_until(lambda: calls == [1])


async def test_notice_without_action_stays_ui_notify(user: User) -> None:
    @ui.page("/_test_notice2")
    def page() -> None:
        ui.button("x", on_click=lambda: toast.notify("Fetch končan.", type="positive")).mark("trigger")

    await user.open("/_test_notice2")
    user.find(marker="trigger").click()
    await wait_until(lambda: "Fetch končan." in user.notify.messages)
    await user.should_not_see(marker="toast-action")


# --- push offer after a merge ---

MERGED = "Veja »druga« je združena v »main«."


def _remote(tmp_path, root) -> str:
    """Bare remote `origin` with `main` (upstream set); returns the id `origin/main`."""
    bare = tmp_path / "remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(root, "remote", "add", "origin", str(bare))
    git_cmd(root, "push", "-q", "-u", "origin", "main")
    return git_cmd(root, "rev-parse", "origin/main").strip()


async def _merge_other(user: User) -> None:
    await _open_menu(user)
    user.find(marker="branch-menu-branch:druga:merge").click()
    await user.should_see(marker="preview-merge")
    user.find(marker="preview-merge").click()


async def test_merge_offers_push_and_click_opens_dialog(user: User, git_project, tmp_path) -> None:
    pred = _remote(tmp_path, git_project.root)
    await _merge_other(user)
    await user.should_see(marker="toast-action", retries=50)
    n = next(iter(user.find(marker="toast-action").elements))
    assert n.props["options"]["message"] == MERGED
    assert n.props["options"]["caption"] == "2 commita za push na origin/main"  # other branch commit + merge commit
    [a] = n.props["options"]["actions"]
    assert a["label"] == "Push" and a["aria-label"] == "Push — odpre okno Push (Ctrl+Shift+K)"
    user.find(marker="toast-action").trigger("action")
    await user.should_see(marker="push-dialog", retries=40)
    assert git_cmd(git_project.root, "rev-parse", "origin/main").strip() == pred     # nothing was sent


async def test_merge_deleted_upstream_says_branch_is_gone(user: User, git_project, tmp_path) -> None:
    """Upstream is set, but the tracked branch is gone (e.g. Fetch with prune): no commit counts, the button explains
    why."""
    _remote(tmp_path, git_project.root)
    git_cmd(git_project.root, "update-ref", "-d", "refs/remotes/origin/main")
    await _merge_other(user)
    await user.should_see(marker="toast-action", retries=50)
    n = next(iter(user.find(marker="toast-action").elements))
    assert n.props["options"]["caption"] == "Veje origin/main ni več na remotu — push jo objavi znova"


def test_push_offer_does_not_scan_untracked(git_project, tmp_path) -> None:
    """The status header is enough for the offer: `-uall` would stretch "Git action running" in a big project."""
    _remote(tmp_path, git_project.root)
    git_cmd(git_project.root, "merge", "-q", "--no-edit", "druga")
    (git_project.root / "nesledena.txt").write_text("x\n")
    calls: list[list[str]] = []

    class Recorder(GitRunner):
        def run(self, args, **kw):
            calls.append(list(args))
            return super().run(args, **kw)

    st = gitactions.push_offer(git_project, Recorder(git_project))
    assert st is not None and st.ahead == 2 and st.untracked == []
    [status] = [k for k in calls if k[0] == "status"]
    assert "--untracked-files=no" in status and "--untracked-files=all" not in status


async def test_merge_without_remote_no_offer(user: User, git_project) -> None:
    await _merge_other(user)
    await wait_until(lambda: MERGED in user.notify.messages)
    await user.should_not_see(marker="toast-action")


async def test_merge_status_error_no_offer(user: User, git_project, tmp_path, monkeypatch) -> None:
    _remote(tmp_path, git_project.root)

    def fail(*_a, **_k):
        raise GitError("status", "Stanja ni mogoče prebrati.")

    monkeypatch.setattr(gitactions, "push_offer", fail)
    await _merge_other(user)
    await wait_until(lambda: MERGED in user.notify.messages)
    await user.should_not_see(marker="toast-action")


async def test_merge_unexpected_status_error_reports_success(user: User, git_project, tmp_path, monkeypatch) -> None:
    """The merge succeeded: even an unexpected error while reading the state must not swallow the success notice (and
    refresh)."""
    _remote(tmp_path, git_project.root)

    def fail(*_a, **_k):
        raise OSError("git ni dosegljiv")

    monkeypatch.setattr(gitactions, "push_offer", fail)
    await _merge_other(user)
    await wait_until(lambda: MERGED in user.notify.messages)
    await user.should_not_see(marker="toast-action")


async def test_rebase_no_offer(user: User, git_project, tmp_path) -> None:
    _remote(tmp_path, git_project.root)
    git_cmd(git_project.root, "switch", "-q", "druga")      # unpublished branch: a push would make sense (no upstream)
    await _open_menu(user)
    user.find(marker="branch-menu-branch:main:rebase").click()
    await user.should_see(marker="confirm")
    user.find(marker="confirm").click()
    await wait_until(lambda: any(m.startswith("Rebase") for m in user.notify.messages))
    await user.should_not_see(marker="toast-action")


def _conflict_repo(tmp_path):
    """main ← feature with a conflict in a.txt; `main` is on the remote `origin` (upstream), the merge is in
    progress."""
    repo = tmp_path / "repo konflikt"
    repo.mkdir()
    base = "".join(f"vrstica {i}\n" for i in range(1, 11))
    git_cmd(repo, "init", "-q", "-b", "main")
    git_cmd(repo, "config", "user.name", "Test")
    git_cmd(repo, "config", "user.email", "test@example.com")
    (repo / "a.txt").write_text(base, encoding="utf-8")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, "commit", "-q", "-m", "osnova")
    git_cmd(repo, "checkout", "-q", "-b", "feature")
    (repo / "a.txt").write_text(base.replace("vrstica 5", "feature 5"), encoding="utf-8")
    git_cmd(repo, "commit", "-qam", "f")
    git_cmd(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text(base.replace("vrstica 5", "main 5"), encoding="utf-8")
    git_cmd(repo, "commit", "-qam", "m")
    _remote(tmp_path, repo)
    subprocess.run(["git", "merge", "feature"], cwd=repo, capture_output=True)
    return repo


async def test_continue_merge_offers_push(user: User, tmp_path, real_git) -> None:
    repo = _conflict_repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window-blocks:a.txt")
    user.find(marker="conflicts-window:a.txt").click()
    user.find(marker="conflicts-resolve").click()
    await user.should_see(marker="merge-left")
    user.find("merge-left").click()
    user.find("merge-mark-resolved").click()
    await user.should_see("se izvede `git add` samo za to datoteko", retries=30)
    user.find(marker="confirm").click()
    await user.should_see("Vse konfliktne datoteke so razrešene.", retries=50)
    await user.should_see(marker="conflicts-window-continue")
    await wait_until(lambda: next(iter(user.find(marker="conflicts-window-continue").elements)).enabled)
    user.find(marker="conflicts-window-continue").click()
    await user.should_see(marker="continue-message")
    user.find(marker="continue-confirm").click()
    await user.should_see(marker="toast-action", retries=50)
    n = next(iter(user.find(marker="toast-action").elements))
    assert n.props["options"]["message"] == "Merge je zaključen (nastal je merge commit)."
