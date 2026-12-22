"""Conflicted files from the index (stages 1/2/3), conflict kinds and row states.

The state is always computed from Git and the working file; the database (`ConflictSeen`) only remembers paths that
were seen as conflicted, so that after resolution a "resolved in Git" row stays."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlmodel import Session, select

from agenticworkspace import db
from agenticworkspace.core import textio
from agenticworkspace.git.errors import GitError
from agenticworkspace.git.operation import Operation, detect
from agenticworkspace.git.runner import GitRunner
from agenticworkspace.git.sides import SideState, side_states
from agenticworkspace.i18n import t, tn
from agenticworkspace.merge import markers
from agenticworkspace.models import ConflictSeen
from agenticworkspace.projects.service import ProjectContext

KIND_TEXT = {
    "both_modified": "git.conflict.kind.both_modified",
    "both_added": "git.conflict.kind.both_added",
    "deleted_right": "git.conflict.kind.deleted_right",
    "deleted_left": "git.conflict.kind.deleted_left",
    "added_left": "git.conflict.kind.added_left",
    "added_right": "git.conflict.kind.added_right",
    "both_deleted": "git.conflict.kind.both_deleted",
}
STATE_TEXT = {"waiting": "git.conflict.state.waiting", "saved": "git.conflict.state.saved",
              "resolved": "git.conflict.state.resolved"}


def kind_label(kind: str) -> str:
    """The sentence shown for a conflict kind (`KIND_TEXT`); an unknown kind reads as a plain conflict."""
    return t(KIND_TEXT.get(kind, "git.conflict.kind.other"))


def blocks_text(n: int) -> str:
    return tn("git.conflicts", n)


@dataclass(frozen=True)
class ConflictFile:
    """A row of the conflict list: kind, stages in the index, resolution state and the state of both sides."""
    path: str                              # relative to the repository root, with `/`
    kind: str
    stages: frozenset[int]
    state: str                             # waiting | saved | resolved
    blocks: int | None = None              # conflict blocks in the working file; None = no text with markers
    left: SideState | None = None          # state of the left side (stage 2) relative to the base; None = resolved
    right: SideState | None = None         # state of the right side (stage 3)

    @property
    def blocks_text(self) -> str:
        """"2 conflicts" for text conflicts with markers, else a description of the kind (deletion, binary …)."""
        return blocks_text(self.blocks) if self.blocks else self.kind_text

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]

    @property
    def folder(self) -> str:
        return self.path.rpartition("/")[0]

    @property
    def kind_text(self) -> str:
        return kind_label(self.kind)

    @property
    def state_text(self) -> str:
        return t(STATE_TEXT[self.state])


@dataclass(frozen=True)
class Blob:
    """One stage of a conflicted file in the index (1 base, 2 left, 3 right); the text if it is readable."""
    stage: int
    sha: str
    mode: str
    size: int
    text: textio.TextFile | None           # None = binary or too large


@dataclass(frozen=True)
class ConflictDetail:
    """Everything for the Merge Tool of one conflicted file: stages, the working file with markers and the display
    mode."""
    path: str
    kind: str                              # conflict kind (KIND_TEXT)
    view: str                              # text | binary | one_sided | too_large
    blobs: dict[int, Blob] = field(default_factory=dict)
    work: textio.TextFile | None = None    # working file with markers (text conflict only)
    work_exists: bool = False
    work_size: int = 0


def kind_from_stages(stages: set[int] | frozenset[int]) -> str:
    """Conflict kind from the stages present in the index, e.g. {1, 2} = the right side deleted the file."""
    s = set(stages)
    if s == {1, 2}:
        return "deleted_right"
    if s == {1, 3}:
        return "deleted_left"
    if s == {2}:
        return "added_left"
    if s == {3}:
        return "added_right"
    if s == {1}:
        return "both_deleted"
    if s == {2, 3}:
        return "both_added"
    return "both_modified"


def unmerged(ctx: ProjectContext, git: GitRunner) -> dict[str, dict[int, tuple[str, str]]]:
    """path → {stage: (mode, sha)} from `ls-files -u -z`."""
    data = git.run(["ls-files", "-u", "-z"]).stdout.decode("utf-8", errors="replace")
    out: dict[str, dict[int, tuple[str, str]]] = {}
    for rec in data.split("\0"):
        if not rec or "\t" not in rec:
            continue
        meta, _, path = rec.partition("\t")
        mode, sha, stage = meta.split(" ")
        out.setdefault(path, {})[int(stage)] = (mode, sha)
    return out


def _worktree(ctx: ProjectContext, rel: str) -> Path:
    return Path(ctx.git_root or ctx.root) / rel


def _blocks(ctx: ProjectContext, rel: str) -> int | None:
    """Number of conflict blocks (<<<<<<< … >>>>>>>) in the working file; None if it cannot be read."""
    try:
        text = textio.read_text(_worktree(ctx, rel)).text
    except (OSError, textio.NotText):
        return None
    return sum(isinstance(part, markers.ConflictPart) for part in markers.parse(text))


def _has_markers(ctx: ProjectContext, rel: str) -> bool:
    try:
        return markers.has_markers(textio.read_text(_worktree(ctx, rel)).text)
    except (OSError, textio.NotText):
        return True                                        # cannot check → rather "waiting"


def _seen(ctx: ProjectContext, op: Operation | None, current: dict[str, str]) -> set[str]:
    """Updates `ConflictSeen` and returns the paths that were seen but are no longer unresolved."""
    with Session(db.init()) as s:
        rows = list(s.exec(select(ConflictSeen).where(ConflictSeen.project_id == ctx.id)))
        if op is None:
            for r in rows:
                s.delete(r)
            s.commit()
            return set()
        for r in rows:
            if r.operation_id != op.op_id:
                s.delete(r)
        have = {r.path for r in rows if r.operation_id == op.op_id}
        for path, kind in current.items():
            if path not in have:
                s.add(ConflictSeen(project_id=ctx.id, operation_id=op.op_id, path=path, kind=kind))
        s.commit()
        return {r.path for r in rows if r.operation_id == op.op_id} - set(current)


def list_conflicts(ctx: ProjectContext, git: GitRunner | None = None) -> tuple[Operation | None, list[ConflictFile]]:
    """The operation in progress and its conflicted files with kind and state; a folder without a repository → (None,
    [])."""
    if ctx.git_root is None:
        return None, []
    git = git or GitRunner(ctx)
    op = detect(ctx, git)
    index = unmerged(ctx, git)
    files: list[ConflictFile] = []
    kinds = {p: kind_from_stages(set(st)) for p, st in index.items()}
    gone = _seen(ctx, op, kinds)
    states = side_states(git, op.kind if op else None, index)
    for path, st in index.items():
        kind = kinds[path]
        text_conflict = kind in ("both_modified", "both_added")
        exists = text_conflict and _worktree(ctx, path).exists()
        saved = exists and not _has_markers(ctx, path)
        blocks = _blocks(ctx, path) if exists else None
        left, right = states[path]
        files.append(ConflictFile(path, kind, frozenset(st), "saved" if saved else "waiting", blocks, left, right))
    if op is not None:
        with Session(db.init()) as s:
            for r in s.exec(select(ConflictSeen).where(ConflictSeen.project_id == ctx.id,
                                                       ConflictSeen.operation_id == op.op_id)):
                if r.path in gone:
                    files.append(ConflictFile(r.path, r.kind, frozenset(), "resolved"))
    files.sort(key=lambda f: f.path.lower())
    return op, files


def load_detail(ctx: ProjectContext, path: str, git: GitRunner | None = None) -> ConflictDetail:
    """Stages 1/2/3 and the working file. `GitError("not_conflict")` if the path is not (or no longer) in conflict."""
    git = git or GitRunner(ctx)
    st = unmerged(ctx, git).get(path)
    if not st:
        raise GitError("not_conflict", t("git.conflict.gone"), t("git.conflict.gone_hint"))
    kind = kind_from_stages(set(st))
    blobs: dict[int, Blob] = {}
    for stage, (mode, sha) in sorted(st.items()):
        data = git.run(["cat-file", "blob", sha]).stdout
        try:
            tf = textio.read_bytes_as_text(data) if len(data) <= textio.MAX_BYTES else None
        except textio.NotText:
            tf = None
        blobs[stage] = Blob(stage, sha, mode, len(data), tf)
    wt = _worktree(ctx, path)
    exists = wt.is_file()
    size = wt.stat().st_size if exists else 0
    if kind not in ("both_modified", "both_added"):
        return ConflictDetail(path, kind, "one_sided", blobs, None, exists, size)
    if any(b.text is None for b in blobs.values()):
        reason_big = any(b.size > textio.MAX_BYTES for b in blobs.values())
        return ConflictDetail(path, kind, "too_large" if reason_big else "binary", blobs, None, exists, size)
    work = None
    if exists:
        try:
            work = textio.read_text(wt)
        except textio.NotText as exc:
            return ConflictDetail(path, kind, "too_large" if exc.reason == "too_large" else "binary", blobs,
                                  None, exists, size)
    return ConflictDetail(path, kind, "text", blobs, work, exists, size)


def ancestors(ctx: ProjectContext, detail: ConflictDetail, git: GitRunner | None = None
              ) -> list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]:
    """Common ancestor per part of the file: (left, right, base) for `MergeSession.set_ancestors`.

    The working file has markers without a base by default; here stages 2/1/3 are merged once more with base output
    (`git merge-file -p --zdiff3 --object-id`, output only, nothing is written). Returns **all** parts in order: a
    conflict as (left, right, base), common text as the same lines three times — the working file joins nearby
    conflicts into one block (with the lines between on both sides), the output with a base does not, so the session
    glues the parts. Without stage 1 or on an error empty — the middle column is then empty for an unresolved part."""
    if detail.view != "text" or not {1, 2, 3} <= set(detail.blobs):
        return []
    git = git or GitRunner(ctx)
    ids = [detail.blobs[n].sha for n in (2, 1, 3)]
    for style in ("--zdiff3", "--diff3"):
        result = git.run(["merge-file", "-p", style, "--object-id", *ids], check=False)
        if 0 <= result.code < 126:                         # code = number of conflicts; 126+ = error
            break
    else:
        return []
    try:
        text = textio.read_bytes_as_text(result.stdout).text
    except textio.NotText:
        return []
    out: list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = []
    for p in markers.parse(text):
        if isinstance(p, markers.ConflictPart):
            if p.base is None:
                return []
            out.append((p.left, p.right, p.base))
        elif p.lines:
            out.append((p.lines, p.lines, p.lines))
    return out
