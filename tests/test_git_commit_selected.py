"""Commit of only the chosen changes (`git/commit.py`): other staged and unstaged parts stay as they were."""
import subprocess

import pytest

from agenticworkspace.git import commit as gitcommit
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.errors import GitError
from agenticworkspace.projects import service
from conftest import git_cmd, non_utf8_in_index


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture
def ctx(tmp_path, real_git):
    path = tmp_path / "repo commit"
    path.mkdir()
    git_cmd(path, "init", "-q", "-b", "main")
    git_cmd(path, "config", "core.autocrlf", "false")
    (path / "a.txt").write_text("a1\na2\na3\n")
    (path / "b.txt").write_text("b1\n")
    (path / "c.txt").write_text("c1\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-q", "-m", "začetek")
    return service.open_project(str(path))


def _status(ctx):
    return gitstatus.get_status(ctx)


def _pick(change, source=None):
    source = source or ("index" if change.group == "staged" else "worktree")
    return gitcommit.CommitPick(change.path, source, change.orig_path, change.index_sha if source == "index" else "")


def _row(status, group, path):
    return next(c for c in getattr(status, group) if c.path == path)


def _show(ctx, rev, path):
    return git_cmd(ctx.root, "show", f"{rev}:{path}").replace("\r\n", "\n")     # write_text writes CRLF on Windows


def _files_in_head(ctx):
    return set(git_cmd(ctx.root, "show", "--name-only", "--format=", "HEAD").split())


def test_partly_staged_commits_only_staged_part(ctx) -> None:
    (ctx.root / "a.txt").write_text("a1-staged\na2\na3\n")
    git_cmd(ctx.root, "add", "a.txt")
    (ctx.root / "a.txt").write_text("a1-staged\na2\na3-unstaged\n")      # plus an unstaged change
    (ctx.root / "b.txt").write_text("b1-staged\n")
    git_cmd(ctx.root, "add", "b.txt")                                     # another staged one that is NOT chosen
    st = _status(ctx)
    assert gitstatus.partially_staged(st) == {"a.txt"}
    plan = gitcommit.plan(st, [_pick(_row(st, "staged", "a.txt"))])
    assert plan.paths == ("a.txt",) and not plan.plain and "samo staged del" in plan.notes[0]

    gitcommit.commit_selected(ctx, "Samo a", [_pick(_row(st, "staged", "a.txt"))])

    assert _files_in_head(ctx) == {"a.txt"}
    assert _show(ctx, "HEAD", "a.txt") == "a1-staged\na2\na3\n"            # without the unstaged part
    assert (ctx.root / "a.txt").read_text() == "a1-staged\na2\na3-unstaged\n"
    after = _status(ctx)
    assert [c.path for c in after.staged] == ["b.txt"]                     # the other staged one stays staged
    assert [c.path for c in after.unstaged] == ["a.txt"]                   # the unstaged part stays
    assert git_cmd(ctx.root, "diff", "--cached", "--", "b.txt").count("+b1-staged") == 1


def test_unstaged_file_without_other_staged(ctx) -> None:
    (ctx.root / "b.txt").write_text("b-staged\n")
    git_cmd(ctx.root, "add", "b.txt")
    (ctx.root / "c.txt").write_text("c-delo\n")
    st = _status(ctx)
    gitcommit.commit_selected(ctx, "Le c", [_pick(_row(st, "unstaged", "c.txt"))])
    assert _files_in_head(ctx) == {"c.txt"}
    after = _status(ctx)
    assert [c.path for c in after.staged] == ["b.txt"]
    assert not after.unstaged                                              # c.txt is not a reverse change
    assert git_cmd(ctx.root, "diff", "--cached", "--name-only").split() == ["b.txt"]


