"""Cherry-pick, revert and rebase (modelled on JetBrains). Each action is started only by the user after a
confirmation.

Common rules (`_guard`): HEAD is on a branch, no other operation is in progress and tracked files have no changes —
so the result of the operation does not mix with work not yet committed, and aborting cannot lose anything. On a
conflict the operation stays in progress (`GitError` of kind "conflict") and is resolved in the same flow as a merge
(Conflicts → Merge Tool → Continue / Abort, `git.resolve`).

Rebase rewrites commit ids. Because the app never force-pushes, it is allowed only when none of the commits that would
move is on any remote yet (`rebase_plan`). Rebase is always non-interactive; merge commits in the range are flattened
(Git's default behaviour), which the window says before confirmation."""
from __future__ import annotations

from dataclasses import dataclass

from agenticworkspace.git import conflicts, operation
from agenticworkspace.git.actions import ActionResult, redacted_output
from agenticworkspace.git.errors import GitError, classify, ensure_ran
from agenticworkspace.git.runner import GitRunner, for_project
from agenticworkspace.git.status import get_status
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects.service import ProjectContext

# Git output when cherry-pick/revert (or a step on continue) brings no changes
EMPTY_NEEDLES = ("is now empty", "nothing to commit", "no changes - did you forget")


@dataclass(frozen=True)
class RebasePlan:
    """Estimate of rebasing the current branch onto `onto` before confirmation; `problem` says why it is not allowed or
    needed."""
    branch: str                  # the current branch being moved
    onto: str                    # name (branch/tag) or commit as the user chose it
    onto_sha: str
    moving: int                  # branch commits that "onto" does not have (they get new ids)
    merges: int                  # of these, merge commits (rebase flattens them)
    incoming: int                # commits of "onto" the branch does not have yet
    published: int               # of `moving`, already on some remote
    problem: str = ""            # non-empty = rebase not allowed or not needed (reason for the user)

    @property
    def fast_forward(self) -> bool:
        return self.moving == 0 and self.incoming > 0


def spec(sha: str, mainline: int | None = None) -> str:
    """The commit (and for a merge commit the parent the change is taken against) as one string for `on_action`."""
    return f"{sha} {mainline}" if mainline else sha


def parse_spec(value: str | None) -> tuple[str, int | None]:
    sha, _, main = (value or "").strip().partition(" ")
    return sha, int(main) if main.isdigit() and int(main) > 0 else None


def _verify(git: GitRunner, rev: str) -> str:
    rev = (rev or "").strip()
    if not rev or rev.startswith("-"):
        raise GitError("bad_rev", t("git.history.bad_rev"))
    result = git.run(["rev-parse", "-q", "--verify", f"{rev}^{{commit}}"], check=False)
    sha = result.text().strip()
    if result.code != 0 or not sha:
        raise GitError("bad_rev", t("git.history.not_found", rev=rev), t("git.history.not_found_hint"))
    return sha


def _count(git: GitRunner, *args: str) -> int:
    text = git.run(["rev-list", "--count", *args]).text().strip()
    return int(text) if text.isdigit() else 0


def _is_ancestor(git: GitRunner, sha: str, of: str = "HEAD") -> bool:
    return ensure_ran(git.run(["merge-base", "--is-ancestor", sha, of], check=False)).code == 0


def _parents(git: GitRunner, sha: str) -> list[str]:
    return git.run(["rev-list", "--parents", "-n", "1", sha]).text().split()[1:]


def _subject(git: GitRunner, sha: str) -> str:
    return git.run(["log", "-1", "--format=%s", sha], check=False).text().strip()


def _short(git: GitRunner, rev: str = "HEAD") -> str:
    return git.run(["rev-parse", "--short=8", rev]).text().strip()


def _problem(ctx: ProjectContext, git: GitRunner, what: str) -> tuple[str, str | None, str]:
    """(reason, branch, detail): the reason is empty when the action may start."""
    st = get_status(ctx, git)
    op = operation.detect(ctx, git)         # first: during a rebase HEAD is detached, but the cause is the operation
    if op is not None:
        return t("git.history.op_running", title=op.title), st.branch or op.branch, ""
    if not st.branch:
        return t("git.history.detached"), None, ""
    seen = dict.fromkeys(c.path for c in [*st.conflicts, *st.staged, *st.unstaged])
    if seen:
        files = list(seen)
        shown = ", ".join(files[:5]) + (" " + t("git.branch.more", n=len(files) - 5) if len(files) > 5 else "")
        return (t("git.history.dirty", count=len(files), files=shown, action=what), st.branch,
                "\n".join(files))
    return "", st.branch, ""


def blocked(ctx: ProjectContext, what: str, git: GitRunner | None = None) -> str:
    """Why a cherry-pick or revert must not start now (empty = it may) — for the window before confirmation."""
    return _problem(ctx, for_project(ctx, git), what)[0]


def _guard(ctx: ProjectContext, git: GitRunner, what: str) -> str:
    why, branch, detail = _problem(ctx, git, what)
    if why:
        raise GitError("blocked", why, detail=detail)
    assert branch is not None
    return branch


def _mainline(git: GitRunner, sha: str, mainline: int | None) -> list[str]:
    """`-m N` only for a merge commit (default the 1st parent, as in JetBrains); Git refuses it for a plain commit."""
    parents = _parents(git, sha)
    if len(parents) < 2:
        return []
    m = mainline or 1
    if m > len(parents):
        raise GitError("bad_parent", t("git.history.bad_parent", m=m))
    return ["-m", str(m)]


