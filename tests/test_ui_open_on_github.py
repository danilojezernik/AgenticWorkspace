"""⋮ menu › the “GitHub · owner/repo” section: branch code, pull requests and Actions in the system browser.
The browser is replaced (`webbrowser.open`) — the test never opens a real page."""
import webbrowser

from nicegui import ElementFilter
from nicegui.testing import User

from conftest import git_cmd, wait_until

GH = "https://github.com/ana/demo.git"


def _opened(monkeypatch) -> list[str]:
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url))
    return opened


def _container(user: User):
    with user.client:
        return next(iter(ElementFilter(marker="menu-github", only_visible=False, local_scope=False)))


async def test_github_menu_opens_pages(user: User, git_project, monkeypatch) -> None:
    opened = _opened(monkeypatch)
    root = git_project.root
    git_cmd(root, "remote", "add", "origin", GH)
    git_cmd(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git_cmd(root, "branch", "-q", "--set-upstream-to=origin/main", "main")
    await user.open("/work")
    await user.should_see("GitHub · ana/demo", retries=40)
    branch = next(iter(user.find(marker="menu-github-branch").elements))
    assert branch.text == "main" and "aw-mono" in branch.classes
    user.find(marker="menu-github:code").click()
    await wait_until(lambda: opened == ["https://github.com/ana/demo/tree/main"])
    user.find(marker="menu-github:pulls").click()
    await wait_until(lambda: opened[-1:] == ["https://github.com/ana/demo/pulls"])
    user.find(marker="menu-github:actions").click()
    await wait_until(lambda: opened[-1:] == ["https://github.com/ana/demo/actions"])
    assert len(opened) == 3


async def test_github_menu_without_upstream_opens_repository(user: User, git_project, monkeypatch) -> None:
    opened = _opened(monkeypatch)
    git_cmd(git_project.root, "remote", "add", "origin", GH)
    await user.open("/work")
    await user.should_see(marker="menu-github-repo", retries=40)
    await user.should_see("še ni na GitHubu")
    user.find(marker="menu-github:code").click()
    await wait_until(lambda: opened == ["https://github.com/ana/demo"])


async def test_github_menu_branch_deleted_on_github_opens_repository(user: User, git_project, monkeypatch) -> None:
    """Upstream is set, but the branch is gone on the remote (e.g. after a PR merge and Fetch with prune): do not open a
    404 page."""
    opened = _opened(monkeypatch)
    root = git_project.root
    git_cmd(root, "remote", "add", "origin", GH)
    git_cmd(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git_cmd(root, "branch", "-q", "--set-upstream-to=origin/main", "main")
    git_cmd(root, "update-ref", "-d", "refs/remotes/origin/main")
    await user.open("/work")
    await user.should_see(marker="menu-github-repo", retries=40)
    await user.should_see("veje ni več na GitHubu")
    user.find(marker="menu-github:code").click()
    await wait_until(lambda: opened == ["https://github.com/ana/demo"])


async def test_github_menu_browser_fails_notifies(user: User, git_project, monkeypatch) -> None:
    """`webbrowser.open` returns False (no browser): a notice with the URL and a “Copy address” action."""
    from nicegui import ui
    attempts: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: attempts.append(url) or False)
    written: list[str] = []
    monkeypatch.setattr(ui.clipboard, "write", written.append)
    git_cmd(git_project.root, "remote", "add", "origin", GH)
    await user.open("/work")
    await user.should_see(marker="menu-github-repo", retries=40)
    user.find(marker="menu-github:pulls").click()
    await user.should_see(marker="toast-action", retries=40)
    n = next(iter(user.find(marker="toast-action").elements))
    o = n.props["options"]
    assert attempts == ["https://github.com/ana/demo/pulls"]
    assert o["message"] == "Brskalnika ni bilo mogoče odpreti." and "https://github.com/ana/demo/pulls" in o["caption"]
    [a] = o["actions"]
    assert a["label"] == "Kopiraj naslov"
    user.find(marker="toast-action").trigger("action")
    await wait_until(lambda: written == ["https://github.com/ana/demo/pulls"])


async def test_github_section_error_does_not_stop_git_refresh(user: User, git_project, monkeypatch) -> None:
    """An error while building the GitHub section must not skip the refresh of an open Git Log at the end of
    `refresh_git`."""
    from agenticworkspace.github import links as githublinks
    from agenticworkspace.ui.components.git_window import GitWindow

    def failing(*_a, **_k):
        raise RuntimeError("namerna napaka v testu")

    monkeypatch.setattr(githublinks, "links_for", failing)
    signatures: list[object] = []
    original = GitWindow.changed

    async def changed(self, signature: object) -> None:
        signatures.append(signature)
        await original(self, signature)

    monkeypatch.setattr(GitWindow, "changed", changed)
    git_cmd(git_project.root, "remote", "add", "origin", GH)
    await user.open("/work")
    await wait_until(lambda: signatures, timeout=10)


async def test_github_menu_hidden_without_github_remote(user: User, git_project, monkeypatch) -> None:
    """The section follows the remotes on every Git refresh: GitHub → GitLab (hidden) → GitHub → no remote (hidden)."""
    opened = _opened(monkeypatch)
    root = git_project.root
    git_cmd(root, "remote", "add", "origin", GH)
    await user.open("/work")
    await user.should_see(marker="menu-github-repo", retries=40)
    git_cmd(root, "remote", "set-url", "origin", "https://gitlab.com/ana/demo.git")
    user.find(marker="refresh").click()
    await wait_until(lambda: _container(user).visible is False)
    await user.should_not_see(marker="menu-github:code")
    git_cmd(root, "remote", "set-url", "origin", "git@github.com:bor/drugi.git")
    user.find(marker="refresh").click()
    await user.should_see("GitHub · bor/drugi", retries=40)
    git_cmd(root, "remote", "remove", "origin")
    user.find(marker="refresh").click()
    await wait_until(lambda: _container(user).visible is False)
    assert opened == []