def test_untracked_and_deleted(ctx) -> None:
    (ctx.root / "nova datoteka.txt").write_text("n\n")
    (ctx.root / "c.txt").unlink()
    (ctx.root / "ostane.txt").write_text("o\n")
    st = _status(ctx)
    picks = [_pick(_row(st, "untracked", "nova datoteka.txt")), _pick(_row(st, "unstaged", "c.txt"))]
    gitcommit.commit_selected(ctx, "Nova in izbris", picks)
    tree = set(git_cmd(ctx.root, "ls-tree", "--name-only", "HEAD").splitlines())
    assert "nova datoteka.txt" in tree and "c.txt" not in tree and "ostane.txt" not in tree
    after = _status(ctx)
    assert not after.staged and not after.unstaged
    assert [c.path for c in after.untracked] == ["ostane.txt"]


def test_whole_stage_is_plain_commit(ctx) -> None:
    (ctx.root / "a.txt").write_text("x\n")
    (ctx.root / "b.txt").write_text("y\n")
    git_cmd(ctx.root, "add", "a.txt", "b.txt")
    (ctx.root / "c.txt").write_text("nestaged\n")
    st = _status(ctx)
    picks = [_pick(c) for c in st.staged]
    assert gitcommit.plan(st, picks).plain
    res = gitcommit.commit_selected(ctx, "Oba", picks)
    assert "2 datoteki" in res.summary
    assert _files_in_head(ctx) == {"a.txt", "b.txt"}
    assert [c.path for c in _status(ctx).unstaged] == ["c.txt"]


def test_subject_and_longer_description(ctx) -> None:
    (ctx.root / "a.txt").write_text("z\n")
    st = _status(ctx)
    msg = gitcommit.message_text("  Dodaj pregled   delovanja agentov ",
                                 "Dodan je seznam agentov in prikaz njihovega trenutnega stanja.\n")
    assert msg == ("Dodaj pregled delovanja agentov\n\n"
                   "Dodan je seznam agentov in prikaz njihovega trenutnega stanja.")
    gitcommit.commit_selected(ctx, msg, [_pick(_row(st, "unstaged", "a.txt"))])
    assert git_cmd(ctx.root, "log", "-1", "--format=%s").strip() == "Dodaj pregled delovanja agentov"
    assert "prikaz njihovega" in git_cmd(ctx.root, "log", "-1", "--format=%b")
    assert gitcommit.message_text("Samo naslov", "  \n") == "Samo naslov"


def test_empty_message_and_nothing_selected_change_nothing(ctx) -> None:
    (ctx.root / "a.txt").write_text("z\n")
    st = _status(ctx)
    head = git_cmd(ctx.root, "rev-parse", "HEAD")
    with pytest.raises(GitError) as e:
        gitcommit.commit_selected(ctx, "   ", [_pick(_row(st, "unstaged", "a.txt"))])
    assert e.value.kind == "empty_message"
    with pytest.raises(GitError) as e:
        gitcommit.commit_selected(ctx, "x", [])
    assert e.value.kind == "nothing"
    assert git_cmd(ctx.root, "rev-parse", "HEAD") == head
    assert _status(ctx) == st


def test_stage_changed_since_shown_refuses(ctx) -> None:
    (ctx.root / "a.txt").write_text("prvo\n")
    git_cmd(ctx.root, "add", "a.txt")
    st = _status(ctx)
    pick = _pick(_row(st, "staged", "a.txt"))
    (ctx.root / "a.txt").write_text("drugo (agent)\n")
    git_cmd(ctx.root, "add", "a.txt")                                     # someone staged something else meanwhile
    head = git_cmd(ctx.root, "rev-parse", "HEAD")
    with pytest.raises(GitError) as e:
        gitcommit.commit_selected(ctx, "x", [pick])
    assert e.value.kind == "stale"
    assert git_cmd(ctx.root, "rev-parse", "HEAD") == head


def test_rename_in_stage(ctx) -> None:
    git_cmd(ctx.root, "mv", "b.txt", "b2.txt")
    (ctx.root / "c.txt").write_text("c-staged\n")
    git_cmd(ctx.root, "add", "c.txt")
    st = _status(ctx)
    ren = _row(st, "staged", "b2.txt")
    assert ren.orig_path == "b.txt"
    gitcommit.commit_selected(ctx, "Preimenuj", [_pick(ren)])
    tree = set(git_cmd(ctx.root, "ls-tree", "--name-only", "HEAD").splitlines())
    assert "b2.txt" in tree and "b.txt" not in tree
    assert [c.path for c in _status(ctx).staged] == ["c.txt"]


