"""Parallel tasks: a branch in a separate folder (git worktree) of the main project — creating, state, clean-up."""
import os
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from agenticworkspace import db
from agenticworkspace.core import proc
from agenticworkspace.git.errors import GitError
from agenticworkspace.models import Project
from agenticworkspace.projects import service, tasks
from conftest import git_cmd


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


def _repo(path):
    path.mkdir(parents=True)
    git_cmd(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("1\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-q", "-m", "začetek")
    return path


@pytest.fixture
def ctx(tmp_path, real_git):
    return service.open_project(str(_repo(tmp_path / "repo z presledki")))


def _head(path) -> str:
    return git_cmd(path, "rev-parse", "--abbrev-ref", "HEAD").strip()


def _worktrees(ctx) -> int:
    return git_cmd(ctx.root, "worktree", "list", "--porcelain").count("worktree ")


def _projects() -> int:
    with Session(db.init()) as s:
        return len(s.exec(select(Project)).all())


# --- creating -------------------------------------------------------------------------------------------------------
def test_task_folder_next_to_repository(ctx) -> None:
    assert tasks.folder_for(ctx, "feat/prijava") == ctx.root.parent / f"{ctx.root.name}.tasks" / "feat-prijava"


def test_create_from_base(ctx) -> None:
    git_cmd(ctx.root, "switch", "-q", "-c", "druga")
    (ctx.root / "b.txt").write_text("b\n")
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-q", "-m", "na drugi")
    git_cmd(ctx.root, "switch", "-q", "main")
    before = _projects()
    created, warnings = tasks.create_task(ctx, "prijava", "druga", "claude")
    assert warnings == []
    folder = tasks.folder_for(ctx, "prijava")
    assert folder.is_dir() and Path(created.folder) == folder and tasks.task_cwd(ctx, created) == folder
    assert _head(folder) == "prijava"
    assert git_cmd(ctx.root, "rev-parse", "prijava") == git_cmd(ctx.root, "rev-parse", "druga")
    task = tasks.get_task(created.id)
    assert task is not None
    assert (task.parent_id, task.branch, task.base, task.agent_id) == (ctx.id, "prijava", "druga", "claude")
    assert _projects() == before                      # a task is not a project: no tab at the top and not in recent
    assert _head(ctx.root) == "main"


def test_base_is_branch_not_tag_of_same_name(ctx) -> None:
    """Tag `main` on another commit: for a bare name Git would pick the tag (refs/tags before refs/heads)."""
    git_cmd(ctx.root, "tag", "main", "HEAD")
    (ctx.root / "b.txt").write_text("b\n")
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-q", "-m", "za oznako")
    tasks.create_task(ctx, "prijava", "main")
    assert git_cmd(ctx.root, "rev-parse", "prijava") == git_cmd(ctx.root, "rev-parse", "refs/heads/main")


def test_project_tasks_in_order(ctx) -> None:
    n1, _ = tasks.create_task(ctx, "prva", "main")
    n2, _ = tasks.create_task(ctx, "druga", "main")
    assert [t.id for t in tasks.tasks_of(ctx.id)] == [n1.id, n2.id]


def test_copies_only_ignored_from_worktreeinclude(ctx) -> None:
    (ctx.root / ".gitignore").write_text(".env\nskrivno.json\n")
    (ctx.root / ".worktreeinclude").write_text(".env\nsledena.txt\n")
    (ctx.root / "sledena.txt").write_text("sledena\n")
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-q", "-m", "ignore")
    (ctx.root / ".env").write_text("KLJUC=1\n")
    (ctx.root / "skrivno.json").write_text("{}\n")
    assert tasks.include_candidates(ctx) == [".env"]
    created, warnings = tasks.create_task(ctx, "prijava", "main")
    assert warnings == []
    assert (Path(created.folder) / ".env").read_text() == "KLJUC=1\n"
    assert not (Path(created.folder) / "skrivno.json").exists()


def test_no_worktreeinclude_no_candidates(ctx) -> None:
    assert tasks.include_candidates(ctx) == []


def test_repository_subfolder(tmp_path, real_git) -> None:
    repo = tmp_path / "repo"
    _repo(repo)
    (repo / "app").mkdir()
    (repo / "app" / "x.txt").write_text("x\n")
    git_cmd(repo, "add", "-A")
    git_cmd(repo, "commit", "-q", "-m", "app")
    ctx = service.open_project(str(repo / "app"))
    created, _ = tasks.create_task(ctx, "prijava", "main")
    assert Path(created.folder) == repo.parent / "repo.tasks" / "prijava"
    assert tasks.task_cwd(ctx, created) == repo.parent / "repo.tasks" / "prijava" / "app"
    assert (tasks.task_cwd(ctx, created) / "x.txt").is_file()


def test_rejects_existing_branch(ctx) -> None:
    before = _projects()
    with pytest.raises(GitError) as e:
        tasks.create_task(ctx, "main", "main")
    assert e.value.kind == "branch_exists"
    assert _worktrees(ctx) == 1 and _projects() == before


def test_rejects_existing_non_empty_folder(ctx) -> None:
    folder = tasks.folder_for(ctx, "prijava")
    folder.mkdir(parents=True)
    (folder / "moje.txt").write_text("ne prepiši\n")
    before = _projects()
    with pytest.raises(tasks.TaskError):
        tasks.create_task(ctx, "prijava", "main")
    assert (folder / "moje.txt").read_text() == "ne prepiši\n"
    assert _worktrees(ctx) == 1 and _projects() == before
    assert "prijava" not in git_cmd(ctx.root, "branch", "--list", "prijava")


def test_rejects_missing_base(ctx) -> None:
    with pytest.raises(GitError) as e:
        tasks.create_task(ctx, "prijava", "ni-je")
    assert e.value.kind == "bad_branch"
    assert _worktrees(ctx) == 1


# --- state and clean-up ---------------------------------------------------------------------------------------------
@pytest.fixture
def parallel_task(ctx):
    created, _ = tasks.create_task(ctx, "prijava", "main")
    return SimpleNamespace(id=created.id, root=Path(created.folder))


def _commit_v(path, name: str) -> None:
    (path / name).write_text(f"{name}\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-q", "-m", name)


def _branch_exists(ctx, name: str) -> bool:
    return bool(git_cmd(ctx.root, "branch", "--list", name).strip())


def test_state_of_unmerged_and_dirty(ctx, parallel_task) -> None:
    _commit_v(parallel_task.root, "n.txt")
    st = tasks.task_state(parallel_task.id)
    assert (st.merged, st.lost, st.dirty, st.missing) == (False, 1, (), False)
    (parallel_task.root / "x.txt").write_text("x\n")
    assert "x.txt" in tasks.task_state(parallel_task.id).dirty
    (parallel_task.root / "x.txt").unlink()
    git_cmd(ctx.root, "merge", "-q", "prijava")
    st = tasks.task_state(parallel_task.id)
    assert (st.merged, st.lost) == (True, 0)


def test_state_tells_main_folder_current_branch(ctx, parallel_task) -> None:
    """"Finish task" must know which branch the main folder is on NOW (not as of the last UI refresh)."""
    assert tasks.task_state(parallel_task.id).head == "main"
    git_cmd(ctx.root, "switch", "-qc", "drugo")
    assert tasks.task_state(parallel_task.id).head == "drugo"
    git_cmd(ctx.root, "switch", "-q", "--detach")
    assert tasks.task_state(parallel_task.id).head is None


def _z_env(ctx) -> None:
    """`.env` is ignored and in `.worktreeinclude` (a new task gets a copy)."""
    (ctx.root / ".gitignore").write_text(".env\n")
    (ctx.root / ".worktreeinclude").write_text(".env\n")
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-q", "-m", "ignore")
    (ctx.root / ".env").write_text("KLJUC=1\n")


def test_state_changed_copies(ctx) -> None:
    """Ignored copies from `.worktreeinclude` that differ from the main folder (or are missing there): `worktree remove`
    deletes them without asking, so the state lists them. Unchanged ones not."""
    _z_env(ctx)
    created, _ = tasks.create_task(ctx, "prijava", "main")
    assert tasks.task_state(created.id).changed_copies == ()
    (Path(created.folder) / ".env").write_text("KLJUC=2\n")
    assert tasks.task_state(created.id).changed_copies == (".env",)
    (ctx.root / ".env").unlink()
    assert tasks.task_state(created.id).changed_copies == (".env",)


def _old_env(ctx) -> None:
    """The main folder's `.env`, changed an hour ago (copy2 keeps this time on the copy in the task folder too)."""
    _z_env(ctx)
    old = time.time() - 3600
    os.utime(ctx.root / ".env", (old, old))


def test_changed_main_file_is_not_changed_copy(ctx) -> None:
    """A copy nobody changed since the task was created does not warn when only the original in the main folder
    changes."""
    _old_env(ctx)
    created, _ = tasks.create_task(ctx, "prijava", "main")
    (ctx.root / ".env").write_text("KLJUC=nov\n")
    assert tasks.task_state(created.id).changed_copies == ()


def test_unchanged_copy_without_original_warns(ctx) -> None:
    """A copy is the only one when the original in the main folder is gone: `worktree remove` would lose it."""
    _old_env(ctx)
    created, _ = tasks.create_task(ctx, "prijava", "main")
    (ctx.root / ".env").unlink()
    assert tasks.task_state(created.id).changed_copies == (".env",)


def test_copy_by_task_folder_time(ctx) -> None:
    """The "changed after creation" boundary is the task folder's (`.git`) time by its file system's clock, not the
    app's clock: in WSL the VM clock may lag (after sleep), so an edit would otherwise look older than the task."""
    _old_env(ctx)
    created, _ = tasks.create_task(ctx, "prijava", "main")
    given = time.time() - 86400                                   # the task folder's clock is one day behind
    os.utime(Path(created.folder) / ".git", (given, given))
    copy = Path(created.folder) / ".env"
    copy.write_text("KLJUC=2\n")
    os.utime(copy, (given + 300, given + 300))                    # edited 5 min after creation (by that clock)
    assert tasks.task_state(created.id).changed_copies == (".env",)


def test_unreadable_copy_warns(ctx, monkeypatch) -> None:
    """Copies that cannot be compared (locked, no permissions) are listed by the state — and do not silence the
    others."""
    _z_env(ctx)
    created, _ = tasks.create_task(ctx, "prijava", "main")
    (Path(created.folder) / ".env").write_text("KLJUC=2\n")

    def fail(*_a, **_k):
        raise PermissionError("zaklenjeno")

    monkeypatch.setattr(tasks.filecmp, "cmp", fail)
    assert tasks.task_state(created.id).changed_copies == (".env",)


def test_changed_copies_by_main_folder_file(ctx) -> None:
    """`.worktreeinclude` counts from the main folder even when not committed (the task folder then lacks it)."""
    (ctx.root / ".gitignore").write_text(".env\n.worktreeinclude\n")
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-q", "-m", "ignore")
    (ctx.root / ".worktreeinclude").write_text(".env\n")
    (ctx.root / ".env").write_text("KLJUC=1\n")
    created, _ = tasks.create_task(ctx, "prijava", "main")
    (Path(created.folder) / ".env").write_text("KLJUC=2\n")
    assert ".env" in tasks.task_state(created.id).changed_copies


def test_advisory_check_error_does_not_break_state(ctx, parallel_task, monkeypatch, caplog) -> None:
    """Copies and a detached HEAD are only warnings: a Git error on them must not break the state ("Close task" dialog)
    nor the deletion of a task with `force`."""
    def fail(*_a, **_k):
        raise GitError("failed", "Git ni mogel preveriti datotek iz .worktreeinclude.")

    monkeypatch.setattr(tasks, "include_candidates", fail)
    monkeypatch.setattr(tasks, "_detached_only", fail)
    st = tasks.task_state(parallel_task.id)
    assert (st.changed_copies, st.detached, st.merged) == ((), 0, True)
    tasks.remove_task(parallel_task.id, force=True)
    assert not parallel_task.root.exists()


class _FakeGit:
    """`git.run(args, check=False)` returns a preset code and output."""
    def __init__(self, code: int, out: bytes = b"") -> None:
        self.code, self.out = code, out

    def run(self, args, check=True):
        return proc.Result(args, self.code, self.out, b"fatal: bad")


def test_main_folder_current_branch() -> None:
    """Code 1 = detached HEAD (None); any other code is a Git error, not "detached" (otherwise the "Finish task" dialog
    would claim the main folder is not on the base)."""
    assert tasks._head_branch(_FakeGit(0, b"main\n")) == "main"
    assert tasks._head_branch(_FakeGit(1)) is None
    with pytest.raises(GitError) as e:
        tasks._head_branch(_FakeGit(128))
    assert e.value.message == "Trenutne veje glavne mape ni bilo mogoče prebrati." and "fatal: bad" in e.value.detail


def test_detached_head_in_task_folder(ctx, parallel_task) -> None:
    """A commit on a detached HEAD in the task folder is on no branch: without `force` the task is not cleaned up."""
    git_cmd(parallel_task.root, "switch", "-q", "--detach")
    _commit_v(parallel_task.root, "d.txt")
    st = tasks.task_state(parallel_task.id)
    assert st.detached == 1 and st.merged
    with pytest.raises(tasks.TaskError) as e:
        tasks.remove_task(parallel_task.id)
    assert "odklopljen" in str(e.value)
    assert parallel_task.root.is_dir()
    tasks.remove_task(parallel_task.id, force=True)
    assert not parallel_task.root.exists()


def test_renamed_branch_updates_task(ctx, parallel_task) -> None:
    """A renamed task or base branch: the record follows (otherwise "Open task" disappears and the state cannot find the
    branch)."""
    git_cmd(ctx.root, "branch", "-m", "prijava", "login")
    assert tasks.rename_branch(ctx.id, "prijava", "login") == 1
    git_cmd(ctx.root, "branch", "-m", "main", "trunk")
    assert tasks.rename_branch(ctx.id, "main", "trunk") == 1
    task = tasks.get_task(parallel_task.id)
    assert (task.branch, task.base) == ("login", "trunk")
    assert tasks.task_state(parallel_task.id).merged is True
    assert tasks.rename_branch(ctx.id, "ni-je", "x") == 0


def test_clean_up_merged(ctx, parallel_task) -> None:
    _commit_v(parallel_task.root, "n.txt")
    git_cmd(ctx.root, "merge", "-q", "prijava")
    folder = parallel_task.root
    tasks.remove_task(parallel_task.id)
    assert not folder.exists()
    assert not _branch_exists(ctx, "prijava")
    assert tasks.get_task(parallel_task.id) is None
    assert tasks.tasks_of(ctx.id) == []
    assert _worktrees(ctx) == 1


def test_clean_up_merged_when_main_on_other_branch(ctx, parallel_task) -> None:
    _commit_v(parallel_task.root, "n.txt")
    git_cmd(ctx.root, "merge", "-q", "prijava")
    git_cmd(ctx.root, "switch", "-q", "-c", "druga", "HEAD~1")
    tasks.remove_task(parallel_task.id)
    assert not _branch_exists(ctx, "prijava")


def test_unmerged_requires_force(ctx, parallel_task) -> None:
    _commit_v(parallel_task.root, "n.txt")
    with pytest.raises(tasks.TaskError) as e:
        tasks.remove_task(parallel_task.id)
    assert "ni združena" in str(e.value)
    assert parallel_task.root.is_dir() and _branch_exists(ctx, "prijava")
    assert tasks.get_task(parallel_task.id) is not None
    tasks.remove_task(parallel_task.id, force=True)
    assert not parallel_task.root.exists() and not _branch_exists(ctx, "prijava")


def test_dirty_requires_force(ctx, parallel_task) -> None:
    (parallel_task.root / "x.txt").write_text("x\n")
    with pytest.raises(tasks.TaskError):
        tasks.remove_task(parallel_task.id)
    assert (parallel_task.root / "x.txt").is_file()
    tasks.remove_task(parallel_task.id, force=True)
    assert not parallel_task.root.exists()


def test_missing_folder(ctx, parallel_task) -> None:
    shutil.rmtree(tasks.folder_for(ctx, "prijava"))
    assert tasks.task_state(parallel_task.id).missing is True
    tasks.remove_task(parallel_task.id, force=True)
    assert not _branch_exists(ctx, "prijava")
    assert _worktrees(ctx) == 1


def test_forget_task_without_folder(ctx, parallel_task) -> None:
    _commit_v(parallel_task.root, "n.txt")
    shutil.rmtree(tasks.folder_for(ctx, "prijava"))
    tasks.forget_task(parallel_task.id)
    assert tasks.get_task(parallel_task.id) is None
    assert _branch_exists(ctx, "prijava")
    assert _worktrees(ctx) == 1


def test_missing_folder_does_not_forget_other_worktrees(ctx, parallel_task, tmp_path) -> None:
    """Clean-up and "Forget" of a task without a folder remove only its record in Git, not foreign worktrees whose
    folder is currently unreachable (a repo-wide `worktree prune` would forget them)."""
    foreign = tmp_path / "tuji"
    git_cmd(ctx.root, "worktree", "add", "-q", "-b", "tuja", str(foreign))
    shutil.rmtree(foreign)
    other, _ = tasks.create_task(ctx, "druga", "main")
    shutil.rmtree(tasks.folder_for(ctx, "prijava"))
    shutil.rmtree(tasks.folder_for(ctx, "druga"))
    tasks.forget_task(parallel_task.id)
    tasks.remove_task(other.id, force=True)
    assert "tuji" in git_cmd(ctx.root, "worktree", "list", "--porcelain")
    assert _worktrees(ctx) == 2


def test_failed_removal_keeps_branch(ctx, parallel_task, monkeypatch) -> None:
    from agenticworkspace.git.runner import GitRunner

    original = GitRunner.run

    def run(self, args, **kw):
        if args[:2] == ["worktree", "remove"]:
            return original(self, ["worktree", "ne-obstaja"], **kw)
        return original(self, args, **kw)

    monkeypatch.setattr(GitRunner, "run", run)
    git_cmd(ctx.root, "merge", "-q", "prijava")
    with pytest.raises((GitError, tasks.TaskError)):
        tasks.remove_task(parallel_task.id)
    assert _branch_exists(ctx, "prijava")
    assert tasks.get_task(parallel_task.id) is not None
