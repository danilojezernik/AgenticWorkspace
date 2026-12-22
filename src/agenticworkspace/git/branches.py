"""Branches, upstream, ahead/behind, commit history and remotes (read only + create/switch a branch)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agenticworkspace.git.errors import GitError, classify, ensure_ran
from agenticworkspace.git.runner import GitRunner, for_project
from agenticworkspace.git.status import get_status
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

_SEP = "\x1f"


@dataclass(frozen=True)
class Branch:
    """A local or remote branch: upstream and the difference to it, time of the last commit, folder of another
    worktree."""
    name: str                   # local: `main`; remote: `origin/main`
    is_remote: bool
    current: bool
    sha: str
    upstream: str | None = None
    ahead: int = 0
    behind: int = 0
    date: int = 0               # time of the last commit (unix); the branch menu picks recent branches by it
    worktree: str | None = None  # local branch checked out in another worktree folder: Windows path of that folder


@dataclass(frozen=True)
class Commit:
    """A row of the current branch's history (`commit_log`)."""
    sha: str
    short: str
    author: str
    date: str                   # ISO 8601
    subject: str


@dataclass(frozen=True)
class CommitFile:
    status: str                 # A M D R C T
    path: str
    orig_path: str | None = None


def probe(git: GitRunner, args: list[str]) -> bool:
    """A yes/no command (exists? valid?): code 0 = yes, another code = no. Git not reachable, not started or not
    responding → GitError with that reason, not "no" (else the user would see "name not valid", "branch does not exist"
    or "repository has no commits yet")."""
    return ensure_ran(git.run(args, check=False)).code == 0


def has_commits(git: GitRunner) -> bool:
    return probe(git, ["rev-parse", "--verify", "-q", "HEAD"])


def validate_branch_name(git: GitRunner, name: str) -> str:
    """A branch name must be valid for Git; it must not start with `-` (it does not become a command option). `@{` is
    refused upfront: `check-ref-format --branch` expands `@{-1}` to the previous branch's name and accepts it."""
    name = (name or "").strip()
    if (not name or name.startswith("-") or "@{" in name
            or not probe(git, ["check-ref-format", "--branch", name])):
        raise GitError("bad_branch", t("git.branch.bad_name"), t("git.branch.bad_name_hint"))
    return name


def _track(text: str) -> tuple[int, int]:
    ahead = re.search(r"ahead (\d+)", text)
    behind = re.search(r"behind (\d+)", text)
    return int(ahead.group(1)) if ahead else 0, int(behind.group(1)) if behind else 0


_WSL_LEGACY = re.compile(r"^\\\\wsl\$\\", re.IGNORECASE)


def _same_dir(a: str, b: str) -> bool:
    """Same folder: `\\\\wsl$\\<distro>` (old prefix, e.g. a project opened with it) is the same as
    `\\\\wsl.localhost\\…` (`WslEnv.to_win_path`)."""
    def norm(path: str) -> str:
        return os.path.normcase(os.path.normpath(_WSL_LEGACY.sub(lambda _: "\\\\wsl.localhost\\", path)))
    return norm(a) == norm(b)


def _may_have_worktrees(root: str) -> bool:
    """Git records other folders in `.git/worktrees`: without it no extra command is needed on every branch refresh (WSL
    is slow). `.git` as a file (a worktree folder, a submodule) → yes."""
    dot = Path(root) / ".git"
    return not dot.is_dir() or (dot / "worktrees").is_dir()


def worktree_branches(ctx: ProjectContext, git: GitRunner | None = None) -> dict[str, str]:
    """Local branches checked out in **other** folders of the same repository (git worktree): branch → Windows path of
    the folder. Also a folder that no longer exists but Git has not forgotten yet (`worktree prune`): until then Git
    counts the branch as taken."""
    git = for_project(ctx, git)
    if not _may_have_worktrees(git.root):
        return {}
    try:
        out = git.run(["worktree", "list", "--porcelain", "-z"]).stdout.decode("utf-8", "replace")
        records, sep = out.split("\0\0"), "\0"
    except GitError:
        # `-z` only since Git 2.36 (WSL Ubuntu 22.04 has 2.34): output by lines; without it the branch list stays
        try:
            out = git.run(["worktree", "list", "--porcelain"]).text()
        except GitError:
            return {}
        records, sep = out.replace("\r\n", "\n").split("\n\n"), "\n"
    result: dict[str, str] = {}
    for record in records:
        fields = dict(f.split(" ", 1) for f in record.strip(sep).split(sep) if " " in f)
        path, ref = fields.get("worktree"), fields.get("branch", "")
        if not path or not ref.startswith("refs/heads/"):
            continue
        win = ctx.env.to_win_path(path)
        if not _same_dir(win, git.root):
            result[ref.removeprefix("refs/heads/")] = win
    return result


