"""Merge preview: what `git merge <ref>` would do, without any change to the repository.

`git merge-tree --write-tree` (Git ≥ 2.38) writes only unreachable objects; it does not change refs, the index or the
working tree and leaves no `MERGE_HEAD`. The preview never prevents a merge: on an unexpected error it returns
`unavailable` with a reason.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from agenticworkspace.git.branches import dirty_files, has_commits, probe
from agenticworkspace.git.errors import GitError, classify_text, ensure_ran
from agenticworkspace.git.runner import GitRunner, for_project
from agenticworkspace.git.status import get_status
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

_OID = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_OLD_GIT = "git.preview.old_git"


@dataclass(frozen=True)
class MergePreview:
    """Outcome of a merge preview: up to date, fast-forward, clean, conflicts or unavailable (with a reason)."""
    kind: str                        # "up_to_date" | "fast_forward" | "clean" | "conflicts" | "unavailable"
    ref: str                         # what is being merged (e.g. "feature", "origin/x")
    into: str                        # current branch
    commits: int = 0                 # commits the merge brings (HEAD..ref)
    conflicts: tuple[str, ...] = ()  # conflicted files
    blocked: tuple[str, ...] = ()    # local changes in files the merge changes
    reason: str = ""                 # for "unavailable"


def _names(text: str) -> list[str]:
    return list(dict.fromkeys(line for line in text.splitlines() if line))


def merge_preview(ctx: ProjectContext, ref: str, git: GitRunner | None = None) -> MergePreview:
    """Preview of merging `ref` into the current branch with `merge-tree --write-tree`; does not change refs, the index
    or the working tree. It also reports local changes that would stop the merge."""
    git = for_project(ctx, git)
    if not has_commits(git):
        raise GitError("no_commits", t("git.error.no_commits"), t("git.error.first_commit_hint"))
    st = get_status(ctx, git)
    if st.detached or not st.branch:
        raise GitError("detached", t("git.error.detached"), t("git.error.detached_merge_hint"))
    ref = (ref or "").strip()
    if not ref or ref.startswith("-") or not probe(git, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]):
        raise GitError("bad_rev", t("git.error.bad_rev", ref=ref))
    if ref == st.branch:
        raise GitError("same_branch", t("git.preview.same_branch"), t("git.preview.same_branch_hint"))
    into = st.branch
    commits = int(git.run(["rev-list", "--count", f"HEAD..{ref}"]).text().strip() or 0)
    if ensure_ran(git.run(["merge-base", "--is-ancestor", ref, "HEAD"], check=False)).code == 0:
        return MergePreview("up_to_date", ref, into)
    if ensure_ran(git.run(["merge-base", "--is-ancestor", "HEAD", ref], check=False)).code == 0:
        kind, target, conflicts = "fast_forward", ref, ()
    else:
        result = git.run(["merge-tree", "--write-tree", "--name-only", "--no-messages", "HEAD", ref], check=False)
        lines = result.text().splitlines()
        first = lines[0].strip() if lines else ""
        err = result.stderr.decode("utf-8", "replace")
        if result.code in (0, 1) and _OID.fullmatch(first):
            kind = "clean" if result.code == 0 else "conflicts"
            target, conflicts = first, tuple(_names("\n".join(lines[1:])))
        elif result.code == 129 or "unknown option" in err:
            return MergePreview("unavailable", ref, into, commits, reason=t(_OLD_GIT))
        else:
            exc = classify_text(err, result.code)
            if exc.kind == "unrelated":         # a real merge refuses too — not "preview not available"
                raise exc
            return MergePreview("unavailable", ref, into, commits, reason=exc.message)
    # --no-renames: rename = delete old + new name; a local change of the old name blocks the merge too
    changed = _names(git.run(["diff", "--name-only", "--no-renames", "HEAD", target]).text())
    local = set(dirty_files(ctx, git)) | {c.path for c in st.untracked}
    blocked = tuple(p for p in changed if p in local)
    return MergePreview(kind, ref, into, commits, conflicts, blocked)
