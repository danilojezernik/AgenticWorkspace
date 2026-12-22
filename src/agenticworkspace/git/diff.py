"""Before/after contents → DiffModel (line view and side by side; raster image: image comparison). Supports
untracked files."""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field, replace
from itertools import zip_longest
from pathlib import Path

from agenticworkspace.core import images, textio
from agenticworkspace.git.runner import GitError, GitRunner
from agenticworkspace.git.status import FileChange
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

CONTEXT = 3
MAX_LINES = 20000
SAME = "git.diff.same"


@dataclass(frozen=True)
class Line:
    """A diff line: `ctx` | `add` | `del` with the old and new line numbers."""
    kind: str                       # ctx | add | del
    old_no: int | None
    new_no: int | None
    text: str


@dataclass(frozen=True)
class Hunk:
    header: str
    lines: list[Line]                                   # line view
    rows: list[tuple[Line | None, Line | None]]         # side by side (left, right)


@dataclass(frozen=True)
class DiffModel:
    """Diff of one file for display: hunks and counters, or a note instead of the content (binary, too large …)."""
    path: str
    title: str
    hunks: list[Hunk] = field(default_factory=list)
    added: int = 0
    removed: int = 0
    note: str | None = None         # explanation instead of content (no Git, binary, no changes …)
    binary: bool = False
    # full content of both sides: syntax colouring needs the context of the whole file (e.g. a multi-line comment)
    before: str = field(default="", repr=False, compare=False)
    after: str = field(default="", repr=False, compare=False)
    # raster image (like a binary diff in JetBrains): bytes of both sides, None = this side is missing (new/deleted)
    image: bool = False
    image_before: bytes | None = field(default=None, repr=False, compare=False)
    image_after: bytes | None = field(default=None, repr=False, compare=False)


def _range(start: int, count: int) -> str:
    return f"{start + 1 if count else start},{count}"


def build(path: str, title: str, before: str, after: str) -> DiffModel:
    """Line diff of two texts (difflib, `CONTEXT` lines of context); above `MAX_LINES` only a note."""
    a, b = before.split("\n"), after.split("\n")
    if a and a[-1] == "":
        a.pop()
    if b and b[-1] == "":
        b.pop()
    if len(a) + len(b) > MAX_LINES:
        return DiffModel(path, title, note=t("git.diff.too_large"))
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    hunks: list[Hunk] = []
    added = removed = 0
    for group in matcher.get_grouped_opcodes(CONTEXT):
        lines: list[Line] = []
        rows: list[tuple[Line | None, Line | None]] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for k in range(i2 - i1):
                    ln = Line("ctx", i1 + k + 1, j1 + k + 1, a[i1 + k])
                    lines.append(ln)
                    rows.append((ln, ln))
                continue
            dels = [Line("del", i + 1, None, a[i]) for i in range(i1, i2)]
            adds = [Line("add", None, j + 1, b[j]) for j in range(j1, j2)]
            removed += len(dels)
            added += len(adds)
            lines.extend(dels + adds)
            rows.extend(zip_longest(dels, adds))
        first, last = group[0], group[-1]
        header = f"@@ -{_range(first[1], last[2] - first[1])} +{_range(first[3], last[4] - first[3])} @@"
        hunks.append(Hunk(header, lines, rows))
    note = None if hunks else t(SAME)
    return DiffModel(path, title, hunks, added, removed, note, before=before, after=after)


def image_model(path: str, title: str, before: bytes | None, after: bytes | None) -> DiffModel | None:
    """A raster image is compared as an image, not as text. None: not a raster image (SVG is text)."""
    if images.kind_for(path) != "raster":
        return None
    if any(data is not None and len(data) > images.MAX_BYTES for data in (before, after)):
        return DiffModel(path, title, note=t("git.diff.image_too_large"), binary=True)
    if before == after:
        return DiffModel(path, title, note=t(SAME))
    return DiffModel(path, title, image=True, image_before=before, image_after=after)


def _blob(git: GitRunner, spec: str) -> bytes | None:
    """Content of an object (`HEAD:path`, `:0:path`); None if it does not exist."""
    result = git.run(["show", spec], check=False)
    return result.stdout if result.code == 0 else None


def _text(data: bytes | None) -> str:
    return "" if data is None else textio.read_bytes_as_text(data).text


def get_diff(ctx: ProjectContext, change: FileChange, git: GitRunner | None = None) -> DiffModel:
    """Comparison for one change. Without Git: a model with a note, no error."""
    title = change.path
    if ctx.git_root is None:
        return DiffModel(change.path, title, note=t("git.diff.no_repo"))
    git = git or GitRunner(ctx)
    base = change.orig_path or change.path
    work = Path(ctx.git_root) / change.path
    try:
        if change.group == "staged":
            before, after = _blob(git, f"HEAD:{base}"), _blob(git, f":0:{change.path}")
        elif change.group == "unstaged":
            before = _blob(git, f":0:{base}")
            after = work.read_bytes() if work.is_file() else None
        elif change.group == "untracked":
            before, after = None, (work.read_bytes() if work.is_file() else None)
        else:       # conflict: working file against HEAD (resolving is the Merge Tool's job)
            before = _blob(git, f"HEAD:{change.path}")
            after = work.read_bytes() if work.is_file() else None
    except OSError as exc:
        raise GitError("io", t("git.diff.unreadable", error=exc.strerror or exc)) from exc
    if before is None and after is None:
        return DiffModel(change.path, title, note=t("git.diff.missing_both"))
    model = image_model(change.path, title, before, after)
    if model is None:
        try:
            old, new = _text(before), _text(after)
        except textio.NotText:
            sizes = ", ".join(t(key, size=len(d)) for key, d in (("git.diff.size_before", before),
                                                                  ("git.diff.size_after", after)) if d is not None)
            return DiffModel(change.path, title, note=t("git.diff.binary", sizes=sizes),
                             binary=True)
        model = build(change.path, title, old, new)
    if (model.hunks or model.image) and before is None:
        title = t("git.diff.new_file", title=title)
    elif (model.hunks or model.image) and after is None:
        title = t("git.diff.deleted_file", title=title)
    return replace(model, title=title)