def list_branches(ctx: ProjectContext, git: GitRunner | None = None) -> list[Branch]:
    """Local and remote branches (`for-each-ref`, without `<remote>/HEAD`): local first, the current one on top."""
    git = for_project(ctx, git)
    elsewhere = worktree_branches(ctx, git)
    fmt = _SEP.join(["%(HEAD)", "%(refname)", "%(refname:short)", "%(objectname:short)", "%(upstream:short)",
                     "%(upstream:track,nobracket)", "%(committerdate:unix)"])
    out = git.run(["for-each-ref", f"--format={fmt}", "refs/heads", "refs/remotes"]).text()
    result: list[Branch] = []
    for line in out.splitlines():
        parts = line.split(_SEP)
        if len(parts) < 6:
            continue
        head, ref, short, sha, upstream, track = parts[:6]
        remote = ref.startswith("refs/remotes/")
        if remote and ref.endswith("/HEAD"):
            continue
        ahead, behind = _track(track)
        stamp = parts[6].strip() if len(parts) > 6 else ""
        result.append(Branch(short, remote, head == "*", sha, upstream or None, ahead, behind,
                             int(stamp) if stamp.isdigit() else 0, None if remote else elsewhere.get(short)))
    result.sort(key=lambda b: (b.is_remote, not b.current, b.name.lower()))
    return result


def _verify_rev(git: GitRunner, rev: str | None) -> str:
    """An existing commit (branch, tag, id); a leading `-` is refused before it reaches the command."""
    rev = (rev or "").strip()
    if not rev or rev.startswith("-") or not probe(git, ["rev-parse", "--verify", "-q", f"{rev}^{{commit}}"]):
        raise GitError("bad_rev", t("git.branch.bad_rev", rev=rev))
    return rev


def local_exists(git: GitRunner, name: str) -> bool:
    """Whether the local branch `name` exists (`refs/heads/<name>`)."""
    return probe(git, ["show-ref", "--verify", "-q", f"refs/heads/{name}"])


def require_new(git: GitRunner, name: str) -> None:
    """GitError("branch_exists") if a local branch with this name already exists."""
    if local_exists(git, name):
        raise GitError("branch_exists", t("git.branch.exists", name=name), t("git.branch.exists_hint"))


def create_branch(ctx: ProjectContext, name: str, start: str | None = None, switch: bool = True,
                  git: GitRunner | None = None) -> str:
    """Creates a branch from `start` (default HEAD) and checks it out with `switch`. Changes in the working tree stay.
    Git itself sets a remote start point (`origin/x`) as the upstream."""
    git = for_project(ctx, git)
    name = validate_branch_name(git, name)
    base = [] if start is None else [_verify_rev(git, start)]
    require_new(git, name)
    git.run(["switch", "-c", name, *base] if switch else ["branch", name, *base])
    return name


def rename_branch(ctx: ProjectContext, old: str, new: str, git: GitRunner | None = None) -> str:
    """Renames a local branch (the branch on the remote stays)."""
    git = for_project(ctx, git)
    old = (old or "").strip()
    if not old or old.startswith("-") or not local_exists(git, old):
        raise GitError("bad_branch", t("git.branch.no_local", name=old))
    new = validate_branch_name(git, new)
    require_new(git, new)
    git.run(["branch", "-m", old, new])
    return new


def lost_commits(ctx: ProjectContext, name: str, git: GitRunner | None = None) -> int:
    """Number of commits reachable only from this branch (they are lost when it is deleted)."""
    git = for_project(ctx, git)
    ref = f"refs/heads/{(name or '').strip()}"
    out = git.run(["rev-list", "--count", ref, "--not", f"--exclude={ref}", "--all"]).text().strip()
    return int(out or 0)


def delete_branch(ctx: ProjectContext, name: str, *, force: bool = False, git: GitRunner | None = None) -> str:
    """`git branch -d` (or `-D` with `force`). An unmerged branch without `force` → GitError("unmerged") with the number
    of commits that would be lost. The current branch cannot be deleted."""
    git = for_project(ctx, git)
    name = (name or "").strip()
    if not name or name.startswith("-") or not local_exists(git, name):
        raise GitError("bad_branch", t("git.branch.no_local", name=name))
    if get_status(ctx, git).branch == name:
        raise GitError("current_branch", t("git.branch.delete_current"), t("git.branch.delete_current_hint"))
    result = git.run(["branch", "-D" if force else "-d", name], check=False)
    if result.code != 0:
        text = result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")
        if "not fully merged" in text:
            n = lost_commits(ctx, name, git)
            if n == 0:          # `-d` looks only at HEAD and upstream; the commits are still on other branches
                # `-d` compares with the branch's upstream or (without one) with HEAD, so the text names no branch
                raise GitError("unmerged", t("git.branch.unmerged_safe", name=name),
                               t("git.branch.unmerged_safe_hint"))
            raise GitError("unmerged", t("git.branch.unmerged", name=name, n=n), t("git.branch.unmerged_hint"))
        raise classify(result)
    return name


def list_tags(ctx: ProjectContext, git: GitRunner | None = None) -> list[str]:
    git = for_project(ctx, git)
    out = git.run(["for-each-ref", "--sort=-creatordate", "--format=%(refname:short)", "refs/tags"]).text()
    return [tag for tag in out.splitlines() if tag]


