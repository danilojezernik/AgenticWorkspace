"""Commit of only the chosen changes (like "Commit" in JetBrains IDEs), without losing other staged/unstaged changes.

The choice is a list of `CommitPick`: each chosen row of the panel gives the path and the **source** of the content:

- `index`    — content from the stage (staged row); for a partly staged file ONLY the staged part goes into the commit;
- `worktree` — content from the working tree (unstaged/untracked row); it also includes any staged part.

Procedure (Git itself, no shell):

1. If exactly the whole stage and nothing from the working tree is chosen → a plain `git commit` (the index stays as
is). 2. Otherwise a temporary index (`GIT_INDEX_FILE`): `read-tree HEAD` → copies the chosen staged entries from the
real index → adds the chosen working-tree paths with `add -A` → `git commit` with the temporary index (hooks run as
usual). After success the real index is updated ONLY for the working-tree paths (so the commit does not show as a
reverse staged change); other staged entries stay staged, unstaged changes stay in the working tree.

Before the commit it checks that the staged content of the chosen paths has not changed since display (`index_sha`)."""
from __future__ import annotations

import contextlib
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from agenticworkspace.git import branches, operation
from agenticworkspace.git.actions import ActionResult
from agenticworkspace.git.errors import GitError, bad_name
from agenticworkspace.git.runner import GitRunner, for_project, nul_paths
from agenticworkspace.git.status import RepoStatus, get_status
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects.service import ProjectContext

SOURCES = ("index", "worktree")
# names with * or [ are not patterns — ONLY for our path commands; `git commit` does not get it, hooks would inherit it
# (a pre-commit with `git diff --cached -- '*.py'` would otherwise silently find nothing)
_LITERAL = {"GIT_LITERAL_PATHSPECS": "1"}
COMMIT_TIMEOUT_S = 600                              # hooks (tests, lint) can run longer than the default 60 s


@dataclass(frozen=True)
class CommitPick:
    """A chosen change for the commit: `index` = staged content, `worktree` = the file from the working tree."""
    path: str
    source: str                     # index | worktree
    orig_path: str | None = None    # on a rename: the old name goes into the commit together with the new one
    index_sha: str = ""             # with `index`: id of the content in the index when shown (empty = do not check)


@dataclass(frozen=True)
class CommitPlan:
    """What the commit will include — for the summary in the panel, before the user presses "Commit"."""
    paths: tuple[str, ...]          # paths in the commit (without duplicates, alphabetical)
    from_index: int
    from_worktree: int
    notes: tuple[str, ...]          # explanations for partly staged files
    plain: bool                     # True = a plain `git commit` of the whole stage


def message_text(title: str, body: str = "") -> str:
    """Subject and optional description in one message (a blank line between, as Git expects)."""
    title = " ".join((title or "").split())
    body = (body or "").strip("\n")
    return f"{title}\n\n{body.rstrip()}" if body.strip() else title


def plan(status: RepoStatus, picks: list[CommitPick]) -> CommitPlan:
    """CommitPlan from the status and the choice: paths, the count of each source, notes for partly staged files and
    whether the choice equals the staging area (then a plain `git commit` is enough)."""
    worktree = {p.path for p in picks if p.source == "worktree"}
    index = {p.path for p in picks if p.source == "index"} - worktree
    staged = {c.path for c in status.staged}
    partial = staged & {c.path for c in status.unstaged}
    notes = []
    for path in sorted(partial):
        if path in index:
            notes.append(t("git.commit.note_staged_part", path=path))
        elif path in worktree:
            notes.append(t("git.commit.note_whole_file", path=path))
    plain = bool(index) and index == staged and not worktree
    return CommitPlan(tuple(sorted(index | worktree)), len(index), len(worktree), tuple(notes), plain)


