"""The Git Log tab on the workspace page and the Git operations log (temporary repository, real Git)."""
import threading

from nicegui.testing import User

from agenticworkspace.git import oplog
from agenticworkspace.projects import service
from conftest import git_cmd, wait_until


def _repo(tmp_path):
    r = tmp_path / "repo zgodovina"
    r.mkdir()
    git_cmd(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("a\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "osnova")
    git_cmd(r, "checkout", "-q", "-b", "feature")
    (r / "f.txt").write_text("f\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "feature dela")
    git_cmd(r, "checkout", "-q", "main")
    (r / "a.txt").write_text("a\nb\n", encoding="utf-8")
    git_cmd(r, "commit", "-qam", "main dela")
    git_cmd(r, "merge", "-q", "--no-ff", "-m", "Združi feature", "feature")
    return r


def _sha(repo, rev):
    return git_cmd(repo, "rev-parse", rev).strip()


async def test_git_log_graph_details_and_new_branch(user: User, tmp_path, real_git):
    oplog.reset()
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    user.find(marker="rail-git").click()
    await user.should_see(marker="gitlog-table")
    await user.should_see("Commitov: 4", retries=40)
    table = next(iter(user.find(marker="gitlog-table").elements))
    rows = table.props["rows"]
    assert [r["subject"] for r in rows][0] == "Združi feature" and table.props["graph"] is True
    top = rows[0]
    assert top["head"] and top["merge"] and ["main", "local", True] in top["refs"]
    assert top["g"][0] == 0 and {(e[0], e[2]) for e in top["g"][3] if e[1] == 1} == {(0, 0), (0, 1)}
    # HEAD is selected by default: merge commit details with a parent choice
    head = _sha(repo, "HEAD")
    await user.should_see(head)
    await user.should_see(marker="gitlog-parent")
    await user.should_see(marker="gitlog-file:f.txt")
    # selecting another commit (table event) → its files
    feat = _sha(repo, "feature")
    user.find(marker="gitlog-table").trigger("select", {"sha": feat})
    await user.should_see(feat)
    await user.should_see(marker="gitlog-checkout:feature")      # actions on the branch in this commit
    user.find(marker="gitlog-file:f.txt").click()
    await user.should_see(marker="gitlog-diffs")
    await user.should_see("+1 −0")
    # the commit is already in HEAD's history (merge): revert is offered, not cherry-pick; rebase of the current
    # branch onto "feature"
    await user.should_see(marker="gitlog-revert")
    await user.should_not_see(marker="gitlog-cherry-pick")
    await user.should_see(marker="gitlog-rebase:feature")
    # a new branch from the selected commit goes through the same dialog as in the branch menu and is logged in
    # "Git operations"
    user.find(marker="gitlog-new-branch").click()
    await user.should_see(marker="new-branch-name")
    user.find(marker="new-branch-name").type("iz-loga")
    user.find(marker="new-branch-switch").click()              # without switching
    user.find(marker="new-branch-confirm").click()
    await wait_until(lambda: "iz-loga" in git_cmd(repo, "branch", "--list", "iz-loga"))
    assert _sha(repo, "iz-loga") == feat
    await wait_until(lambda: any(e.action == "Nova veja" and e.ok for e in oplog.entries(ctx.id)))
    entry = oplog.entries(ctx.id)[0]
    assert "iz-loga" in entry.detail and entry.ended is not None
    user.find(marker="rail-terminal").click()                   # "Git operations" is a tab in the Terminal dock
    await user.should_see(marker=f"git-operation:{entry.id}")


async def test_git_log_search_and_branch_filter(user: User, tmp_path, real_git):
    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    user.find(marker="menu-gitlog").click()
    await user.should_see("Commitov: 4", retries=40)
    user.find(marker="gitlog-search").type("feature dela")
    await user.should_see("Zadetkov: 1", retries=40)
    await user.should_see("Pri iskanju se graf ne riše")
    table = next(iter(user.find(marker="gitlog-table").elements))
    assert [r["subject"] for r in table.props["rows"]] == ["feature dela"] and table.props["graph"] is False
    user.find(marker="gitlog-search").clear()
    await user.should_see("Commitov: 4", retries=40)
    select = next(iter(user.find(marker="gitlog-branch").elements))
    select.set_value("feature")
    await user.should_see("Commitov: 2", retries=40)


async def test_git_log_selection_while_loading_not_lost(user: User, tmp_path, real_git, monkeypatch):
    """A second request while loading (branch, search) runs after the first ends; it is not dropped."""
    from agenticworkspace.git import log as gitlog
    from agenticworkspace.ui.components.git_log import ALL

    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    await user.open(f"/work?project={ctx.id}")
    user.find(marker="menu-gitlog").click()
    await user.should_see("Commitov: 4", retries=40)
    gate, calls, real = threading.Event(), [], gitlog.load

    def slow(c, **kw):
        calls.append(kw.get("ref"))
        gate.wait(5)
        return real(c, **kw)

    monkeypatch.setattr(gitlog, "load", slow)
    select = next(iter(user.find(marker="gitlog-branch").elements))
    select.set_value("feature")
    await wait_until(lambda: calls == ["feature"])            # the first load hangs in a thread
    select.set_value(ALL)                                  # the user changes their mind
    gate.set()
    await wait_until(lambda: calls == ["feature", None])
    await user.should_see("Commitov: 4", retries=40)


async def test_git_log_view_branch_filter_from_outside(user: User, tmp_path, real_git):
    """The Git window filters the log by a click on a branch (`set_ref`); the branch picker reports it back
    (`on_ref`)."""
    from nicegui import ui

    from agenticworkspace.ui.components.git_log import ALL, GitLogView

    repo = _repo(tmp_path)
    ctx = service.open_project(str(repo))
    refs: list = []
    views: list = []

    async def noop(*_a) -> None:
        return None

    @ui.page("/_test_log_view")
    def page() -> None:
        v = GitLogView(ctx, on_action=noop, reason=lambda _k: "", on_ref=refs.append)
        with ui.row():
            v.render_list()
            v.render_detail()
        views.append(v)

    await user.open("/_test_log_view")
    assert not views[0].loaded
    await views[0].load(keep=False)
    assert views[0].loaded
    await user.should_see("Commitov: 4", retries=40)
    await views[0].set_ref("feature")
    await user.should_see("Commitov: 2", retries=40)
    picker = next(iter(user.find(marker="gitlog-branch").elements))
    assert picker.value == "feature" and refs[-1] == "feature" and views[0].ref_name == "feature"
    picker.set_value(ALL)                                     # picker → on_ref(None)
    await wait_until(lambda: refs[-1] is None)
    await user.should_see("Commitov: 4", retries=40)
    # right column: changed files first, then details (JetBrains)
    await user.should_see(marker="gitlog-file:f.txt")
    parts = [m for e in views[0].side.descendants() for m in e._markers
            if m in ("gitlog-file:f.txt", "gitlog-subject")]
    assert parts == ["gitlog-file:f.txt", "gitlog-subject"]


async def test_git_log_cherry_pick_in_revert(user: User, tmp_path, real_git):
    """A commit the current branch lacks → Cherry-pick; a commit from its history → Revert. Both after confirmation and
    logged in "Git operations"."""
    oplog.reset()
    r = tmp_path / "repo izbira"
    r.mkdir()
    git_cmd(r, "init", "-q", "-b", "main")
    # The app identity must differ from `git_cmd` (Test): a cherry-pick in the same second would otherwise give
    # a byte-identical commit (same SHA) and the history would stay at two commits.
    git_cmd(r, "config", "user.name", "Aplikacija")
    git_cmd(r, "config", "user.email", "aplikacija@example.com")
    (r / "a.txt").write_text("a\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "osnova")
    git_cmd(r, "checkout", "-q", "-b", "feature")
    (r / "f.txt").write_text("f\n", encoding="utf-8")
    git_cmd(r, "add", "-A")
    git_cmd(r, "commit", "-q", "-m", "feature dela")
    git_cmd(r, "checkout", "-q", "main")
    ctx = service.open_project(str(r))
    await user.open(f"/work?project={ctx.id}")
    user.find(marker="menu-gitlog").click()
    await user.should_see("Commitov: 2", retries=40)
    feat = _sha(r, "feature")
    user.find(marker="gitlog-table").trigger("select", {"sha": feat})
    await user.should_see(marker="gitlog-cherry-pick")
    await user.should_not_see(marker="gitlog-revert")
    user.find(marker="gitlog-cherry-pick").click()
    await user.should_see("se prenesejo na »main« kot nov commit")
    user.find(marker="confirm").click()
    await wait_until(lambda: (r / "f.txt").exists() and _sha(r, "HEAD~1") == _sha(r, "feature~1"))
    assert git_cmd(r, "log", "-1", "--format=%s").strip() == "feature dela"
    await wait_until(lambda: any(e.action == "Cherry-pick" and e.ok for e in oplog.entries(ctx.id)))
    # the new commit is in HEAD's history: revert is offered
    picked = _sha(r, "HEAD")
    await user.should_see("Commitov: 3", retries=40)            # the history refreshes by itself (HEAD signature)
    user.find(marker="gitlog-table").trigger("select", {"sha": picked})
    await user.should_see(marker="gitlog-revert")
    user.find(marker="gitlog-revert").click()
    await user.should_see("Zgodovina se ne prepiše")
    user.find(marker="confirm").click()
    # revert removes the file first and only then writes the commit: wait for the commit, not the file
    await wait_until(lambda: git_cmd(r, "log", "-1", "--format=%s").strip() == 'Revert "feature dela"')
    assert not (r / "f.txt").exists()