def _finish_empty(git: GitRunner, kind: str, out: str) -> bool:
    """Empty result (the changes are already on the branch): the operation is aborted so it does not stay hanging.
    Returns whether it was empty."""
    if not any(n in out.lower() for n in EMPTY_NEEDLES):
        return False
    git.run([kind, "--abort"], check=False)
    return True


# --- cherry-pick ----------------------------------------------------------------------------------------------------

def cherry_pick(ctx: ProjectContext, rev: str, mainline: int | None = None,
                git: GitRunner | None = None) -> ActionResult:
    """Applies the changes of a commit to the current branch as a new commit. Conflict → GitError("conflict"), the
    operation stays."""
    git = for_project(ctx, git)
    sha = _verify(git, rev)
    branch = _guard(ctx, git, "Cherry-pick")
    if _is_ancestor(git, sha):
        raise GitError("already", t("git.history.pick_already", sha=sha[:8], branch=branch),
                       t("git.history.pick_already_hint"))
    args = ["-c", "core.editor=true", "cherry-pick", *_mainline(git, sha, mainline), sha]
    result = git.run(args, check=False)
    out = redacted_output(result)
    if result.code != 0:
        if not conflicts.unmerged(ctx, git) and _finish_empty(git, "cherry-pick", out):
            raise GitError("empty", t("git.history.pick_empty", sha=sha[:8], branch=branch),
                           t("git.history.pick_empty_hint"), detail=out)
        raise classify(result)
    return ActionResult("cherry-pick", t("git.history.pick_done", sha=sha[:8], branch=branch, new=_short(git)), out,
                        _subject(git, sha))


# --- revert ---------------------------------------------------------------------------------------------------------

def revert_commit(ctx: ProjectContext, rev: str, mainline: int | None = None,
                  git: GitRunner | None = None) -> ActionResult:
    """A new commit that reverts the changes of the chosen commit; history is not rewritten (safe also after a push)."""
    git = for_project(ctx, git)
    sha = _verify(git, rev)
    branch = _guard(ctx, git, "Revert")
    if not _is_ancestor(git, sha):
        raise GitError("not_in_branch", t("git.history.not_in_branch", sha=sha[:8], branch=branch),
                       t("git.history.not_in_branch_hint"))
    args = ["-c", "core.editor=true", "revert", "--no-edit", *_mainline(git, sha, mainline), sha]
    result = git.run(args, check=False)
    out = redacted_output(result)
    if result.code != 0:
        if not conflicts.unmerged(ctx, git) and _finish_empty(git, "revert", out):
            raise GitError("empty", t("git.history.revert_empty", sha=sha[:8], branch=branch),
                           t("git.history.revert_empty_hint"), detail=out)
        raise classify(result)
    return ActionResult("revert", t("git.history.revert_done", sha=sha[:8], branch=branch, new=_short(git)), out,
                        _subject(git, "HEAD"))


# --- rebase ---------------------------------------------------------------------------------------------------------

def rebase_plan(ctx: ProjectContext, onto: str, git: GitRunner | None = None) -> RebasePlan:
    """What rebasing the current branch onto `onto` would do — without changes. `problem` says why it cannot start."""
    git = for_project(ctx, git)
    onto = (onto or "").strip()
    onto_sha = _verify(git, onto)
    why, branch, _detail = _problem(ctx, git, "Rebase")
    if branch is None and not why:
        raise GitError("detached", t("git.error.detached"), t("git.error.detached_rebase_hint"))
    if why or onto == branch:
        return RebasePlan(branch or "HEAD", onto, onto_sha, 0, 0, 0, 0, why or t("git.history.rebase_same"))
    moving = _count(git, "HEAD", "--not", onto_sha)
    merges = _count(git, "--merges", "HEAD", "--not", onto_sha)
    incoming = _count(git, onto_sha, "--not", "HEAD")
    published = moving - _count(git, "HEAD", "--not", onto_sha, "--remotes")
    if incoming == 0:
        why = t("git.history.rebase_up_to_date", branch=branch, onto=onto)
    elif published:
        why = tn("git.history.rebase_published", published, branch=branch, onto=onto)
    return RebasePlan(branch, onto, onto_sha, moving, merges, incoming, published, why)


def rebase(ctx: ProjectContext, onto: str, git: GitRunner | None = None) -> ActionResult:
    """Non-interactive rebase of the current branch onto `onto`. Checks the conditions again (the state may have
    changed after the window)."""
    git = for_project(ctx, git)
    plan = rebase_plan(ctx, onto, git)
    if plan.problem:
        raise GitError("blocked", plan.problem)
    result = git.run(["-c", "core.editor=true", "rebase", "--no-autostash", plan.onto_sha], check=False)
    out = redacted_output(result)
    if result.code != 0:
        raise classify(result)
    if plan.fast_forward:
        summary = t("git.history.rebase_ff", branch=plan.branch, onto=plan.onto)
    else:
        summary = tn("git.history.rebase_done", plan.moving, branch=plan.branch, onto=plan.onto)
    return ActionResult("rebase", summary, out, t("git.history.head_now", sha=_short(git)))