def _index_entries(git: GitRunner, env: dict[str, str] | None = None) -> dict[str, tuple[str, str, str]]:
    """path → (mode, id, stage) from the index (the default one or `GIT_INDEX_FILE` in `env`)."""
    out = git.run(["ls-files", "-s", "-z"], env=env).stdout.decode("utf-8", errors="surrogateescape")
    entries: dict[str, tuple[str, str, str]] = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, _tab, path = rec.partition("\t")
        mode, sha, stage = meta.split(" ")
        entries[path] = (mode, sha, stage)
    return entries


def _tmp_index(ctx: ProjectContext, git: GitRunner) -> tuple[str, Path]:
    """Temporary index in the `.git` folder of this working tree: (path as Git sees it; path for Python)."""
    git_dir = git.run(["rev-parse", "--absolute-git-dir"]).text().strip()
    name = f"aw-commit-index-{uuid.uuid4().hex[:12]}"
    env_path = f"{git_dir}/{name}"
    local = ctx.env.to_win_path(git_dir) if git_dir.startswith("/") and ctx.env.kind == "wsl" else git_dir
    return env_path, Path(local) / name


def _check_names(status: RepoStatus, picks: list[CommitPick]) -> None:
    """A name that is not UTF-8 shows as "�" in the status and Git cannot find it: a clear error instead of a false "it
    has changed"."""
    bad = {c.path for c in (*status.staged, *status.unstaged, *status.untracked) if not c.name_ok}
    for p in picks:
        if p.path in bad:
            raise bad_name(next((x for x in (p.path, p.orig_path) if x and "�" in x), p.path))


def _check_fresh(status: RepoStatus, picks: list[CommitPick], real: dict[str, tuple[str, str, str]]) -> None:
    for p in picks:
        if p.source != "index" or not p.index_sha:
            continue
        current = real.get(p.path)
        now = current[1] if current else "0" * 40
        if now != p.index_sha and not (current is None and set(p.index_sha) == {"0"}):
            raise GitError("stale", t("git.commit.stale_content", path=p.path), t("git.commit.stale_content_hint"))
    staged = {c.path for c in status.staged}
    missing = [p.path for p in picks if p.source == "index" and p.path not in staged]
    if missing:
        raise GitError("stale", t("git.commit.unstaged", path=missing[0]), t("git.commit.unstaged_hint"))


def commit_selected(ctx: ProjectContext, message: str, picks: list[CommitPick],
                    git: GitRunner | None = None) -> ActionResult:
    """Commit of only the chosen changes. Errors (`GitError`) leave the index, the working tree and the message
    intact."""
    git = for_project(ctx, git)
    message = (message or "").strip()
    if not message:
        raise GitError("empty_message", t("git.error.empty_message"), t("git.commit.empty_message_hint"))
    picks = [p for p in picks if p.source in SOURCES]
    if not picks:
        raise GitError("nothing", t("git.commit.nothing_picked"), t("git.commit.nothing_picked_hint"))
    status = get_status(ctx, git)
    if status.conflicts:
        raise GitError("conflict", t("git.commit.conflicts"), t("git.commit.conflicts_hint"))
    _check_names(status, picks)
    real = _index_entries(git)
    _check_fresh(status, picks, real)
    p = plan(status, picks)
    op = operation.detect(ctx, git)
    if p.plain:
        result = git.run(["commit", "-F", "-"], stdin=message.encode("utf-8"), timeout=COMMIT_TIMEOUT_S)
        return _result(result, p)
    if op is not None:
        raise GitError("in_progress", t("git.commit.in_progress", operation=op.title.lower()),
                       t("git.commit.in_progress_hint", action=op.continue_label))
    return _commit_with_tmp_index(ctx, git, message, picks, real, p)


