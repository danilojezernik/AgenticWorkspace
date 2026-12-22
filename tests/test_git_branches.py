"""Branch operations for the branch menu: create from a start point, rename, delete, detached switch, tags."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenticworkspace.core import proc
from agenticworkspace.core.env import WslEnv
from agenticworkspace.git import actions, branches
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.errors import GitError
from agenticworkspace.git.runner import GitRunner
from agenticworkspace.projects import service
from conftest import git_cmd


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture
def ctx(tmp_path, real_git):
    path = tmp_path / "repo z presledki"
    path.mkdir()
    git_cmd(path, "init", "-q", "-b", "main")
    (path / "a b.txt").write_text("1\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-q", "-m", "začetek")
    return service.open_project(str(path))


def _commit(ctx, name, text="x\n"):
    (ctx.root / name).write_text(text)
    actions.stage_all(ctx)
    actions.commit(ctx, name)


def test_create_from_start_point_and_without_switch(ctx) -> None:
    _commit(ctx, "b.txt")
    first = git_cmd(ctx.root, "rev-list", "--max-parents=0", "HEAD").strip()
    assert branches.create_branch(ctx, "funkcija/čšž", start=first, switch=False) == "funkcija/čšž"
    assert gitstatus.get_status(ctx).branch == "main"
    assert git_cmd(ctx.root, "rev-parse", "funkcija/čšž").strip() == first
    with pytest.raises(GitError) as e:
        branches.create_branch(ctx, "funkcija/čšž")
    assert e.value.kind == "branch_exists" and "že obstaja" in e.value.message
    with pytest.raises(GitError) as e:
        branches.create_branch(ctx, "x", start="--all")
    assert e.value.kind == "bad_rev"


def test_rename(ctx) -> None:
    branches.create_branch(ctx, "stara", switch=False)
    assert branches.rename_branch(ctx, "stara", "nova/ime") == "nova/ime"
    assert [b.name for b in branches.list_branches(ctx)] == ["main", "nova/ime"]
    with pytest.raises(GitError) as e:
        branches.rename_branch(ctx, "nova/ime", "main")
    assert e.value.kind == "branch_exists"


def test_delete_merged_and_unmerged(ctx) -> None:
    branches.create_branch(ctx, "zdruzena", switch=False)
    assert branches.lost_commits(ctx, "zdruzena") == 0
    branches.delete_branch(ctx, "zdruzena")
    branches.create_branch(ctx, "delo")
    _commit(ctx, "d1.txt")
    _commit(ctx, "d2.txt")
    branches.switch_branch(ctx, "main")
    assert branches.lost_commits(ctx, "delo") == 2
    with pytest.raises(GitError) as e:
        branches.delete_branch(ctx, "delo")
    assert e.value.kind == "unmerged" and "2" in e.value.message
    branches.delete_branch(ctx, "delo", force=True)
    assert [b.name for b in branches.list_branches(ctx)] == ["main"]
    with pytest.raises(GitError) as e:
        branches.delete_branch(ctx, "main")
    assert e.value.kind == "current_branch"


def test_delete_reachable_from_other_branch_mentions_no_loss(ctx) -> None:
    """`git branch -d` considers only HEAD and the upstream; commits reachable from another branch are not lost."""
    branches.create_branch(ctx, "delo")
    _commit(ctx, "d.txt")
    branches.create_branch(ctx, "kopija")
    branches.switch_branch(ctx, "main")
    assert branches.lost_commits(ctx, "delo") == 0
    with pytest.raises(GitError) as e:
        branches.delete_branch(ctx, "delo")
    assert e.value.kind == "unmerged"
    assert "izgubljenih" not in e.value.message and "dosegljivi" in e.value.message


def test_branch_name_with_previous_branch_refused(ctx) -> None:
    """`check-ref-format --branch` expands `@{-1}` to the previous branch's name — but the name itself is not valid."""
    branches.create_branch(ctx, "druga")
    branches.switch_branch(ctx, "main")
    with pytest.raises(GitError) as e:
        branches.create_branch(ctx, "@{-1}")
    assert e.value.kind == "bad_branch"
    with pytest.raises(GitError) as e:
        branches.rename_branch(ctx, "druga", "@{-1}")
    assert e.value.kind == "bad_branch"


class _FixedResult:
    def __init__(self, result: proc.Result) -> None:
        self.result = result

    def run(self, argv, **kw):
        return self.result

    def stream(self, argv, **kw):
        return self.result


@pytest.mark.parametrize(("result", "kind"), [
    (proc.Result([], proc.CODE_MISSING), "missing"),
    (proc.Result([], proc.CODE_TIMEOUT, timed_out=True), "timeout"),
    (proc.Result([], proc.CODE_LAUNCH, b"", b"[WinError 6] The handle is invalid"), "failed")])
def test_query_without_git_is_not_bad_name(ctx, result, kind) -> None:
    """Git not reachable, not responding or not started → this error, not "name not valid" / "branch does not exist" /
    "repository has no commits yet"."""
    proc.use(_FixedResult(result))
    for call in (lambda: branches.create_branch(ctx, "nova", start="main"),
                 lambda: branches.rename_branch(ctx, "main", "x"),
                 lambda: branches.delete_branch(ctx, "main"),
                 lambda: branches.checkout_revision(ctx, "main"),
                 lambda: branches.has_commits(GitRunner(ctx))):
        with pytest.raises(GitError) as e:
            call()
        assert e.value.kind == kind


