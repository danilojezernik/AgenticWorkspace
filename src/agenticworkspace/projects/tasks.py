"""Parallel tasks: a new branch in a separate folder (git worktree) of the main project. A task's sessions (agent,
terminal) are sessions of the main project with the task folder as `cwd` (a tab in the center); the panels stay on
the main folder.

The task folder is outside the repository (`<parent>\\<repo>.tasks\\<name>`), so the main project does not see it
(tree, search, status, tests). The link to the main project is kept in the `ParallelTask` table. Git runs through
the main project's `GitRunner` (no shell); paths go to Git in the project environment's form (WSL), to Python in
Windows form."""
from __future__ import annotations

import contextlib
import filecmp
import logging
import re
import shutil
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from sqlmodel import Session, select

from agenticworkspace import db
from agenticworkspace.git import branches
from agenticworkspace.git.errors import GitError, ensure_ran
from agenticworkspace.git.runner import GitRunner
from agenticworkspace.git.status import get_status
from agenticworkspace.i18n import t
from agenticworkspace.models import ParallelTask
from agenticworkspace.projects import fileops, service
from agenticworkspace.projects.service import ProjectContext

_log = logging.getLogger(__name__)
INCLUDE_FILE = ".worktreeinclude"        # the same convention as Claude Code: .gitignore syntax, only ignored files
_UNSAFE = re.compile(r'[\\/<>:"|?*\x00-\x1f]')


class TaskError(ValueError):
    """An error for the user (text in the interface language, stays in the dialog)."""


def _git_root(ctx: ProjectContext) -> Path:
    if ctx.git_root is None:
        raise TaskError(t("task.error.no_repo"))
    return ctx.git_root


def folder_for(ctx: ProjectContext, branch: str) -> Path:
    """The task folder next to the repository (no disk read). The folder name is the branch with characters Windows
    does not allow, and `/`, replaced by `-`."""
    root = _git_root(ctx)
    name = _UNSAFE.sub("-", branch.strip()).strip(" .")
    problem = fileops.validate_name(name)
    if problem:
        raise TaskError(t("task.error.bad_name", name=branch, problem=problem))
    return root.parent / f"{root.name}.tasks" / name


def include_candidates(ctx: ProjectContext, git: GitRunner | None = None, include: Path | None = None) -> list[str]:
    """Files from `.worktreeinclude` (relative, with `/`) that are untracked **and** ignored by Git. `include`: the
    pattern file, if it is not the one in the root of `ctx` (a task folder uses the main folder's file)."""
    root = _git_root(ctx)
    include = include or root / INCLUDE_FILE
    if not include.is_file():
        return []
    git = git or GitRunner(ctx)
    listed = git.run(["ls-files", "-z", "--others", "--ignored",
                      f"--exclude-from={ctx.env.to_env_path(str(include))}"]).stdout
    paths = [p for p in listed.decode("utf-8", "replace").split("\0") if p]
    if not paths:
        return []
    checked = git.run(["check-ignore", "-z", "--stdin"], stdin="\0".join(paths).encode() + b"\0", check=False)
    if checked.code not in (0, 1):                  # 1 = none is ignored
        raise GitError("failed", t("task.error.include_check"),
                       detail=checked.error_text().strip())
    return sorted(p for p in checked.stdout.decode("utf-8", "replace").split("\0") if p)


def get_task(task_id: int) -> ParallelTask | None:
    with Session(db.init()) as session:
        return session.get(ParallelTask, task_id)


def tasks_of(parent_id: int) -> list[ParallelTask]:
    """Tasks of the main project in creation order."""
    with Session(db.init()) as session:
        stmt = select(ParallelTask).where(ParallelTask.parent_id == parent_id).order_by(ParallelTask.created_at)
        return list(session.exec(stmt).all())


def rename_branch(parent_id: int, old: str, new: str) -> int:
    """After a branch rename (branch menu): the project's tasks with this branch or base get the new name. The task
    folder stays. Returns the number of changed tasks."""
    changed = 0
    with Session(db.init()) as session:
        for row in session.exec(select(ParallelTask).where(ParallelTask.parent_id == parent_id)).all():
            if old not in (row.branch, row.base):
                continue
            row.branch = new if row.branch == old else row.branch
            row.base = new if row.base == old else row.base
            session.add(row)
            changed += 1
        session.commit()
    return changed


def task_cwd(ctx: ProjectContext, task: ParallelTask) -> Path:
    """The folder a task's sessions run in: the task folder and, inside it, the subfolder where the project is in
    the repository."""
    root = ctx.git_root
    sub = ctx.root.relative_to(root) if root is not None and ctx.root.is_relative_to(root) else Path()
    return Path(task.folder) / sub


def _check_folder(folder: Path) -> None:
    try:
        if folder.is_file():
            raise TaskError(t("task.error.is_file", folder=folder))
        if folder.is_dir() and any(folder.iterdir()):
            raise TaskError(t("task.error.folder_not_empty", folder=folder))
    except OSError as exc:
        raise TaskError(t("task.error.folder_check", folder=folder, error=exc.strerror or exc)) from exc