def test_first_commit_without_head(tmp_path, real_git) -> None:
    path = tmp_path / "prazen"
    path.mkdir()
    git_cmd(path, "init", "-q", "-b", "main")
    (path / "x.txt").write_text("x\n")
    (path / "y.txt").write_text("y\n")
    ctx = service.open_project(str(path))
    st = _status(ctx)
    gitcommit.commit_selected(ctx, "Prvi", [_pick(_row(st, "untracked", "x.txt"))])
    assert git_cmd(path, "ls-tree", "--name-only", "HEAD").split() == ["x.txt"]
    after = _status(ctx)
    assert [c.path for c in after.untracked] == ["y.txt"] and not after.staged


def test_partial_commit_during_merge_not_allowed(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "feature")
    (ctx.root / "a.txt").write_text("feature\n")
    git_cmd(ctx.root, "commit", "-qam", "f")
    git_cmd(ctx.root, "checkout", "-q", "main")
    (ctx.root / "b.txt").write_text("main\n")
    git_cmd(ctx.root, "commit", "-qam", "m")
    subprocess.run(["git", "merge", "--no-commit", "--no-ff", "feature"], cwd=ctx.root, capture_output=True)
    (ctx.root / "c.txt").write_text("drugo\n")
    st = _status(ctx)
    with pytest.raises(GitError) as e:
        gitcommit.commit_selected(ctx, "x", [_pick(_row(st, "unstaged", "c.txt"))])
    assert e.value.kind == "in_progress"
    res = gitcommit.commit_selected(ctx, "Merge", [_pick(c) for c in st.staged])     # the whole stage: a merge commit
    assert "Commit narejen" in res.summary
    assert len(git_cmd(ctx.root, "log", "-1", "--format=%P").split()) == 2


def test_pre_commit_hook_runs_and_failure_changes_nothing(ctx) -> None:
    hook = ctx.root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho zavrnjeno 1>&2\nexit 1\n", newline="\n")
    (ctx.root / "a.txt").write_text("z\n")
    (ctx.root / "b.txt").write_text("b-staged\n")
    git_cmd(ctx.root, "add", "b.txt")
    st = _status(ctx)
    head = git_cmd(ctx.root, "rev-parse", "HEAD")
    with pytest.raises(GitError):
        gitcommit.commit_selected(ctx, "x", [_pick(_row(st, "unstaged", "a.txt"))])
    assert git_cmd(ctx.root, "rev-parse", "HEAD") == head
    assert _status(ctx) == st                                             # index and working tree unchanged
    leftovers = [p.name for p in (ctx.root / ".git").iterdir() if p.name.startswith("aw-commit-index")]
    assert leftovers == []


def test_hook_does_not_inherit_literal_pathspecs(ctx) -> None:
    """GIT_LITERAL_PATHSPECS applies only to our path commands; a hook (e.g. `git diff --cached -- '*.txt'`) works
    with patterns as with a plain `git commit`."""
    hook = ctx.root / ".git" / "hooks" / "pre-commit"
    hook.write_text('#!/bin/sh\necho "${GIT_LITERAL_PATHSPECS:-prazno}" > .git/aw-kljuka.txt\n'
                    "git diff --cached --name-only -- '*.txt' >> .git/aw-kljuka.txt\n", newline="\n")
    (ctx.root / "a.txt").write_text("z\n")
    (ctx.root / "b.txt").write_text("b-staged\n")
    git_cmd(ctx.root, "add", "b.txt")
    st = _status(ctx)
    gitcommit.commit_selected(ctx, "kljuka", [_pick(_row(st, "unstaged", "a.txt"))])     # temporary index
    out = (ctx.root / ".git" / "aw-kljuka.txt").read_text().split()
    assert out == ["prazno", "a.txt"]


