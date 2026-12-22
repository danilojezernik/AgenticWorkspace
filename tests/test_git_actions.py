import pytest

from agenticworkspace.git import actions, branches
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.errors import GitError, classify_text
from agenticworkspace.projects import service
from conftest import git_cmd, non_utf8_in_index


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


@pytest.fixture
def remote_ctx(tmp_path, ctx):
    bare = tmp_path / "remote.git"
    git_cmd(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git_cmd(ctx.root, "remote", "add", "origin", str(bare))
    return ctx, bare


def _other_commit(tmp_path, bare, name="o.txt"):
    other = tmp_path / "drugi"
    if not other.exists():
        git_cmd(tmp_path, "clone", "-q", str(bare), str(other))
    else:
        git_cmd(other, "pull", "-q", "--no-rebase", "--no-edit")
    (other / name).write_text("o\n")
    git_cmd(other, "add", "-A")
    git_cmd(other, "commit", "-q", "-m", name)
    git_cmd(other, "push", "-q")


def _commit(ctx, name, text="x\n"):
    (ctx.root / name).write_text(text)
    actions.stage_all(ctx)
    actions.commit(ctx, name)


def test_commit_staged_only(ctx) -> None:
    (ctx.root / "staged.txt").write_text("s\n")
    (ctx.root / "unstaged.txt").write_text("u\n")
    (ctx.root / "a b.txt").write_text("2\n")
    actions.stage(ctx, ["staged.txt"])
    res = actions.commit(ctx, "dodan staged")
    assert "Commit narejen" in res.summary
    assert git_cmd(ctx.root, "show", "--name-only", "--format=", "HEAD").split() == ["staged.txt"]
    st = gitstatus.get_status(ctx)
    assert [c.path for c in st.unstaged] == ["a b.txt"] and [c.path for c in st.untracked] == ["unstaged.txt"]


def test_commit_without_staged_or_message(ctx) -> None:
    with pytest.raises(GitError) as e:
        actions.commit(ctx, "x")
    assert e.value.kind == "nothing"
    with pytest.raises(GitError) as e:
        actions.commit(ctx, "  ")
    assert e.value.kind == "empty_message"


def test_stage_unstage_first_commit(tmp_path, real_git) -> None:
    root = tmp_path / "prazen"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    (root / "x y.txt").write_text("1\n")
    ctx = service.open_project(str(root))
    actions.stage(ctx, ["x y.txt"])
    assert len(gitstatus.get_status(ctx).staged) == 1
    actions.unstage(ctx, ["x y.txt"])
    assert gitstatus.get_status(ctx).staged == []
    actions.stage_all(ctx)
    actions.unstage_all(ctx)
    assert gitstatus.get_status(ctx).staged == []
    assert branches.commit_log(ctx) == []


def test_stage_unstage(ctx) -> None:
    (ctx.root / "a b.txt").write_text("2\n")
    (ctx.root / "n.txt").write_text("n\n")
    actions.stage_all(ctx)
    assert len(gitstatus.get_status(ctx).staged) == 2
    actions.unstage(ctx, ["a b.txt"])
    st = gitstatus.get_status(ctx)
    assert [c.path for c in st.staged] == ["n.txt"] and [c.path for c in st.unstaged] == ["a b.txt"]


@pytest.mark.parametrize("action", ["stage", "unstage"])
def test_stage_unstage_non_utf8_name_clear_error(ctx, action) -> None:
    """Git cannot find a path with "�" (the name is not UTF-8): an explanation and the next step instead of the raw
    "pathspec … did not match"."""
    path = non_utf8_in_index(ctx.root)
    with pytest.raises(GitError) as exc:
        getattr(actions, action)(ctx, [path])
    assert exc.value.kind == "bad_name" and "UTF-8" in exc.value.message and "terminal" in exc.value.hint


def test_unstage_non_utf8_name_without_commits_reports_no_success(tmp_path, real_git) -> None:
    """Before the first commit `rm --cached --ignore-unmatch` silently skips paths with "�": it must not report
    "removed: 1"."""
    root = tmp_path / "prazen"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    path = non_utf8_in_index(root)
    ctx = service.open_project(str(root))
    with pytest.raises(GitError) as exc:
        actions.unstage(ctx, [path])
    assert exc.value.kind == "bad_name"


def test_stage_real_name_with_fffd_on_other_error_is_not_bad_name(ctx) -> None:
    """The "�" character can also be a real part of a valid name: "bad_name" only when Git really cannot find it in the
    error."""
    (ctx.root / "x�.txt").write_text("x\n")
    with pytest.raises(GitError) as exc:
        actions.stage(ctx, ["x�.txt", "ni.txt"])
    assert exc.value.kind != "bad_name"


def test_first_push_offers_upstream_then_fetch_pull(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    plan = actions.push_plan(ctx)
    assert plan.needs_upstream and plan.remotes == ["origin"]
    with pytest.raises(GitError) as e:
        actions.push(ctx)
    assert e.value.kind == "no_upstream" and e.value.hint
    actions.push(ctx, set_upstream=True, remote="origin")
    assert gitstatus.get_status(ctx).upstream == "origin/main"
    assert not actions.push_plan(ctx).needs_upstream
    _other_commit(tmp_path, bare)
    actions.fetch(ctx)
    assert gitstatus.get_status(ctx).behind == 1
    assert branches.last_fetch(ctx) is not None
    res = actions.pull(ctx)
    assert "merge" in res.summary and (ctx.root / "o.txt").exists()
    _commit(ctx, "l.txt")
    assert gitstatus.get_status(ctx).ahead == 1
    actions.push(ctx)
    assert gitstatus.get_status(ctx).ahead == 0


def test_pull_mode_from_config_no_unexpected_rebase(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    assert actions.pull_mode(ctx) == "merge"
    _other_commit(tmp_path, bare, "o.txt")
    _commit(ctx, "l.txt")
    actions.pull(ctx)                       # diverged branches without configuration → merge commit, not rebase
    assert len(git_cmd(ctx.root, "log", "--merges", "--format=%H").split()) == 1
    git_cmd(ctx.root, "config", "pull.rebase", "true")
    assert actions.pull_mode(ctx) == "rebase"
    _commit(ctx, "m.txt")
    actions.push(ctx)
    _other_commit(tmp_path, bare, "p.txt")
    _commit(ctx, "n.txt")
    res = actions.pull(ctx)
    assert "rebase" in res.summary
    assert len(git_cmd(ctx.root, "log", "--merges", "--format=%H").split()) == 1   # still only the previous one


def test_branch_switch_with_local_changes_warns(ctx) -> None:
    assert branches.create_branch(ctx, "funkcija/x") == "funkcija/x"
    (ctx.root / "a b.txt").write_text("spremenjeno\n")
    with pytest.raises(GitError) as e:
        branches.switch_branch(ctx, "main")
    assert e.value.kind == "dirty" and "a b.txt" in e.value.message
    assert gitstatus.get_status(ctx).branch == "funkcija/x"
    branches.switch_branch(ctx, "main", confirmed=True)
    assert gitstatus.get_status(ctx).branch == "main"
    assert [b.name for b in branches.list_branches(ctx)] == ["main", "funkcija/x"]
    with pytest.raises(GitError) as e:
        branches.create_branch(ctx, "--slaba ime")
    assert e.value.kind == "bad_branch"


def test_merge_and_conflict(ctx) -> None:
    branches.create_branch(ctx, "druga")
    _commit(ctx, "d.txt")
    branches.switch_branch(ctx, "main")
    _commit(ctx, "m.txt")
    assert "združena" in actions.merge(ctx, "druga").summary
    with pytest.raises(GitError) as e:
        actions.merge(ctx, "main")
    assert e.value.kind == "same_branch"
    branches.create_branch(ctx, "k1")
    _commit(ctx, "a b.txt", "k1\n")
    branches.switch_branch(ctx, "main")
    _commit(ctx, "a b.txt", "main\n")
    with pytest.raises(GitError) as e:
        actions.merge(ctx, "k1")
    assert e.value.kind == "conflict" and e.value.hint
    assert len(gitstatus.get_status(ctx).conflicts) == 1


def test_history(ctx) -> None:
    (ctx.root / "n.txt").write_text("n\n")
    git_cmd(ctx.root, "mv", "a b.txt", "c d.txt")
    actions.stage_all(ctx)
    actions.commit(ctx, "več")
    log = branches.commit_log(ctx)
    assert [c.subject for c in log] == ["več", "začetek"]
    files = {(f.status, f.path, f.orig_path) for f in branches.commit_files(ctx, log[0].sha)}
    assert files == {("A", "n.txt", None), ("R", "c d.txt", "a b.txt")}


def test_errors_have_next_step(ctx) -> None:
    with pytest.raises(GitError) as e:
        actions.fetch(ctx)
    assert e.value.kind == "no_remote" and e.value.hint
    with pytest.raises(GitError) as e:
        actions.push(ctx)
    assert e.value.kind == "no_remote"
    git_cmd(ctx.root, "remote", "add", "origin", str(ctx.root.parent / "ne-obstaja.git"))
    with pytest.raises(GitError) as e:
        actions.pull(ctx)
    assert e.value.kind == "no_upstream" and e.value.hint
    assert classify_text("! [rejected] main -> main (non-fast-forward)").kind == "rejected"
    assert classify_text("fatal: Authentication failed for x").kind == "auth"
    assert classify_text("error: Your local changes to the following files would be overwritten by merge").kind \
        == "local_changes"
    assert classify_text("fatal: unable to access x: Could not resolve host").kind == "network"


def test_rejected_push(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    _other_commit(tmp_path, bare)
    _commit(ctx, "l.txt")
    with pytest.raises(GitError) as e:
        actions.push(ctx)
    assert e.value.kind == "rejected" and "pull" in e.value.hint.lower()


def test_no_command_runs_through_shell() -> None:
    from agenticworkspace.core import proc
    from agenticworkspace.git.runner import GitRunner

    class Recorder:
        argvs: list = []

        def run(self, argv, **kw):
            self.argvs.append((argv, kw))
            return proc.Result(argv, 0, b"", b"", False)

    rec = Recorder()
    ctx = service.ProjectContext.__new__(service.ProjectContext)
    git = GitRunner.__new__(GitRunner)
    git.ctx, git._runner = ctx, rec
    object.__setattr__(ctx, "env", __import__("agenticworkspace.core.env", fromlist=["x"]).WindowsEnv())
    object.__setattr__(ctx, "root", None)
    object.__setattr__(ctx, "git_root", None)
    git.run(["commit", "-F", "-"], stdin=b"sporocilo; rm -rf /")
    argv, kw = rec.argvs[0]
    assert isinstance(argv, list) and argv[0] == "git" and kw["stdin"] == b"sporocilo; rm -rf /"
    import inspect
    assert "shell=True" not in inspect.getsource(proc)


def test_push_without_commits_reports_no_success(tmp_path, remote_ctx) -> None:
    ctx, _bare = remote_ctx
    assert [c.subject for c in actions.outgoing(ctx)] == [git_cmd(ctx.root, "log", "-1", "--format=%s").strip()]
    actions.push(ctx, set_upstream=True)
    plan = actions.push_plan(ctx)
    assert plan.ahead == 0 and plan.upstream_remote == "origin" and plan.target_branch == "main"
    assert actions.outgoing(ctx) == []
    with pytest.raises(GitError) as e:
        actions.push(ctx)
    assert e.value.kind == "nothing_to_push" and e.value.hint
    _commit(ctx, "a.txt")
    _commit(ctx, "b.txt")
    assert [c.subject for c in actions.outgoing(ctx)] == ["b.txt", "a.txt"]
    res = actions.push(ctx)
    assert res.summary == "Push na origin/main: 2 commita."
    assert actions.outgoing(ctx) == []


def test_push_with_tags_and_detached_head(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    _commit(ctx, "c.txt")
    git_cmd(ctx.root, "tag", "-a", "v1", "-m", "izdaja")               # --follow-tags sends only annotated tags
    actions.push(ctx, tags=True)
    assert "v1" in git_cmd(bare, "tag").split()
    git_cmd(ctx.root, "checkout", "-q", "--detach")
    assert actions.outgoing(ctx) == []
    with pytest.raises(GitError) as e:
        actions.push(ctx)
    assert e.value.kind == "detached"


def test_push_to_other_remote_keeps_upstream(tmp_path, remote_ctx) -> None:
    ctx, _bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    second = tmp_path / "drugi.git"
    git_cmd(tmp_path, "init", "--bare", "-q", str(second))
    git_cmd(ctx.root, "remote", "add", "kopija", str(second))
    assert len(actions.outgoing(ctx, "kopija")) == 1          # the remote has nothing yet
    res = actions.push(ctx, remote="kopija")
    assert res.summary.startswith("Push na kopija/main:")
    assert gitstatus.get_status(ctx).upstream == "origin/main"
    with pytest.raises(GitError) as e:
        actions.outgoing(ctx, "--ne")
    assert e.value.kind == "no_remote"


def test_push_to_other_target_branch_keeps_upstream(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    _commit(ctx, "a.txt")
    plan = actions.push_plan(ctx)
    assert plan.remote_branches == ("origin/main",) and plan.branches_on("origin") == ["main"]
    assert plan.default_target("origin") == "main" and not plan.is_new("origin", "main")
    assert plan.is_new("origin", "objava")
    # new branch: only the commits the remote has nowhere (the first commit is already on origin/main)
    assert [c.subject for c in actions.outgoing(ctx, "origin", "objava")] == ["a.txt"]
    res = actions.push(ctx, remote="origin", target="objava")
    assert res.summary == "Push na origin/objava: 1 commit."
    assert git_cmd(bare, "rev-parse", "objava").strip() == git_cmd(ctx.root, "rev-parse", "HEAD").strip()
    assert gitstatus.get_status(ctx).upstream == "origin/main"          # the upstream stays
    assert actions.outgoing(ctx, "origin", "objava") == []
    assert [c.subject for c in actions.outgoing(ctx)] == ["a.txt"]        # not yet sent to the upstream
    assert "origin/objava" in actions.push_plan(ctx).remote_branches


def test_first_push_to_differently_named_branch_sets_upstream(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    git_cmd(ctx.root, "tag", "main")  # a tag named like the branch: the refspec is unambiguous
    res = actions.push(ctx, set_upstream=True, remote="origin", target="feature/x")
    assert res.summary == "Push na origin/feature/x: 1 commit."
    assert gitstatus.get_status(ctx).upstream == "origin/feature/x"
    plan = actions.push_plan(ctx)
    assert plan.target_branch == "feature/x" and plan.default_target("origin") == "feature/x"
    _commit(ctx, "b.txt")
    assert actions.push(ctx).summary == "Push na origin/feature/x: 1 commit."      # default target = upstream


def test_push_upto_chosen_commit(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    for name in ("a.txt", "b.txt", "c.txt"):
        _commit(ctx, name)
    pending = actions.outgoing(ctx)
    assert [c.subject for c in pending] == ["c.txt", "b.txt", "a.txt"]
    assert pending[0].parents == (pending[1].sha,)
    res = actions.push(ctx, upto=pending[1].sha)
    assert res.summary == f"Push na origin/main: 2 commita (do {pending[1].short})."
    assert git_cmd(bare, "rev-parse", "main").strip() == pending[1].sha
    assert [c.subject for c in actions.outgoing(ctx)] == ["c.txt"]
    with pytest.raises(GitError) as e:
        actions.push(ctx, upto=pending[2].sha)                             # already on the remote
    assert e.value.kind == "bad_commit"
    with pytest.raises(GitError) as e:
        actions.push(ctx, upto="--force")
    assert e.value.kind == "bad_commit"
    assert actions.push(ctx, upto=pending[0].sha).summary == "Push na origin/main: 1 commit."    # newest = all


def test_first_push_upto_commit_sets_upstream(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    _commit(ctx, "a.txt")
    pending = actions.outgoing(ctx)
    res = actions.push(ctx, set_upstream=True, target="objava", upto=pending[1].sha)
    assert res.summary == f"Push na origin/objava: 1 commit (do {pending[1].short})."
    assert git_cmd(bare, "rev-parse", "objava").strip() == pending[1].sha
    st = gitstatus.get_status(ctx)
    assert st.upstream == "origin/objava" and st.ahead == 1


def test_first_push_upto_commit_without_tracking_branch_warns(tmp_path, remote_ctx) -> None:
    """A remote that does not mirror all branches (a narrower `remote.<r>.fetch`): the push succeeds, but the upstream
    cannot be set — the summary says so, not only the output."""
    ctx, bare = remote_ctx
    git_cmd(ctx.root, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
    _commit(ctx, "a.txt")
    pending = actions.outgoing(ctx)
    res = actions.push(ctx, set_upstream=True, target="objava", upto=pending[1].sha)
    assert git_cmd(bare, "rev-parse", "objava").strip() == pending[1].sha
    assert gitstatus.get_status(ctx).upstream is None
    assert "upstream ni nastavljen" in res.summary


def test_first_push_upto_commit_branch_with_dash(tmp_path, remote_ctx) -> None:
    """The local branch name goes to `git branch` after `--`: `-x` (created with update-ref) is not a switch."""
    ctx, bare = remote_ctx
    _commit(ctx, "a.txt")
    git_cmd(ctx.root, "update-ref", "refs/heads/-x", "HEAD")
    git_cmd(ctx.root, "symbolic-ref", "HEAD", "refs/heads/-x")
    pending = actions.outgoing(ctx, "origin", "objava")
    res = actions.push(ctx, set_upstream=True, target="objava", upto=pending[1].sha)
    assert "upstream ni nastavljen" not in res.summary
    assert gitstatus.get_status(ctx).upstream == "origin/objava"


def test_push_upto_merge_commit_sends_both_branches(tmp_path, remote_ctx) -> None:
    """"Push up to" a merge commit sends the merge and both parents; the count in the window (`upto_count`) matches the
    summary."""
    from agenticworkspace.ui.components.push_dialog import upto_count
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)

    def lf_commit(name: str) -> None:             # LF: git_cmd runs with core.autocrlf=false (CRLF would be a change)
        (ctx.root / name).write_bytes(b"x\n")
        git_cmd(ctx.root, "add", name)
        git_cmd(ctx.root, "commit", "-qm", name)

    git_cmd(ctx.root, "switch", "-q", "-c", "stran")
    lf_commit("s.txt")
    git_cmd(ctx.root, "switch", "-q", "main")
    lf_commit("m.txt")
    git_cmd(ctx.root, "merge", "-q", "--no-ff", "--no-edit", "stran")
    merge_sha = git_cmd(ctx.root, "rev-parse", "HEAD").strip()
    lf_commit("c.txt")
    pending = actions.outgoing(ctx)
    assert len(pending) == 4
    merge = next(c for c in pending if c.sha == merge_sha)
    assert len(merge.parents) == 2 and upto_count(pending, merge_sha) == 3
    res = actions.push(ctx, upto=merge_sha)
    assert res.summary == f"Push na origin/main: 3 commiti (do {merge.short})."
    assert git_cmd(bare, "rev-parse", "main").strip() == merge_sha
    assert [c.subject for c in actions.outgoing(ctx)] == ["c.txt"]


def test_push_to_branch_unknown_locally_claims_no_new_branch(tmp_path, remote_ctx) -> None:
    """Stale `refs/remotes` (the branch was created elsewhere, without a fetch): git sends nothing ("Everything
    up-to-date") — the summary must not claim a new branch was created."""
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    git_cmd(tmp_path, "clone", "-q", str(bare), str(tmp_path / "drugje"))
    git_cmd(tmp_path / "drugje", "push", "-q", "origin", "main:refs/heads/objava")
    assert actions.push_plan(ctx).is_new("origin", "objava")
    with pytest.raises(GitError) as e:
        actions.push(ctx, target="objava")
    assert e.value.kind == "nothing_to_push" and "fetch" in e.value.hint
    git_cmd(tmp_path / "drugje", "push", "-q", "origin", "main:refs/heads/izdaja")
    git_cmd(ctx.root, "switch", "-q", "-c", "lokalna")                    # no upstream: the first push
    res = actions.push(ctx, set_upstream=True, target="izdaja")
    assert res.summary == "Push na origin/izdaja: veja na remotu je že enaka — upstream nastavljen."
    assert gitstatus.get_status(ctx).upstream == "origin/izdaja"


def test_plan_with_slash_in_remote_name() -> None:
    """Remotes `fork` and `fork/a`: branch `fork/a/dev` belongs to the longer name (as with the upstream)."""
    plan = actions.PushPlan(branch="lokalna", upstream="fork/a/dev", remotes=["fork", "fork/a"], needs_upstream=False,
                            remote_branches=("fork/main", "fork/b/c", "fork/a/dev", "fork/a/x"))
    assert plan.upstream_remote == "fork/a" and plan.target_branch == "dev"
    assert plan.branches_on("fork") == ["b/c", "main"]
    assert plan.branches_on("fork/a") == ["dev", "x"]
    assert plan.is_new("fork", "dev") and not plan.is_new("fork/a", "dev")
    assert plan.default_target("fork/a") == "dev" and plan.default_target("fork") == "lokalna"


@pytest.mark.parametrize("name", ["", "-x", "a b", "a..b", "x~1", "a^", "a:b", "a?", "a*", "a[", "a\\b", "x/", "/x",
                                 "a//b", "x.lock", "a/x.lock/b", "x.", ".x", "a/.b", "@", "a@{1}", "HEAD", "a\tb"])
def test_invalid_target_branch_name(name) -> None:
    assert actions.target_problem(name)
    with pytest.raises(GitError) as e:
        actions.check_target(name)
    assert e.value.kind == "bad_branch" and e.value.hint


def test_valid_target_branch_name_and_push_refusal(remote_ctx) -> None:
    ctx, _bare = remote_ctx
    for name in ("dev", "feature/x", "popravek-č", "v1.2", "a@b"):
        assert actions.target_problem(name) == "", name
    with pytest.raises(GitError) as e:
        actions.push(ctx, set_upstream=True, target="a..b")
    assert e.value.kind == "bad_branch"
    with pytest.raises(GitError) as e:
        actions.outgoing(ctx, "origin", "-f")
    assert e.value.kind == "bad_branch"


def test_new_branch_without_new_commits_is_published(tmp_path, remote_ctx) -> None:
    ctx, bare = remote_ctx
    actions.push(ctx, set_upstream=True)
    short = git_cmd(ctx.root, "rev-parse", "--short", "HEAD").strip()
    assert actions.outgoing(ctx, "origin", "kopija") == []                 # all commits are already on origin/main
    res = actions.push(ctx, remote="origin", target="kopija")
    assert res.summary == f"Push na origin/kopija: nova veja na »{short}« (brez novih commitov)."
    assert "kopija" in git_cmd(bare, "branch", "--format=%(refname:short)").split()
    with pytest.raises(GitError) as e:                                     # it exists now: nothing to send
        actions.push(ctx, remote="origin", target="kopija")
    assert e.value.kind == "nothing_to_push"
    git_cmd(ctx.root, "switch", "-q", "-c", "sveza")                        # a fresh branch without its own commits
    res = actions.push(ctx, set_upstream=True)
    assert res.summary.startswith("Push na origin/sveza: nova veja")
    assert gitstatus.get_status(ctx).upstream == "origin/sveza"