def _copy(src_root: Path, dst_root: Path, rels: list[str]) -> list[str]:
    warnings: list[str] = []
    for rel in rels:
        try:
            dst = dst_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_root / rel, dst)
        except OSError as exc:
            warnings.append(t("task.copy_failed", file=rel, error=exc.strerror or exc))
    return warnings


def create_task(ctx: ProjectContext, branch: str, base: str, agent_id: str = "") -> tuple[ParallelTask, list[str]]:
    """New branch `branch` from local branch `base` in the task folder, copies from `.worktreeinclude` and the task
    record (not a project: a task's sessions are sessions of the main project). Returns the task and warnings (failed
    copies). An error before `worktree add` creates nothing; an error after it cleans up the folder and the branch."""
    root = _git_root(ctx)
    git = GitRunner(ctx)
    branch = branches.validate_branch_name(git, branch)
    branches.require_new(git, branch)
    base = (base or "").strip()
    if not base or base.startswith("-") or not branches.local_exists(git, base):
        raise GitError("bad_branch", t("task.error.no_base", base=base), t("task.error.no_base_hint"))
    folder = folder_for(ctx, branch)
    _check_folder(folder)
    candidates = include_candidates(ctx, git)
    # full name: a tag with the same name would win over the branch (refs/tags before refs/heads)
    git.run(["worktree", "add", "-b", branch, ctx.env.to_env_path(str(folder)), f"refs/heads/{base}"])
    try:
        warnings = _copy(root, folder, candidates)
        row = ParallelTask(parent_id=ctx.id, branch=branch, base=base, folder=str(folder), agent_id=agent_id)
        with Session(db.init()) as session:
            session.add(row)
            session.commit()
            session.refresh(row)
    except Exception:
        git.run(["worktree", "remove", "--force", ctx.env.to_env_path(str(folder))], check=False)
        git.run(["branch", "-D", branch], check=False)
        raise
    return row, warnings


# --- state and cleanup -----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class TaskState:
    """The task's state before closing: whether the branch is merged, uncommitted work, commits that would be lost."""
    merged: bool                    # the branch is fully in the base (deleting loses no commits)
    dirty: tuple[str, ...]          # uncommitted changes in the task folder (tracked, untracked; not ignored)
    lost: int                       # commits reachable only from the task branch
    missing: bool                   # the task folder is gone
    head: str | None = None         # the main folder's current branch, read now (None = detached HEAD)
    changed_copies: tuple[str, ...] = ()    # .worktreeinclude copies unlike the main folder's (or missing there)
    detached: int = 0               # commits on the task folder's detached HEAD that are on no branch/tag/remote


def _task(task_id: int) -> ParallelTask:
    task = get_task(task_id)
    if task is None:
        raise TaskError(t("task.gone"))
    return task


def _folder(parent: ProjectContext, task: ParallelTask) -> Path:
    """The task's worktree folder as Git knows it (otherwise the recorded one)."""
    known = branches.worktree_branches(parent).get(task.branch)
    return Path(known) if known else Path(task.folder)


def _only_on(git: GitRunner, branch: str) -> int:
    """Commits reachable only from the branch (not from other branches, tags, remotes). `branches.lost_commits` also
    counts the HEAD of every worktree (`--all`) — the task folder's HEAD points exactly at this branch, so the loss
    would always be 0."""
    out = git.run(["rev-list", "--count", f"refs/heads/{branch}", "--not", f"--exclude={branch}", "--branches",
                   "--tags", "--remotes"]).text().strip()
    return int(out or 0)


def _changed_copies(parent: ProjectContext, inside: ProjectContext, since: float) -> tuple[str, ...]:
    """Ignored files from `.worktreeinclude` (of the main folder) in the task folder that are missing in the main folder
    or were changed after `since` (task creation, epoch) and differ: `worktree remove` deletes them without asking (Git
    does not protect ignored files). A copy keeps the original's time (copy2): one older than the task is unchanged,
    even when only the original changed meanwhile. A copy that cannot be read cannot be judged → changed. Limitation:
    editing that keeps an old file time (`touch -r`, restoring from a backup) goes unnoticed."""
    root, folder = _git_root(parent), _git_root(inside)
    changed = []
    for rel in include_candidates(inside, include=root / INCLUDE_FILE):
        copy, main = folder / rel, root / rel
        try:
            lost = not main.is_file() or (copy.stat().st_mtime > since and not filecmp.cmp(copy, main))
        except OSError:
            lost = True
        if lost:                                                # without the original the copy is the only one
            changed.append(rel)
    return tuple(changed)


def _created(folder: Path, created_at: datetime) -> float:
    """Creation of the task folder by its file system's clock (`worktree add` writes the worktree's `.git`; in WSL the
    VM clock may lag behind Windows), otherwise the database record."""
    try:
        return (folder / ".git").stat().st_mtime
    except OSError:
        return _epoch(created_at)