def test_square_bracket_in_name_is_not_pattern(ctx) -> None:
    """"[a].txt" as a pattern also matches "a.txt"; only the file with this name is chosen."""
    (ctx.root / "a.txt").write_text("spremenjena, ne gre v commit\n")
    (ctx.root / "[a].txt").write_text("oklepaj\n")
    st = _status(ctx)
    gitcommit.commit_selected(ctx, "oklepaj", [_pick(_row(st, "untracked", "[a].txt"))])
    assert _files_in_head(ctx) == {"[a].txt"}
    after = _status(ctx)
    assert [c.path for c in after.unstaged] == ["a.txt"] and not after.staged and not after.untracked


def test_deleted_staged_file(ctx) -> None:
    """A staged deletion as the only choice: the other staged entry stays staged."""
    git_cmd(ctx.root, "rm", "-q", "b.txt")
    (ctx.root / "c.txt").write_text("c-staged\n")
    git_cmd(ctx.root, "add", "c.txt")
    st = _status(ctx)
    gitcommit.commit_selected(ctx, "izbris", [_pick(_row(st, "staged", "b.txt"))])
    tree = set(git_cmd(ctx.root, "ls-tree", "--name-only", "HEAD").splitlines())
    assert "b.txt" not in tree and _show(ctx, "HEAD", "c.txt") == "c1\n"
    after = _status(ctx)
    assert [c.path for c in after.staged] == ["c.txt"] and not after.unstaged


def test_failed_index_sync_retries(ctx, monkeypatch) -> None:
    """The first `update-index` after the commit fails (e.g. index.lock): the second try syncs the real index."""
    from agenticworkspace.git.runner import GitRunner
    real_run = GitRunner.run
    calls = {"n": 0}

    def flaky(self, args, **kw):
        if args[:2] == ["update-index", "-z"] and kw.get("env") == gitcommit._LITERAL and not calls["n"]:
            calls["n"] += 1
            raise GitError("locked", "index.lock obstaja")
        return real_run(self, args, **kw)

    monkeypatch.setattr(GitRunner, "run", flaky)
    monkeypatch.setattr(gitcommit.time, "sleep", lambda _s: None)
    (ctx.root / "nova.txt").write_text("n\n")
    st = _status(ctx)
    gitcommit.commit_selected(ctx, "nova", [_pick(_row(st, "untracked", "nova.txt"))])
    assert calls["n"] == 1
    after = _status(ctx)
    assert not after.staged and not after.untracked                  # no reverse staged change


def test_status_marks_non_utf8_name(ctx) -> None:
    (ctx.root / "b.txt").write_text("b2\n")
    git_cmd(ctx.root, "add", "b.txt")
    path = non_utf8_in_index(ctx.root)
    st = _status(ctx)
    assert _row(st, "staged", path).name_ok is False
    assert _row(st, "staged", "b.txt").name_ok is True


def test_commit_selected_non_utf8_name_clear_error(ctx) -> None:
    """Before: "Staged content has changed since it was shown" forever — Git cannot find paths with "�"."""
    path = non_utf8_in_index(ctx.root)
    st = _status(ctx)
    with pytest.raises(GitError) as exc:
        gitcommit.commit_selected(ctx, "x", [_pick(_row(st, "staged", path))])
    assert exc.value.kind == "bad_name" and "UTF-8" in exc.value.message and "terminal" in exc.value.hint
    assert git_cmd(ctx.root, "rev-list", "--count", "HEAD").strip() == "1"


def test_nested_repo_after_commit_no_reverse_staged_change(ctx) -> None:
    """Status shows a nested repository as `dir/`, the commit records it as `dir` (gitlink): the real index follows."""
    sub = ctx.root / "dir"
    sub.mkdir()
    git_cmd(sub, "init", "-q", "-b", "main")
    (sub / "x.txt").write_text("x\n")
    git_cmd(sub, "add", "-A")
    git_cmd(sub, "commit", "-q", "-m", "x")
    (ctx.root / "b.txt").write_text("b2\n")
    st = _status(ctx)
    row = _row(st, "untracked", "dir/")
    gitcommit.commit_selected(ctx, "ugnezden", [_pick(row)])
    assert "dir" in _files_in_head(ctx)
    after = _status(ctx)
    assert not after.staged and [c.path for c in after.unstaged] == ["b.txt"]
