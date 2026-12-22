"""Merge preview: an outcome without any change to the repository (refs, index, working tree, MERGE_HEAD)."""
import pytest

from agenticworkspace.core import proc
from agenticworkspace.git import actions, branches, preview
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


def _state(root):
    """Everything the preview must not change."""
    return (git_cmd(root, "for-each-ref"), git_cmd(root, "status", "--porcelain=v2"),
            git_cmd(root, "ls-files", "-s"), (root / ".git" / "MERGE_HEAD").exists())


def test_outcomes(ctx) -> None:
    branches.create_branch(ctx, "naprej")
    _commit(ctx, "n.txt")
    branches.switch_branch(ctx, "main")
    p = preview.merge_preview(ctx, "naprej")
    assert (p.kind, p.commits, p.into, p.ref) == ("fast_forward", 1, "main", "naprej")
    actions.merge(ctx, "naprej")
    assert preview.merge_preview(ctx, "naprej").kind == "up_to_date"
    branches.create_branch(ctx, "cista")
    _commit(ctx, "c.txt")
    branches.switch_branch(ctx, "main")
    _commit(ctx, "m.txt")
    p = preview.merge_preview(ctx, "cista")
    assert (p.kind, p.commits, p.conflicts, p.blocked) == ("clean", 1, (), ())


def test_preview_changes_nothing(ctx) -> None:
    branches.create_branch(ctx, "k1")
    _commit(ctx, "a b.txt", "k1\n")
    branches.switch_branch(ctx, "main")
    _commit(ctx, "a b.txt", "main\n")
    (ctx.root / "nesledena.txt").write_text("x\n")
    before = _state(ctx.root)
    p = preview.merge_preview(ctx, "k1")
    assert p.kind == "conflicts" and p.conflicts == ("a b.txt",)
    assert _state(ctx.root) == before


def test_preview_local_changes(ctx) -> None:
    branches.create_branch(ctx, "k2")
    _commit(ctx, "a b.txt", "k2\n")
    branches.switch_branch(ctx, "main")
    (ctx.root / "a b.txt").write_text("lokalno\n")
    p = preview.merge_preview(ctx, "k2")
    assert p.kind == "fast_forward" and p.blocked == ("a b.txt",)


def test_preview_local_change_of_renamed_file(ctx) -> None:
    """A rename in the target branch removes the old name — a local change of the old name blocks the merge."""
    branches.create_branch(ctx, "premik")
    git_cmd(ctx.root, "mv", "a b.txt", "c.txt")
    git_cmd(ctx.root, "commit", "-qm", "premik")
    branches.switch_branch(ctx, "main")
    (ctx.root / "a b.txt").write_text("lokalno\n")
    p = preview.merge_preview(ctx, "premik")
    assert p.kind == "fast_forward" and p.blocked == ("a b.txt",)


def test_preview_unavailable(ctx) -> None:
    branches.create_branch(ctx, "s")
    _commit(ctx, "s.txt")
    branches.switch_branch(ctx, "main")
    _commit(ctx, "m.txt")

    class StarGit(GitRunner):                   # Git < 2.38: --write-tree does not exist
        def run(self, args, **kw):
            if args[:1] == ["merge-tree"]:
                return proc.Result(["git", *args], 129, b"",
                                   b"error: unknown option `write-tree'\nusage: git merge-tree")
            return super().run(args, **kw)

    p = preview.merge_preview(ctx, "s", git=StarGit(ctx))
    assert p.kind == "unavailable" and "2.38" in p.reason


def test_preview_unrelated_histories(ctx) -> None:
    """merge-tree and merge refuse unrelated histories — the preview says so, not "unavailable"."""
    git_cmd(ctx.root, "switch", "-q", "--orphan", "tuja")
    _commit(ctx, "t.txt")
    branches.switch_branch(ctx, "main")
    pred = _state(ctx.root)
    with pytest.raises(GitError) as e:
        preview.merge_preview(ctx, "tuja")
    assert e.value.kind == "unrelated" and e.value.message == "Veji nimata skupne zgodovine."
    assert _state(ctx.root) == pred


def test_preview_bad_reference(ctx) -> None:
    for ref, kind in (("ne-obstaja", "bad_rev"), ("--all", "bad_rev"), ("main", "same_branch")):
        with pytest.raises(GitError) as e:
            preview.merge_preview(ctx, ref)
        assert e.value.kind == kind
    git_cmd(ctx.root, "switch", "-q", "--detach", "HEAD")
    with pytest.raises(GitError) as e:
        preview.merge_preview(ctx, "main")
    assert e.value.kind == "detached" and e.value.message == "HEAD je odklopljen."


def test_preview_without_commits(tmp_path, real_git) -> None:
    root = tmp_path / "prazen"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    with pytest.raises(GitError) as e:
        preview.merge_preview(service.open_project(str(root)), "main")
    assert e.value.kind == "no_commits"
