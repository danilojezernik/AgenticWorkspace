"""Cherry-pick, revert and rebase (git/history.py) and continuing an empty step (git/resolve.py) — real Git."""
import pytest

from agenticworkspace.git import actions, history, operation, resolve
from agenticworkspace.git import log as gitlog
from agenticworkspace.git.errors import GitError
from agenticworkspace.projects import service
from conftest import git_cmd


@pytest.fixture(autouse=True)
def _ident(monkeypatch):
    for k, v in (("NAME", "Test"), ("EMAIL", "test@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{k}", v)
        monkeypatch.setenv(f"GIT_COMMITTER_{k}", v)


@pytest.fixture
def ctx(tmp_path, real_git):
    path = tmp_path / "repo zgodovina"
    path.mkdir()
    git_cmd(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("1\n")
    git_cmd(path, "add", "-A")
    git_cmd(path, "commit", "-q", "-m", "začetek")
    return service.open_project(str(path))


def _commit(ctx, name, text="x\n", message=None):
    (ctx.root / name).write_text(text)
    git_cmd(ctx.root, "add", "-A")
    git_cmd(ctx.root, "commit", "-q", "-m", message or name)
    return _sha(ctx, "HEAD")


def _sha(ctx, rev):
    return git_cmd(ctx.root, "rev-parse", rev).strip()


def _subject(ctx, rev="HEAD"):
    return git_cmd(ctx.root, "log", "-1", "--format=%s", rev).strip()


def test_spec_in_parse_spec() -> None:
    assert history.parse_spec(history.spec("abc")) == ("abc", None)
    assert history.parse_spec(history.spec("abc", 2)) == ("abc", 2)
    assert history.parse_spec("abc 0") == ("abc", None) and history.parse_spec(None) == ("", None)


# --- cherry-pick ----------------------------------------------------------------------------------------------------

def test_cherry_pick_applies_commit_and_detail_knows_head(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    pick = _commit(ctx, "b.txt", "b\n", "dodaj b")
    git_cmd(ctx.root, "checkout", "-q", "main")
    assert gitlog.detail(ctx, pick).in_head is False
    r = history.cherry_pick(ctx, pick)
    assert "Cherry-pick" in r.summary and "»main«" in r.summary and r.caption == "dodaj b"
    assert (ctx.root / "b.txt").read_text() == "b\n" and _subject(ctx) == "dodaj b"
    assert operation.detect(ctx) is None
    assert gitlog.detail(ctx, _sha(ctx, "HEAD")).in_head is True
    with pytest.raises(GitError) as e:                      # a commit from the HEAD history: not needed
        history.cherry_pick(ctx, _sha(ctx, "HEAD~1"))
    assert e.value.kind == "already"


def test_cherry_pick_empty_aborts_and_leaves_no_operation(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    pick = _commit(ctx, "a.txt", "2\n", "ista sprememba")
    git_cmd(ctx.root, "checkout", "-q", "main")
    _commit(ctx, "a.txt", "2\n", "že na main")
    head = _sha(ctx, "HEAD")
    with pytest.raises(GitError) as e:
        history.cherry_pick(ctx, pick)
    assert e.value.kind == "empty" and "že na veji »main«" in e.value.message
    assert operation.detect(ctx) is None and _sha(ctx, "HEAD") == head


def test_cherry_pick_conflict_continue_and_empty_step(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    pick = _commit(ctx, "a.txt", "veja\n", "na veji")
    git_cmd(ctx.root, "checkout", "-q", "main")
    _commit(ctx, "a.txt", "main\n", "na main")
    with pytest.raises(GitError) as e:
        history.cherry_pick(ctx, pick)
    assert e.value.kind == "conflict"
    op = operation.detect(ctx)
    assert op is not None and op.kind == "cherry-pick" and op.op_id == pick
    # the resolution keeps main's state → the commit would be empty: "Continue" skips the step, the operation ends
    (ctx.root / "a.txt").write_text("main\n")
    actions.stage(ctx, ["a.txt"])
    r = resolve.continue_operation(ctx, op)
    assert "preskočen" in r.summary
    assert operation.detect(ctx) is None and _subject(ctx) == "na main"


def test_cherry_pick_conflict_resolved_creates_commit(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    pick = _commit(ctx, "a.txt", "veja\n", "na veji")
    git_cmd(ctx.root, "checkout", "-q", "main")
    _commit(ctx, "a.txt", "main\n", "na main")
    with pytest.raises(GitError):
        history.cherry_pick(ctx, pick)
    (ctx.root / "a.txt").write_text("oboje\n")
    actions.stage(ctx, ["a.txt"])
    resolve.continue_operation(ctx, operation.detect(ctx))
    assert operation.detect(ctx) is None and _subject(ctx) == "na veji"


# --- revert ---------------------------------------------------------------------------------------------------------

def test_revert_undoes_commit_without_rewriting_history(ctx) -> None:
    target = _commit(ctx, "b.txt", "b\n", "dodaj b")
    _commit(ctx, "c.txt", "c\n", "dodaj c")
    before = _sha(ctx, "HEAD")
    r = history.revert_commit(ctx, target)
    assert "Revert" in r.summary and _subject(ctx) == 'Revert "dodaj b"'
    assert not (ctx.root / "b.txt").exists() and (ctx.root / "c.txt").exists()
    assert _sha(ctx, "HEAD~1") == before                     # a new commit on top, the old ones stay
    with pytest.raises(GitError) as e:                       # reverting the revert changes nothing
        history.revert_commit(ctx, target)
    assert e.value.kind == "empty" and operation.detect(ctx) is None


def test_revert_only_for_current_branch_commits(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    other = _commit(ctx, "b.txt")
    git_cmd(ctx.root, "checkout", "-q", "main")
    with pytest.raises(GitError) as e:
        history.revert_commit(ctx, other)
    assert e.value.kind == "not_in_branch"


def test_revert_merge_commit_against_chosen_parent(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    _commit(ctx, "f.txt", "f\n")
    git_cmd(ctx.root, "checkout", "-q", "main")
    _commit(ctx, "m.txt", "m\n")
    git_cmd(ctx.root, "merge", "-q", "--no-ff", "-m", "združi", "funkcija")
    merge = _sha(ctx, "HEAD")
    history.revert_commit(ctx, merge)                        # default 1st parent: removes what the branch brought
    assert not (ctx.root / "f.txt").exists() and (ctx.root / "m.txt").exists()
    git_cmd(ctx.root, "reset", "-q", "--hard", merge)
    history.revert_commit(ctx, merge, 2)                     # 2nd parent: removes what main had
    assert (ctx.root / "f.txt").exists() and not (ctx.root / "m.txt").exists()
    with pytest.raises(GitError) as e:
        history.revert_commit(ctx, merge, 3)
    assert e.value.kind == "bad_parent"


# --- common rules -------------------------------------------------------------------------------------------------

def test_local_changes_and_detached_head_stop(ctx) -> None:
    target = _commit(ctx, "b.txt")
    (ctx.root / "novo.txt").write_text("nesledena ne moti\n")
    assert history.blocked(ctx, "Revert") == ""
    (ctx.root / "a.txt").write_text("spremenjeno\n")
    why = history.blocked(ctx, "Revert")
    assert "lokalne spremembe (1): a.txt" in why and "Revert potrebuje čisto delovno mapo" in why
    with pytest.raises(GitError) as e:
        history.revert_commit(ctx, target)
    assert e.value.kind == "blocked"
    git_cmd(ctx.root, "checkout", "-q", "--", "a.txt")
    git_cmd(ctx.root, "checkout", "-q", "--detach")
    assert "odklopljen" in history.blocked(ctx, "Cherry-pick")
    with pytest.raises(GitError) as e:
        history.cherry_pick(ctx, "--all")
    assert e.value.kind == "bad_rev"


# --- rebase ---------------------------------------------------------------------------------------------------------

def _diverge(ctx):
    """main: first commit → m1; the other branch (current): first commit → f1 → f2."""
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    _commit(ctx, "f1.txt")
    _commit(ctx, "f2.txt")
    git_cmd(ctx.root, "checkout", "-q", "main")
    _commit(ctx, "m1.txt")
    git_cmd(ctx.root, "checkout", "-q", "funkcija")


def test_rebase_moves_commits_on_top(ctx) -> None:
    _diverge(ctx)
    old = _sha(ctx, "HEAD")
    plan = history.rebase_plan(ctx, "main")
    assert (plan.branch, plan.moving, plan.incoming, plan.published, plan.problem) == ("funkcija", 2, 1, 0, "")
    assert not plan.fast_forward
    r = history.rebase(ctx, "main")
    assert "prenesenih 2 commita" in r.summary
    assert _sha(ctx, "HEAD~2") == _sha(ctx, "main") and _sha(ctx, "HEAD") != old
    assert git_cmd(ctx.root, "rev-list", "--merges", "--count", "HEAD").strip() == "0"
    assert history.rebase_plan(ctx, "main").problem.startswith("Veja »funkcija« že vsebuje")


def test_rebase_fast_forward_and_same_branch(ctx) -> None:
    git_cmd(ctx.root, "branch", "zadaj")
    _commit(ctx, "b.txt")
    git_cmd(ctx.root, "checkout", "-q", "zadaj")
    plan = history.rebase_plan(ctx, "main")
    assert plan.fast_forward and plan.problem == ""
    assert "fast-forward" in history.rebase(ctx, "main").summary
    assert _sha(ctx, "HEAD") == _sha(ctx, "main")
    assert history.rebase_plan(ctx, "zadaj").problem == "Veje ni mogoče prenesti same nase."


def test_rebase_of_published_commits_not_allowed(ctx, tmp_path) -> None:
    """The app never force-pushes: a rebase of commits already on the remote is refused with a reason."""
    _diverge(ctx)
    remote = tmp_path / "remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", str(remote))
    git_cmd(ctx.root, "remote", "add", "origin", str(remote))
    git_cmd(ctx.root, "push", "-q", "origin", "HEAD~1:refs/heads/funkcija")      # only f1 is published
    plan = history.rebase_plan(ctx, "main")
    assert plan.published == 1 and plan.moving == 2
    assert plan.problem.startswith("1 commit iz »funkcija« je že na remotu") and "force" in plan.problem
    old = _sha(ctx, "HEAD")
    with pytest.raises(GitError) as e:
        history.rebase(ctx, "main")
    assert e.value.kind == "blocked" and _sha(ctx, "HEAD") == old


def test_rebase_conflict_and_abort(ctx) -> None:
    git_cmd(ctx.root, "checkout", "-q", "-b", "funkcija")
    _commit(ctx, "a.txt", "veja\n")
    git_cmd(ctx.root, "checkout", "-q", "main")
    _commit(ctx, "a.txt", "main\n")
    git_cmd(ctx.root, "checkout", "-q", "funkcija")
    old = _sha(ctx, "HEAD")
    with pytest.raises(GitError) as e:
        history.rebase(ctx, "main")
    assert e.value.kind == "conflict"
    op = operation.detect(ctx)
    assert op is not None and op.kind == "rebase" and op.branch == "funkcija"
    assert "Rebase je v teku" in history.rebase_plan(ctx, "main").problem
    resolve.abort_operation(ctx, op)
    assert operation.detect(ctx) is None and _sha(ctx, "HEAD") == old