def dirty_files(ctx: ProjectContext, git: GitRunner | None = None) -> list[str]:
    """Tracked files with local changes (staged/unstaged/conflict); untracked ones do not block a switch."""
    st = get_status(ctx, git)
    seen: dict[str, None] = {}
    for c in [*st.conflicts, *st.staged, *st.unstaged]:
        seen[c.path] = None
    return list(seen)


def _dirty_guard(ctx: ProjectContext, git: GitRunner) -> None:
    files = dirty_files(ctx, git)
    if files:
        shown = ", ".join(files[:5]) + (" " + t("git.branch.more", n=len(files) - 5) if len(files) > 5 else "")
        raise GitError("dirty", t("git.branch.dirty", count=len(files), files=shown), t("git.branch.dirty_hint"),
                       detail="\n".join(files))


def switch_branch(ctx: ProjectContext, name: str, *, confirmed: bool = False,
                  git: GitRunner | None = None) -> str:
    """Safe switch: with local changes and without `confirmed` it raises GitError("dirty") with a warning. Never `-f`.
    Git itself refuses a switch that would overwrite changes. A remote branch (`origin/x`) creates a tracking local one;
    if a local `x` already exists, it switches to it."""
    git = for_project(ctx, git)
    name = (name or "").strip()
    if not name or name.startswith("-"):
        raise GitError("bad_branch", t("git.branch.bad_name"))
    if not confirmed:
        _dirty_guard(ctx, git)
    remote_ref = probe(git, ["show-ref", "--verify", "-q", f"refs/remotes/{name}"])
    if remote_ref and not local_exists(git, name):
        local = name.partition("/")[2]
        if local_exists(git, local):
            git.run(["switch", local])
        else:
            git.run(["switch", "--track", name])
        return local
    git.run(["switch", name])
    return name


def checkout_revision(ctx: ProjectContext, rev: str, *, confirmed: bool = False,
                      git: GitRunner | None = None) -> str:
    """Switch to a tag or a commit (detached HEAD); the same warning on local changes as for a branch switch. Returns
    the short id."""
    git = for_project(ctx, git)
    rev = _verify_rev(git, rev)
    if not confirmed:
        _dirty_guard(ctx, git)
    git.run(["switch", "--detach", rev])
    return git.run(["rev-parse", "--short=7", "HEAD"]).text().strip()


def commit_log(ctx: ProjectContext, limit: int = 50, skip: int = 0, git: GitRunner | None = None) -> list[Commit]:
    """Up to `limit` commits of the current branch from `skip` on; before the first commit an empty list."""
    git = for_project(ctx, git)
    if not has_commits(git):
        return []
    fmt = _SEP.join(["%H", "%h", "%an", "%aI", "%s"])
    out = git.run(["log", f"--format={fmt}", f"--max-count={int(limit)}", f"--skip={int(skip)}"]).text()
    commits = []
    for line in out.splitlines():
        p = line.split(_SEP)
        if len(p) == 5:
            commits.append(Commit(*p))
    return commits


def commit_files(ctx: ProjectContext, sha: str, git: GitRunner | None = None) -> list[CommitFile]:
    """Changed files of commit `sha` (`show --name-status -z -M`); renames with the old name."""
    git = for_project(ctx, git)
    if not re.fullmatch(r"[0-9a-fA-F]{4,64}", sha or ""):
        raise GitError("bad_commit", t("git.error.bad_commit"))
    out = git.run(["show", "--name-status", "--format=", "-z", "-M", "--no-ext-diff", sha]).stdout
    tokens = out.decode("utf-8", errors="replace").split("\0")
    files: list[CommitFile] = []
    i = 0
    while i < len(tokens) and tokens[i]:
        status = tokens[i]
        if status[0] in "RC" and i + 2 < len(tokens):
            files.append(CommitFile(status[0], tokens[i + 2], tokens[i + 1]))
            i += 3
        elif i + 1 < len(tokens):
            files.append(CommitFile(status[0], tokens[i + 1]))
            i += 2
        else:
            break
    return files


def remotes(ctx: ProjectContext, git: GitRunner | None = None) -> dict[str, str]:
    """Remotes with a fetch URL: `{name: url}`."""
    git = for_project(ctx, git)
    out = git.run(["remote", "-v"]).text()
    result: dict[str, str] = {}
    for line in out.splitlines():
        m = re.match(r"(\S+)\s+(\S+)\s+\(fetch\)", line)
        if m:
            result[m.group(1)] = m.group(2)
    return result


def last_fetch(ctx: ProjectContext, git: GitRunner | None = None) -> datetime | None:
    """Time of the last fetch/pull (from `FETCH_HEAD`); `None` if there was none yet. Read only."""
    git = for_project(ctx, git)
    gitdir = git.run(["rev-parse", "--absolute-git-dir"], check=False).text().strip()
    if not gitdir:
        return None
    try:
        path = Path(git.ctx.env.to_win_path(gitdir)) / "FETCH_HEAD"
        return datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None