def _head_branch(git: GitRunner) -> str | None:
    """The main folder's branch; detached HEAD → None. Another Git error → GitError (`operation.current_branch` would
    return None, and the dialog would claim the main folder is not on the base)."""
    res = ensure_ran(git.run(["symbolic-ref", "-q", "--short", "HEAD"], check=False))
    if res.code == 0:
        return res.text().strip() or None
    if res.code == 1:
        return None
    raise GitError("failed", t("task.error.head_unreadable"), detail=res.error_text().strip())


def _epoch(when: datetime) -> float:
    """Time from the database (SQLite returns it without a zone, it is stored in UTC) as epoch."""
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def _detached_only(git: GitRunner) -> int:
    """Commits on a detached HEAD (task folder) that are on no branch, tag or remote; HEAD on a branch → 0."""
    if branches.probe(git, ["symbolic-ref", "-q", "HEAD"]):
        return 0
    out = git.run(["rev-list", "--count", "HEAD", "--not", "--branches", "--tags", "--remotes"]).text().strip()
    return int(out or 0)


def task_state(task_id: int) -> TaskState:
    """Reads the state of task `task_id` from the main repository and the task folder (for the "Close task" dialog)."""
    task = _task(task_id)
    parent = service.context(task.parent_id)
    git = GitRunner(parent)
    folder = Path(task.folder)
    missing = not folder.is_dir()
    exists = branches.local_exists(git, task.branch)
    merged = exists and branches.probe(git, ["merge-base", "--is-ancestor", f"refs/heads/{task.branch}",
                                             f"refs/heads/{task.base}"])
    lost = _only_on(git, task.branch) if exists else 0
    dirty: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    detached = 0
    if not missing:
        inside = replace(parent, root=folder, git_root=folder)            # Git in the task folder
        st = get_status(inside)
        dirty = tuple(sorted({f.path for f in (*st.conflicts, *st.staged, *st.unstaged, *st.untracked)}))
        # warnings only: an error there must not break the "Close task" dialog or a delete with `force`
        try:
            changed = _changed_copies(parent, inside, _created(folder, task.created_at) - 2)    # 2 s: FS granularity
        except (GitError, OSError):
            _log.warning("Could not compare the %s copies of task %s", INCLUDE_FILE, task_id, exc_info=True)
        try:
            detached = _detached_only(GitRunner(inside))
        except GitError:
            _log.warning("Could not check HEAD in the folder of task %s", task_id, exc_info=True)
    return TaskState(merged, dirty, lost, missing, _head_branch(git), changed, detached)


def _forget_row(task_id: int) -> None:
    with Session(db.init()) as session:
        row = session.get(ParallelTask, task_id)
        if row is not None:
            session.delete(row)
            session.commit()


def _drop_missing(git: GitRunner, parent: ProjectContext, folder: Path) -> None:
    """Git forgets a worktree whose folder is gone — only this one (`worktree prune` would also forget all others whose
    folder is unreachable right now, e.g. on a disconnected drive). Git no longer knows it → nothing."""
    with contextlib.suppress(GitError):
        git.run(["worktree", "remove", parent.env.to_env_path(str(folder))])


def remove_task(task_id: int, *, force: bool = False) -> None:
    """Cleans up a task: the folder (`worktree remove`; a missing one is only forgotten), then the branch and the
    record. Without `force` only a merged and clean task; unmerged or dirty → `TaskError`, nothing changes. A failed
    folder removal (e.g. a locked file) → `GitError`, the branch and the record stay."""
    task = _task(task_id)
    st = task_state(task_id)
    if not force and not st.merged:
        raise TaskError(t("task.error.not_merged", branch=task.branch, base=task.base, lost=st.lost))
    if not force and st.dirty:
        raise TaskError(t("task.error.dirty", n=len(st.dirty)))
    if not force and st.detached:
        raise TaskError(t("task.error.detached", n=st.detached))
    parent = service.context(task.parent_id)
    git = GitRunner(parent)
    folder = _folder(parent, task)
    if st.missing:
        _drop_missing(git, parent, folder)
    else:
        git.run(["worktree", "remove", *(["--force"] if force else []), parent.env.to_env_path(str(folder))])
    if branches.local_exists(git, task.branch):
        git.run(["branch", "-D", task.branch])       # merged state was checked above or confirmed (`force`)
    with contextlib.suppress(OSError):              # the empty `<repo>.tasks` folder after the last task
        folder.parent.rmdir()
    _forget_row(task_id)


def forget_task(task_id: int) -> None:
    """A task whose folder is gone: Git forgets it (only this worktree), the record disappears, **the branch stays**."""
    task = _task(task_id)
    if Path(task.folder).is_dir():
        raise TaskError(t("task.error.folder_exists"))
    parent = service.context(task.parent_id)
    _drop_missing(GitRunner(parent), parent, _folder(parent, task))
    _forget_row(task_id)
