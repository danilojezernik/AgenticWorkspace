"""`git status --porcelain=v2 -z` → RepoStatus (conflicted, staged, unstaged, untracked)."""
from __future__ import annotations

from dataclasses import dataclass, field

from agenticworkspace.git.runner import GitRunner
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

CONFLICT_KINDS = {
    "DD": "git.status.conflict.both_deleted", "AU": "git.status.conflict.added_ours",
    "UD": "git.status.conflict.deleted_theirs", "UA": "git.status.conflict.added_theirs",
    "DU": "git.status.conflict.deleted_ours", "AA": "git.status.conflict.both_added",
    "UU": "git.status.conflict.both_modified",
}
STATE_WORDS = {"M": "git.state.modified", "A": "git.state.added", "D": "git.state.deleted",
               "R": "git.state.renamed", "C": "git.state.copied", "T": "git.state.type_changed",
               "?": "git.state.untracked", "U": "git.state.conflict"}


@dataclass(frozen=True)
class FileChange:
    """One change from `git status`: path, code, group (conflict, staged, unstaged, untracked) and the id in the
    index."""
    path: str                       # relative to the repository root, with `/`
    code: str                       # M A D R C T ? U
    group: str                      # conflict | staged | unstaged | untracked
    orig_path: str | None = None    # on a rename/copy
    xy: str = ""
    conflict: str | None = None     # description of the conflict kind
    index_sha: str = ""             # index content id when read (hI); commit-selected checks it is unchanged
    name_ok: bool = True            # False: name (or old name) is not valid UTF-8 — `path` has "�", Git cannot find it

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]

    @property
    def folder(self) -> str:
        return self.path.rpartition("/")[0]

    @property
    def word(self) -> str:
        return t(STATE_WORDS[self.code]) if self.code in STATE_WORDS else self.code


@dataclass(frozen=True)
class RepoStatus:
    """Repository state: branch, HEAD, upstream with the difference and changes by group."""
    is_repo: bool = True
    branch: str | None = None
    detached: bool = False
    head: str | None = None              # short HEAD id (7 characters); None before the first commit
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    conflicts: list[FileChange] = field(default_factory=list)
    staged: list[FileChange] = field(default_factory=list)
    unstaged: list[FileChange] = field(default_factory=list)
    untracked: list[FileChange] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.conflicts) + len(self.staged) + len(self.unstaged) + len(self.untracked)


def _tokens(data: bytes) -> tuple[list[str], list[bool]]:
    """Records of `-z` output with "�" instead of invalid bytes and whether the record was valid UTF-8."""
    tokens, ok = [], []
    for raw in data.split(b"\0"):
        try:
            tokens.append(raw.decode("utf-8"))
            ok.append(True)
        except UnicodeDecodeError:
            tokens.append(raw.decode("utf-8", errors="replace"))
            ok.append(False)
    return tokens, ok


def parse(data: bytes) -> RepoStatus:
    """RepoStatus from the output of `git status --porcelain=v2 --branch -z`."""
    tokens, valid = _tokens(data)
    kw: dict = {}
    conflicts: list[FileChange] = []
    staged: list[FileChange] = []
    unstaged: list[FileChange] = []
    untracked: list[FileChange] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        name_ok = valid[i]
        i += 1
        if not tok:
            continue
        kind = tok[0]
        if kind == "#":
            parts = tok.split(" ", 2)
            if parts[1] == "branch.oid":
                kw["head"] = None if parts[2] == "(initial)" else parts[2][:7]
            elif parts[1] == "branch.head":
                kw["detached"] = parts[2] == "(detached)"
                kw["branch"] = None if kw["detached"] else parts[2]
            elif parts[1] == "branch.upstream":
                kw["upstream"] = parts[2]
            elif parts[1] == "branch.ab":
                plus, minus = parts[2].split(" ")
                kw["ahead"], kw["behind"] = int(plus[1:]), int(minus[1:])
        elif kind == "1":
            parts = tok.split(" ", 8)
            _add(parts[1], parts[8], None, staged, unstaged, parts[7], name_ok)
        elif kind == "2":
            parts = tok.split(" ", 9)
            orig = tokens[i] if i < len(tokens) else None
            name_ok = name_ok and (valid[i] if i < len(valid) else True)
            i += 1
            _add(parts[1], parts[9], orig, staged, unstaged, parts[7], name_ok)
        elif kind == "u":
            parts = tok.split(" ", 10)
            xy = parts[1]
            label = t(CONFLICT_KINDS[xy]) if xy in CONFLICT_KINDS else None
            conflicts.append(FileChange(parts[10], "U", "conflict", xy=xy, conflict=label,
                                        name_ok=name_ok))
        elif kind == "?":
            untracked.append(FileChange(tok[2:], "?", "untracked", xy="??", name_ok=name_ok))
    for lst in (conflicts, staged, unstaged, untracked):
        lst.sort(key=lambda c: c.path.lower())
    return RepoStatus(conflicts=conflicts, staged=staged, unstaged=unstaged, untracked=untracked, **kw)


def _add(xy: str, path: str, orig: str | None, staged: list[FileChange], unstaged: list[FileChange],
         index_sha: str = "", name_ok: bool = True) -> None:
    x, y = xy[0], xy[1]
    if x != ".":
        staged.append(FileChange(path, x, "staged", orig if x in "RC" else None, xy, index_sha=index_sha,
                                 name_ok=name_ok))
    if y != ".":
        unstaged.append(FileChange(path, y, "unstaged", orig if y in "RC" else None, xy, index_sha=index_sha,
                                   name_ok=name_ok))


def partially_staged(status: RepoStatus) -> set[str]:
    """Paths that have staged AND unstaged changes (the same file in both groups)."""
    return {c.path for c in status.staged} & {c.path for c in status.unstaged}


def get_status(ctx: ProjectContext, git: GitRunner | None = None, *, untracked: bool = True) -> RepoStatus:
    """The actual state from Git. A folder without Git: `RepoStatus(is_repo=False)`, Git does not even start.
    `untracked=False`: without scanning untracked files (enough for the branch and upstream, faster in a large project).
    Git errors (`GitError`) are left to the caller."""
    if ctx.git_root is None:
        return RepoStatus(is_repo=False)
    git = git or GitRunner(ctx)
    result = git.run(["status", "--porcelain=v2", "-z", "--branch",
                      f"--untracked-files={'all' if untracked else 'no'}"])
    return parse(result.stdout)
