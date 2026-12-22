"""The operation in progress (merge / rebase / cherry-pick / revert) and descriptions of the conflict sides — all from
Git's actual state.

The sides contract: LEFT = stage 2 (`--ours`), RIGHT = stage 3 (`--theirs`). The meaning differs by operation: in a
merge the left is the current branch, in a rebase the branch being rebased ONTO (onto), and the right your change."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from agenticworkspace.git.runner import GitRunner
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

KINDS = ("rebase", "merge", "cherry-pick", "revert")          # rebase takes precedence
_HEADS = {"merge": "MERGE_HEAD", "cherry-pick": "CHERRY_PICK_HEAD", "revert": "REVERT_HEAD"}
_NAMES = {"merge": "Merge", "rebase": "Rebase", "cherry-pick": "Cherry-pick", "revert": "Revert"}
_MERGE_MSG = re.compile(r"^Merge (?:remote-tracking )?(?:branch|tag|commit) '([^']+)'")


@dataclass(frozen=True)
class Side:
    """One side of the operation in progress (e.g. the current branch, the incoming commit) with a name when reliably
    known."""
    title: str                     # e.g. "Current branch"
    name: str | None               # branch/tag name if reliably known
    sha: str | None
    subject: str | None = None

    @property
    def short(self) -> str:
        return (self.sha or "")[:7]

    @property
    def label(self) -> str:
        if self.name:
            return f"{self.title}: {self.name}"
        if self.sha:
            return f"{self.title}: commit {self.short}"
        return t("git.op.side_unknown", title=self.title)

    @property
    def detail(self) -> str:
        parts = []
        if self.sha:
            parts.append(self.short)
        if self.subject:
            parts.append(self.subject)
        if not self.name and not self.sha:
            parts.append(t("git.op.source_unknown"))
        return " · ".join(parts)


@dataclass(frozen=True)
class Operation:
    """The operation in progress (merge, rebase, cherry-pick, revert) with both sides and the branch it runs on."""
    kind: str                      # merge | rebase | cherry-pick | revert
    op_id: str                     # SHA MERGE_HEAD / REBASE_HEAD / CHERRY_PICK_HEAD / REVERT_HEAD
    left: Side
    right: Side
    branch: str | None             # the branch the operation runs on

    @property
    def title(self) -> str:
        return _NAMES[self.kind]

    @property
    def summary(self) -> str:
        return f"{self.title}: {self.left.label} ← {self.right.label}"

    @property
    def continue_label(self) -> str:
        return t("git.op.continue", kind=self.kind)


def _opt(git: GitRunner, args: list[str]) -> str | None:
    result = git.run(args, check=False)
    text = result.text().strip()
    return text if result.code == 0 and text else None


def _sha(git: GitRunner, ref: str) -> str | None:
    return _opt(git, ["rev-parse", "-q", "--verify", f"{ref}^{{commit}}"])


def _subject(git: GitRunner, sha: str | None) -> str | None:
    return _opt(git, ["log", "-1", "--format=%s", sha]) if sha else None


def _name_rev(git: GitRunner, sha: str | None) -> str | None:
    if not sha:
        return None
    name = _opt(git, ["name-rev", "--name-only", "--no-undefined", "--refs=refs/heads/*",
                      "--refs=refs/remotes/*", "--refs=refs/tags/*", sha])
    if not name or any(c in name for c in "~^"):
        return None
    return name.removeprefix("remotes/")


def git_dir(ctx: ProjectContext, git: GitRunner) -> Path | None:
    raw = _opt(git, ["rev-parse", "--absolute-git-dir"])
    return Path(ctx.env.to_win_path(raw)) if raw else None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def current_branch(git: GitRunner) -> str | None:
    return _opt(git, ["symbolic-ref", "-q", "--short", "HEAD"])


def detect(ctx: ProjectContext, git: GitRunner | None = None) -> Operation | None:
    """The operation in progress from the state in the `.git` folder (MERGE_HEAD, rebase-merge …); None without an
    operation or repository."""
    if ctx.git_root is None:
        return None
    git = git or GitRunner(ctx)
    gd = git_dir(ctx, git)
    if gd is None:
        return None
    head = _sha(git, "HEAD")
    if (gd / "rebase-merge").is_dir() or (gd / "rebase-apply").is_dir():
        d = gd / ("rebase-merge" if (gd / "rebase-merge").is_dir() else "rebase-apply")
        head_name = (_read(d / "head-name") or "").removeprefix("refs/heads/") or None
        onto = _read(d / "onto")
        onto_sha = _sha(git, onto) if onto else head
        applying = _sha(git, "REBASE_HEAD")
        left = Side(t("git.op.onto"), _name_rev(git, onto_sha), onto_sha, _subject(git, onto_sha))
        right = Side(t("git.op.applying"), head_name if applying is None else None, applying,
                     _subject(git, applying))
        if applying and head_name:
            right = Side(t("git.op.applying"), head_name, applying, _subject(git, applying))
        return Operation("rebase", applying or onto_sha or "rebase", left, right, head_name)
    for kind in ("merge", "cherry-pick", "revert"):
        other = _sha(git, _HEADS[kind])
        if other is None:
            continue
        branch = current_branch(git)
        left = Side(t("git.op.current_branch" if branch else "git.op.current_commit"), branch, head,
                    _subject(git, head))
        if kind == "merge":
            msg = (_read(gd / "MERGE_MSG") or "").splitlines()
            found = _MERGE_MSG.match(msg[0]) if msg else None
            name = found.group(1) if found else _name_rev(git, other)
            right = Side(t("git.op.changes_from"), name, other, _subject(git, other))
        else:
            right = Side(t("git.op.changes_from_commit") if kind == "cherry-pick" else t("git.op.reverting_commit"),
                         None, other, _subject(git, other))
        return Operation(kind, other, left, right, branch)
    return None