def test_detached_switch_and_short_id(ctx) -> None:
    git_cmd(ctx.root, "tag", "v1")
    _commit(ctx, "po.txt")
    assert branches.list_tags(ctx) == ["v1"]
    short = branches.checkout_revision(ctx, "v1")
    st = gitstatus.get_status(ctx)
    assert st.detached and st.branch is None and st.head == short and len(short) == 7
    with pytest.raises(GitError) as e:
        branches.checkout_revision(ctx, "ne-obstaja")
    assert e.value.kind == "bad_rev"
    branches.switch_branch(ctx, "main")
    (ctx.root / "a b.txt").write_text("umazano\n")
    with pytest.raises(GitError) as e:
        branches.checkout_revision(ctx, "v1")
    assert e.value.kind == "dirty"


def test_switch_to_remote_with_local_twin(tmp_path, ctx) -> None:
    bare = tmp_path / "remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(ctx.root, "remote", "add", "origin", str(bare))
    git_cmd(ctx.root, "push", "-q", "-u", "origin", "main")
    branches.create_branch(ctx, "druga")
    assert branches.switch_branch(ctx, "origin/main") == "main"
    assert gitstatus.get_status(ctx).branch == "main"


def _normcase(path: str) -> str:
    import os
    return os.path.normcase(os.path.normpath(path))


def test_branch_in_other_folder(tmp_path, ctx) -> None:
    """A branch checked out in another folder (git worktree) has that folder's path; the project's current branch has
    none."""
    wt = tmp_path / "druga mapa"
    git_cmd(ctx.root, "worktree", "add", "-q", "-b", "druga", str(wt))
    found = branches.worktree_branches(ctx)
    assert {k: _normcase(v) for k, v in found.items()} == {"druga": _normcase(str(wt))}
    by_name = {b.name: b for b in branches.list_branches(ctx)}
    assert _normcase(by_name["druga"].worktree or "") == _normcase(str(wt))
    assert by_name["main"].worktree is None


def test_branch_in_other_folder_wsl_old_prefix(monkeypatch) -> None:
    """A project in WSL opened through `\\\\wsl$\\…`: Git's path of the main folder maps to `\\\\wsl.localhost\\…` — it
    is the same folder, so the current branch is not "in another folder"."""
    output = (b"worktree /home/user/repo\0HEAD a1\0branch refs/heads/main\0\0"
             b"worktree /home/user/repo.naloge/x\0HEAD b2\0branch refs/heads/x\0\0")
    git = SimpleNamespace(root="\\\\wsl$\\Ubuntu\\home\\user\\repo",
                          run=lambda args, **k: SimpleNamespace(stdout=output))
    ctx = SimpleNamespace(env=WslEnv("Ubuntu"), git_root=Path(git.root))
    monkeypatch.setattr(branches, "_may_have_worktrees", lambda root: True)     # no access to \\wsl$
    assert branches.worktree_branches(ctx, git) == {"x": "\\\\wsl.localhost\\Ubuntu\\home\\user\\repo.naloge\\x"}


def test_no_other_folders_no_worktree_list_call(tmp_path, ctx, monkeypatch) -> None:
    """The branch list is read on every refresh: without `.git/worktrees` (no other folders) Git does not run once more
    (WSL is slow); with another folder or inside a worktree folder (`.git` is a file) it is read as before."""
    calls: list[list[str]] = []
    real = GitRunner.run

    def stej(self, args, *a, **k):
        if args[:2] == ["worktree", "list"]:
            calls.append(args)
        return real(self, args, *a, **k)

    monkeypatch.setattr(GitRunner, "run", stej)
    branches.list_branches(ctx)
    assert calls == []
    wt = tmp_path / "druga mapa"
    git_cmd(ctx.root, "worktree", "add", "-q", "-b", "druga", str(wt))
    assert {b.name: b.worktree for b in branches.list_branches(ctx)}["druga"]
    assert len(calls) == 1
    v_mapi = service.open_project(str(wt))
    assert {b.name: b.worktree for b in branches.list_branches(v_mapi)}["main"]
    assert len(calls) == 2


def test_branch_in_other_folder_with_git_without_z(tmp_path, ctx, monkeypatch) -> None:
    """Git < 2.36 does not know `worktree list -z`: the folders are read from line output; even when `worktree list`
    fails entirely, the branch list stays (without the "in another folder" label)."""
    wt = tmp_path / "druga mapa"
    git_cmd(ctx.root, "worktree", "add", "-q", "-b", "druga", str(wt))
    real = GitRunner.run

    def star_git(self, args, *a, **k):
        if args[:2] == ["worktree", "list"] and "-z" in args:
            raise GitError("unknown", "error: unknown switch `z'")
        return real(self, args, *a, **k)

    monkeypatch.setattr(GitRunner, "run", star_git)
    found = branches.worktree_branches(ctx)
    assert {k: _normcase(v) for k, v in found.items()} == {"druga": _normcase(str(wt))}

    def no_worktree(self, args, *a, **k):
        if args[:2] == ["worktree", "list"]:
            raise GitError("unknown", "error: unknown subcommand")
        return real(self, args, *a, **k)

    monkeypatch.setattr(GitRunner, "run", no_worktree)
    by_name = {b.name: b for b in branches.list_branches(ctx)}
    assert set(by_name) >= {"main", "druga"} and by_name["druga"].worktree is None


@pytest.mark.parametrize("text", [
    "fatal: 'druga' is already used by worktree at 'C:/x'",
    "fatal: 'druga' is already checked out at 'C:/x'",
    "error: Cannot delete branch 'druga' checked out at 'C:/x'",
])
def test_error_branch_in_other_folder(text: str) -> None:
    from agenticworkspace.git.errors import classify_text
    err = classify_text(text)
    assert err.kind == "worktree_busy"
    assert "odprta v drugi mapi" in err.message