def _commit_with_tmp_index(ctx: ProjectContext, git: GitRunner, message: str, picks: list[CommitPick],
                           real: dict[str, tuple[str, str, str]], p: CommitPlan) -> ActionResult:
    worktree = sorted({x.path for x in picks if x.source == "worktree"}
                      | {x.orig_path for x in picks if x.source == "worktree" and x.orig_path})
    index_paths = sorted(({x.path for x in picks if x.source == "index"}
                          | {x.orig_path for x in picks if x.source == "index" and x.orig_path}) - set(worktree))
    env_path, local = _tmp_index(ctx, git)
    tmp = {"GIT_INDEX_FILE": env_path}                  # commit and hooks: without GIT_LITERAL_PATHSPECS
    tmp_paths = {**tmp, **_LITERAL}                     # our path commands
    try:
        if branches.has_commits(git):
            git.run(["read-tree", "HEAD"], env=tmp_paths)
        else:
            git.run(["read-tree", "--empty"], env=tmp_paths)
        info, removed = [], []
        for path in index_paths:
            entry = real.get(path)
            if entry is None:
                removed.append(path)
            else:
                info.append(f"{entry[0]} {entry[1]} 0\t{path}".encode("utf-8", errors="surrogateescape") + b"\0")
        if info:            # --index-info itself replaces entries in a D/F conflict (file x ↔ folder x/)
            git.run(["update-index", "-z", "--index-info"], stdin=b"".join(info), env=tmp_paths)
        if removed:
            git.run(["update-index", "-z", "--force-remove", "--stdin"], stdin=nul_paths(removed), env=tmp_paths)
        if worktree:
            git.run(["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"], stdin=nul_paths(worktree),
                    env=tmp_paths)
        if git.run(["diff-index", "--cached", "--quiet", "HEAD", "--"], env=tmp, check=False).code == 0 \
                and branches.has_commits(git):
            raise GitError("nothing", t("git.commit.no_effect"), t("git.commit.no_effect_hint"))
        result = git.run(["commit", "-F", "-"], stdin=message.encode("utf-8"), env=tmp, timeout=COMMIT_TIMEOUT_S)
        if worktree:
            _sync_real_index(git, worktree, _index_entries(git, tmp))
        return _result(result, p)
    finally:
        for f in (local, local.with_name(local.name + ".lock")):
            with contextlib.suppress(OSError):
                os.remove(f)


def _sync_real_index(git: GitRunner, paths: list[str], committed: dict[str, tuple[str, str, str]]) -> None:
    """The real index for working-tree paths = the content in the new commit (else Git would show a reverse staged
    change). Status shows a nested repository as `dir/`, in the commit it is the gitlink `dir`."""
    # `dir/` comes only from a nested repository, because status runs with --untracked-files=all (with `normal` every
    # untracked folder would be written so, and here a non-existent path `dir` would be synced instead of its files)
    paths = sorted({x.rstrip("/") for x in paths})
    info = [f"{committed[x][0]} {committed[x][1]} 0\t{x}".encode("utf-8", errors="surrogateescape") + b"\0"
            for x in paths if x in committed]
    gone = [x for x in paths if x not in committed]

    def sync() -> None:
        if info:
            git.run(["update-index", "-z", "--index-info"], stdin=b"".join(info), env=_LITERAL)
        if gone:
            git.run(["update-index", "-z", "--force-remove", "--stdin"], stdin=nul_paths(gone), env=_LITERAL)

    try:
        try:
            sync()
        except GitError:            # e.g. index.lock, because an agent or another Git runs alongside: one more try
            time.sleep(0.5)
            sync()
    except GitError as exc:
        raise GitError("index_sync", t("git.commit.index_sync"), t("git.commit.index_sync_hint"),
                       exc.detail) from exc
    git.run(["update-index", "-q", "--refresh"], check=False)


def _result(result, p: CommitPlan) -> ActionResult:
    text = result.text().strip()
    first = text.splitlines()[0] if text else t("git.commit.done")
    out = (text + "\n" + result.error_text()).strip()
    n = len(p.paths)
    m = re.match(r"\[(.+?) (?:\(root-commit\) )?([0-9a-f]{4,})\] (.*)", first)
    caption = f"{m.group(2)} · {m.group(3)}" if m else first
    return ActionResult("commit", tn("git.commit.done_files", n), out, caption=caption)
