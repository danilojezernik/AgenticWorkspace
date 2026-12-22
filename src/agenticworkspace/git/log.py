"""Git Log: commit history with a branch graph, commit details and file diffs against the chosen parent.

The graph is computed from the actual parents (`%P`) in topological order: each line is a child → parent edge.
A search shows only the matches, so no graph is drawn (the commits in between are not shown)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from agenticworkspace.core import images, textio
from agenticworkspace.git import diff as gitdiff
from agenticworkspace.git.errors import GitError, ensure_ran
from agenticworkspace.git.runner import GitRunner, for_project
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

PAGE = 300
SEARCH_SCAN = 5000          # a search scans at most this many commits
# Fields are separated by NUL (`%x00`), absent from messages and names: control chars in a message cannot fake a row
_FIELDS = ["%H", "%P", "%an", "%at", "%D", "%s"]
_FORMAT = "%x00".join(_FIELDS) + "%x00"
_SHA = re.compile(r"[0-9a-fA-F]{4,64}")
LANE_COLORS = 8


@dataclass(frozen=True)
class Ref:
    name: str                   # main · origin/main · v1.0 · HEAD
    kind: str                   # local | remote | tag | head
    current: bool = False       # HEAD points to this branch (or detached HEAD)


@dataclass(frozen=True)
class LogCommit:
    """A commit in the Git Log: parents (for the graph), author, time, references and subject."""
    sha: str
    parents: tuple[str, ...]
    author: str
    time: int                   # unix (author time)
    refs: tuple[Ref, ...]
    subject: str

    @property
    def short(self) -> str:
        return self.sha[:8]

    @property
    def is_merge(self) -> bool:
        return len(self.parents) > 1


@dataclass(frozen=True)
class Edge:
    """A segment of a graph line in one row from (x1, y1) to (x2, y2): x is the column, y the top, middle or bottom of
    the row."""
    x1: int                     # column at the top (y=0) or in the middle (y=1) of the row
    y1: int                     # 0 = top, 1 = middle, 2 = bottom of the row
    x2: int
    y2: int
    color: int


@dataclass(frozen=True)
class Row:
    """The graph of one Git Log row: column and colour of the node and the line segments."""
    col: int                    # column of the node
    color: int
    edges: tuple[Edge, ...]
    width: int                  # number of columns in this row


@dataclass(frozen=True)
class LogPage:
    """A Git Log page: commits, the graph (None for a search), whether older history exists, the HEAD sha."""
    commits: list[LogCommit]
    rows: list[Row] | None      # None = no graph (search)
    more: bool                  # older history exists
    head: str | None            # sha HEAD


@dataclass(frozen=True)
class ChangedFile:
    status: str                 # A M D R C T
    path: str
    old_path: str | None = None


@dataclass(frozen=True)
class CommitDetail:
    """Commit details for the right panel of the Git Log: author and committer, message, references, files."""
    sha: str
    parents: tuple[str, ...]
    author: str
    author_email: str
    author_time: int
    committer: str
    commit_time: int
    message: str
    refs: tuple[Ref, ...]
    files: list[ChangedFile] = field(default_factory=list)
    parent_index: int = 0       # which parent the files are compared with (0 = first)
    in_head: bool | None = None  # in the HEAD history (offer revert) or not (cherry-pick); None = unknown


def is_full_sha(text: str | None) -> bool:
    return bool(text) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", text or "") is not None


def parse_refs(deco: str) -> tuple[Ref, ...]:
    """`%D` z `--decorate=full`: `HEAD -> refs/heads/main, refs/remotes/origin/main, tag: refs/tags/v1`."""
    out: list[Ref] = []
    for item in (p.strip() for p in deco.split(",")):
        if not item:
            continue
        current = False
        if item.startswith("HEAD -> "):
            item, current = item[len("HEAD -> "):], True
        elif item == "HEAD":
            out.append(Ref("HEAD", "head", True))
            continue
        if item.startswith("tag: "):
            item = item[len("tag: "):]
        if item.startswith("refs/heads/"):
            out.append(Ref(item[len("refs/heads/"):], "local", current))
        elif item.startswith("refs/remotes/"):
            name = item[len("refs/remotes/"):]
            if not name.endswith("/HEAD"):
                out.append(Ref(name, "remote"))
        elif item.startswith("refs/tags/"):
            out.append(Ref(item[len("refs/tags/"):], "tag"))
    return tuple(out)


def _parse(out: str) -> list[LogCommit]:
    """Output of `_FORMAT`: `len(_FIELDS)` fields per commit, each ending with NUL (plus `\\n` after the record). A
    record without the shape of a commit (full sha, parents, time) is skipped."""
    p = out.split("\0")
    n = len(_FIELDS)
    commits: list[LogCommit] = []
    for i in range(0, len(p) - n + 1, n):
        sha, parents, author, at, deco, subject = p[i:i + n]
        sha, par = sha.lstrip("\n"), tuple(parents.split())
        if not is_full_sha(sha) or not all(is_full_sha(x) for x in par) or not (at.isascii() and at.isdigit()):
            continue
        commits.append(LogCommit(sha, par, author, int(at), parse_refs(deco), subject))
    return commits


def layout(commits: list[LogCommit]) -> list[Row]:
    """Graph columns: each column waits for a certain commit (a parent). A commit takes the column that expects it (or a
    new one), columns waiting for it merge into it; the first parent continues in the same column, the others in
    others."""
    lanes: list[str | None] = []
    colors: list[int] = []
    next_color = 0
    rows: list[Row] = []
    for c in commits:
        before = list(lanes)
        before_colors = list(colors)
        targets = [i for i, s in enumerate(before) if s == c.sha]
        if targets:
            col = targets[0]
        else:
            col = next((i for i, s in enumerate(lanes) if s is None), len(lanes))
            if col == len(lanes):
                lanes.append(None)
                colors.append(0)
            colors[col] = next_color % LANE_COLORS
            next_color += 1
        color = colors[col]
        edges: list[Edge] = []
        for i, s in enumerate(before):               # upper half
            if s is None:
                continue
            if s == c.sha:
                edges.append(Edge(i, 0, col, 1, before_colors[i]))
        for i in targets:
            lanes[i] = None
        lanes[col] = c.parents[0] if c.parents else None
        colors[col] = color
        for p in c.parents[1:]:
            if p in lanes:
                k = lanes.index(p)
            else:
                k = next((i for i, s in enumerate(lanes) if s is None and i != col), len(lanes))
                if k == len(lanes):
                    lanes.append(None)
                    colors.append(0)
                lanes[k] = p
                colors[k] = next_color % LANE_COLORS
                next_color += 1
            edges.append(Edge(col, 1, k, 2, colors[k]))
        if c.parents:
            edges.append(Edge(col, 1, col, 2, color))
        for i, s in enumerate(before):               # columns that run past
            if s is not None and s != c.sha:
                edges.append(Edge(i, 0, i, 2, before_colors[i]))
        while lanes and lanes[-1] is None:
            lanes.pop()
            colors.pop()
        width = max([len(before), len(lanes), col + 1] + [e.x2 + 1 for e in edges])
        rows.append(Row(col, color, tuple(edges), width))
    return rows


def _has_commits(git: GitRunner) -> bool:
    return ensure_ran(git.run(["rev-parse", "-q", "--verify", "HEAD^{commit}"], check=False)).code == 0


def _verify(git: GitRunner, rev: str) -> str:
    if not rev or rev.startswith("-"):
        raise GitError("bad_rev", t("git.log.bad_rev"))
    result = ensure_ran(git.run(["rev-parse", "-q", "--verify", f"{rev}^{{commit}}"], check=False))
    if result.code != 0:
        raise GitError("bad_rev", t("git.log.no_rev", rev=rev))
    return result.text().strip()




def load(ctx: ProjectContext, *, ref: str | None = None, limit: int = PAGE, query: str = "",
         git: GitRunner | None = None) -> LogPage:
    """History of all local and remote branches (+ tags and HEAD) or of one branch; with a search by message, author or
    id (up to `SEARCH_SCAN` commits)."""
    return _page(ctx, ref, limit, query, git)


def _page(ctx: ProjectContext, ref: str | None, limit: int, query: str, git: GitRunner | None) -> LogPage:
    git = for_project(ctx, git)
    if not _has_commits(git):
        return LogPage([], [], False, None)
    head = git.run(["rev-parse", "HEAD"]).text().strip()
    revs = [_verify(git, ref)] if ref else ["--branches", "--remotes", "--tags", "HEAD"]
    q = query.strip().lower()
    count = SEARCH_SCAN if q else int(limit) + 1
    out = git.run(["log", "--topo-order", "--decorate=full", f"--format={_FORMAT}", f"--max-count={count}",
                   *revs, "--"]).stdout.decode("utf-8", errors="replace")
    commits = _parse(out)
    if q:
        hits = [c for c in commits if q in c.subject.lower() or q in c.author.lower()
                or (_SHA.fullmatch(q) and c.sha.lower().startswith(q))]
        return LogPage(hits[:limit], None, len(hits) > limit, head)
    more = len(commits) > limit
    commits = commits[:limit]
    return LogPage(commits, layout(commits), more, head)


def detail(ctx: ProjectContext, sha: str, parent_index: int = 0, git: GitRunner | None = None) -> CommitDetail:
    """Details of commit `sha` with the changed files against parent `parent_index` (the choice on a merge)."""
    git = for_project(ctx, git)
    if not _SHA.fullmatch(sha or ""):
        raise GitError("bad_commit", t("git.error.bad_commit"))
    fmt = "%x00".join(["%H", "%P", "%an", "%ae", "%at", "%cn", "%ct", "%D", "%B"])
    p = git.run(["show", "-s", "--decorate=full", f"--format={fmt}", sha, "--"]).text().split("\0", 8)
    full, parents = (p[0].strip(), tuple(p[1].split())) if len(p) == 9 else ("", ())
    if not is_full_sha(full) or not all(is_full_sha(x) for x in parents):
        raise GitError("bad_commit", t("git.log.unreadable"))
    parent_index = max(0, min(parent_index, len(parents) - 1)) if parents else 0
    if parents:
        args = ["diff-tree", "-r", "-M", "--name-status", "-z", "--no-commit-id", "--no-ext-diff",
                parents[parent_index], full]
    else:
        args = ["diff-tree", "--root", "-r", "-M", "--name-status", "-z", "--no-commit-id", "--no-ext-diff", full]
    tokens = git.run(args).stdout.decode("utf-8", errors="replace").split("\0")
    files: list[ChangedFile] = []
    i = 0
    while i < len(tokens) and tokens[i]:
        status = tokens[i]
        if status[:1] in "RC" and i + 2 < len(tokens):
            files.append(ChangedFile(status[0], tokens[i + 2], tokens[i + 1]))
            i += 3
        elif i + 1 < len(tokens):
            files.append(ChangedFile(status[0], tokens[i + 1]))
            i += 2
        else:
            break
    in_head = git.run(["merge-base", "--is-ancestor", full, "HEAD"], check=False).code == 0
    return CommitDetail(full, parents, p[2], p[3], int(p[4] or 0), p[5], int(p[6] or 0), p[8].strip("\n"),
                        parse_refs(p[7]), files, parent_index, in_head)


class _TooLarge(Exception):
    pass


def _blob(git: GitRunner, sha: str, path: str, limit: int) -> bytes | None:
    """Content of a file in a commit; the size is checked BEFORE reading (a large blob does not go into memory)."""
    spec = f"{sha}:{path}"
    size = git.run(["cat-file", "-s", spec], check=False)
    if size.code != 0:
        return None
    if int(size.text().strip() or 0) > limit:
        raise _TooLarge
    result = git.run(["cat-file", "blob", spec], check=False)
    return result.stdout if result.code == 0 else None


def file_diff(ctx: ProjectContext, sha: str, f: ChangedFile, parent: str | None,
              git: GitRunner | None = None) -> gitdiff.DiffModel:
    """Diffs of one file of a commit against the chosen parent (None = the first commit, compared with empty)."""
    git = for_project(ctx, git)
    if not _SHA.fullmatch(sha or "") or (parent is not None and not _SHA.fullmatch(parent)):
        raise GitError("bad_commit", t("git.error.bad_commit"))
    title = (t("git.log.diff_title", path=f.path, sha=sha[:8], parent=parent[:8]) if parent
             else t("git.log.diff_title_first", path=f.path, sha=sha[:8]))
    image = images.kind_for(f.path) == "raster"
    limit = images.MAX_BYTES if image else textio.MAX_BYTES
    try:
        before = _blob(git, parent, f.old_path or f.path, limit) if parent and f.status != "A" else None
        after = _blob(git, sha, f.path, limit) if f.status != "D" else None
    except _TooLarge:
        note = t("git.diff.image_too_large") if image else t("git.diff.too_large")
        return gitdiff.DiffModel(f.path, title, note=note)
    if (model := gitdiff.image_model(f.path, title, before, after)) is not None:
        return model
    try:
        a = textio.read_bytes_as_text(before).text if before is not None else ""
        b = textio.read_bytes_as_text(after).text if after is not None else ""
    except textio.NotText:
        return gitdiff.DiffModel(f.path, title, note=t("git.log.binary"),
                                 binary=True)
    return gitdiff.build(f.path, title, a, b)
