"""Conflict resolution: save the result, mark as resolved, continue or abort the operation.

Each action is started only by the user. `reset --hard`, `clean` and push do NOT exist here."""
from __future__ import annotations

from pathlib import Path

from agenticworkspace.core import textio
from agenticworkspace.git import conflicts, operation
from agenticworkspace.git.actions import ActionResult, redacted_output
from agenticworkspace.git.errors import GitError, classify
from agenticworkspace.git.history import EMPTY_NEEDLES
from agenticworkspace.git.runner import GitRunner
from agenticworkspace.git.status import FileChange, get_status
from agenticworkspace.i18n import t
from agenticworkspace.merge import markers
from agenticworkspace.projects.service import ProjectContext

_LIT = "--literal-pathspecs"


def worktree_path(ctx: ProjectContext, rel: str) -> Path:
    """Path to a file in the repository; refuses `..`, absolute paths and paths outside the root."""
    root = Path(ctx.git_root or ctx.root)
    pure = Path(rel)
    if not rel or pure.is_absolute() or ".." in pure.parts or rel.startswith(("-", "/", "\\")):
        raise GitError("bad_path", t("git.resolve.bad_path"))
    full = (root / pure).resolve()
    if root.resolve() not in full.parents:
        raise GitError("bad_path", t("git.resolve.outside"))
    return root / pure


def remaining_markers(text: str) -> list[int]:
    return markers.marker_lines(text)


def save_result(ctx: ProjectContext, rel: str, text: str, like: textio.TextFile,
                expect: textio.Fingerprint | None) -> textio.Fingerprint:
    """Saves the result into the working file (encoding and line endings kept). Does not touch Git."""
    return textio.write_text(worktree_path(ctx, rel), text, like, expect=expect)


def _require_unmerged(ctx: ProjectContext, rel: str, git: GitRunner) -> dict[int, tuple[str, str]]:
    st = conflicts.unmerged(ctx, git).get(rel)
    if not st:
        raise GitError("not_conflict", t("git.conflict.gone"), t("git.conflict.gone_hint"))
    return st


def mark_resolved(ctx: ProjectContext, rel: str, git: GitRunner | None = None) -> ActionResult:
    """`git add` (or `git rm` if the file does not exist) for this one path only."""
    git = git or GitRunner(ctx)
    worktree_path(ctx, rel)
    _require_unmerged(ctx, rel, git)
    conflicts.list_conflicts(ctx, git)                      # record the paths seen
    if worktree_path(ctx, rel).exists():
        result = git.run([_LIT, "add", "--", rel])
        message = t("git.resolve.marked", path=rel)
    else:
        result = git.run([_LIT, "rm", "-q", "--", rel])
        message = t("git.resolve.deletion_marked", path=rel)
    return ActionResult("resolve", message, redacted_output(result))


def resolve_with_side(ctx: ProjectContext, rel: str, side: str, git: GitRunner | None = None) -> ActionResult:
    """The whole file from the left (`--ours`, stage 2) or right (`--theirs`, stage 3) side. If the file does not exist
    on that side (deletion), the deletion is confirmed. Useful for binary and one-sided conflicts."""
    if side not in ("left", "right"):
        raise ValueError(side)
    git = git or GitRunner(ctx)
    worktree_path(ctx, rel)
    stages = _require_unmerged(ctx, rel, git)
    stage = 2 if side == "left" else 3
    if stage in stages:
        git.run([_LIT, "checkout", "--ours" if side == "left" else "--theirs", "--", rel])
        git.run([_LIT, "add", "--", rel])
        message = t("git.resolve.kept_left" if side == "left" else "git.resolve.kept_right", path=rel)
    else:
        git.run([_LIT, "rm", "-q", "--", rel])
        message = t("git.resolve.deletion_confirmed", path=rel)
    return ActionResult("resolve", message, "")


def included_changes(ctx: ProjectContext, git: GitRunner | None = None) -> list[FileChange]:
    """Staged files that continuing the operation will include."""
    return get_status(ctx, git or GitRunner(ctx)).staged


def default_message(ctx: ProjectContext, git: GitRunner | None = None) -> str:
    """Suggested merge commit message from `.git/MERGE_MSG` without comment lines (`#`)."""
    git = git or GitRunner(ctx)
    gd = operation.git_dir(ctx, git)
    try:
        raw = (gd / "MERGE_MSG").read_text(encoding="utf-8", errors="replace") if gd else ""
    except OSError:
        raw = ""
    return "\n".join(ln for ln in raw.splitlines() if not ln.startswith("#")).strip()


def continue_operation(ctx: ProjectContext, op: operation.Operation | None, message: str = "",
                       git: GitRunner | None = None) -> ActionResult:
    """Merge: `commit` with the confirmed message. Rebase/cherry-pick/revert: `<op> --continue` without an editor. If
    unresolved files remain or new conflicts arise, it says so (does not create a commit)."""
    git = git or GitRunner(ctx)
    if op is None:
        raise GitError("no_operation", t("git.resolve.no_operation"))
    if conflicts.unmerged(ctx, git):
        raise GitError("unresolved", t("git.resolve.unresolved"), t("git.resolve.unresolved_hint"))
    if op.kind == "merge":
        message = (message or "").strip()
        if not message:
            raise GitError("empty_message", t("git.error.empty_message"), t("git.resolve.empty_message_hint"))
        result = git.run(["commit", "--cleanup=strip", "-F", "-"], stdin=message.encode("utf-8"))
        return ActionResult("continue", t("git.resolve.merge_done"), redacted_output(result))
    result = git.run(["-c", "core.editor=true", op.kind, "--continue"], check=False)
    out = redacted_output(result)
    if result.code != 0:
        if "conflict" in out.lower() and conflicts.unmerged(ctx, git):
            return ActionResult("continue", t("git.resolve.next_conflict"), out)
        if not conflicts.unmerged(ctx, git) and any(n in out.lower() for n in EMPTY_NEEDLES):
            # resolution kept the branch state: the commit would be empty, `--continue` does not make it — skip the step
            skipped = git.run(["-c", "core.editor=true", op.kind, "--skip"], check=False)
            out = (out + "\n" + redacted_output(skipped)).strip()
            if skipped.code != 0 and conflicts.unmerged(ctx, git):
                return ActionResult("continue", t("git.resolve.skipped_next_conflict"), out)
            if skipped.code != 0:
                raise classify(skipped)
            return ActionResult("continue", t("git.resolve.skipped", title=op.title), out)
        raise classify(result)
    return ActionResult("continue", t("git.resolve.continued", title=op.title), out)


def abort_operation(ctx: ProjectContext, op: operation.Operation | None,
                    git: GitRunner | None = None) -> ActionResult:
    """`<operation> --abort` — Git tries to restore the state before the operation."""
    git = git or GitRunner(ctx)
    if op is None:
        raise GitError("no_operation", t("git.resolve.no_operation"))
    result = git.run([op.kind, "--abort"])
    return ActionResult("abort", t("git.resolve.aborted", title=op.title), redacted_output(result))
