"""The state of each conflict side (LEFT = stage 2, RIGHT = stage 3) relative to the base (stage 1).

No guessing: the state comes from comparing blob ids in the index (`ls-files -u`). A rename is added only if Git itself
detects it between the base commit and the side's commit (`git diff -M --diff-filter=R`); if the commits cannot be
determined reliably, the state from the index stays (e.g. "added" / "deleted")."""
from __future__ import annotations

from dataclasses import dataclass

from agenticworkspace.git.runner import GitRunner
from agenticworkspace.i18n import t

_TEXT = {"modified": "git.state.modified", "added": "git.state.added", "deleted": "git.state.deleted",
         "unchanged": "git.state.unchanged", "missing": "git.state.missing"}
_ICON = {"modified": "edit", "added": "add", "deleted": "remove", "unchanged": "horizontal_rule",
         "missing": "block", "renamed_from": "drive_file_move", "renamed_to": "drive_file_move"}


@dataclass(frozen=True)
class SideState:
    """What one conflict side did to the file relative to the base (modified, added, deleted …)."""
    state: str                      # modified | added | deleted | unchanged | missing | renamed_from | renamed_to
    other_path: str | None = None   # on a rename: the previous (renamed_from) or new path (renamed_to)

    @property
    def text(self) -> str:
        if self.state == "renamed_from":
            return t("git.state.renamed_from", path=self.other_path)
        if self.state == "renamed_to":
            return t("git.state.renamed_to", path=self.other_path)
        return t(_TEXT[self.state])

    @property
    def icon(self) -> str:
        return _ICON[self.state]

    @property
    def exists(self) -> bool:
        """Whether this side has a version of the file at this path."""
        return self.state in ("modified", "added", "unchanged", "renamed_from")


def from_stages(stages: dict[int, tuple[str, str]], stage: int) -> SideState:
    """State of a side (2 or 3) from the index only: comparison with the base (1) by id and mode."""
    base, mine = stages.get(1), stages.get(stage)
    if mine is None:
        return SideState("deleted" if base is not None else "missing")
    if base is None:
        return SideState("added")
    return SideState("unchanged" if mine == base else "modified")


def _rev(git: GitRunner, spec: str) -> str | None:
    result = git.run(["rev-parse", "-q", "--verify", f"{spec}^{{commit}}"], check=False)
    text = result.text().strip()
    return text if result.code == 0 and text else None


def commits(git: GitRunner, kind: str | None) -> tuple[str | None, str | None, str | None]:
    """(base, left, right) for the operation as Git uses them; None where they cannot be determined reliably."""
    head = _rev(git, "HEAD")
    if kind == "merge":
        other = _rev(git, "MERGE_HEAD")
        if head is None or other is None:
            return None, head, other
        result = git.run(["merge-base", head, other], check=False)
        base = result.text().strip() if result.code == 0 else ""
        return (base or None), head, other
    if kind == "cherry-pick":
        other = _rev(git, "CHERRY_PICK_HEAD")
        return (_rev(git, f"{other}^") if other else None), head, other
    if kind == "revert":
        other = _rev(git, "REVERT_HEAD")                   # revert: the base is the commit, "right" its parent
        return other, head, (_rev(git, f"{other}^") if other else None)
    if kind == "rebase":
        other = _rev(git, "REBASE_HEAD")
        return (_rev(git, f"{other}^") if other else None), head, other
    return None, head, None


def renames(git: GitRunner, base: str | None, side: str | None) -> list[tuple[str, str]]:
    """Renames (old path, new path) between the base and a side, as Git detects them."""
    if not base or not side:
        return []
    result = git.run(["diff", "--name-status", "-z", "-M", "--diff-filter=R", "--no-ext-diff", base, side],
                     check=False)
    if result.code != 0:
        return []
    tokens = result.stdout.decode("utf-8", errors="replace").split("\0")
    out: list[tuple[str, str]] = []
    i = 0
    while i + 2 < len(tokens) and tokens[i]:
        if tokens[i].startswith("R"):
            out.append((tokens[i + 1], tokens[i + 2]))
        i += 3
    return out


def with_renames(path: str, state: SideState, pairs: list[tuple[str, str]]) -> SideState:
    """Completes the state from the index with a rename Git detected (with ort a renamed path in conflict can also
    have stage 1 with the content of the old path, hence also "modified"/"unchanged")."""
    if state.state in ("added", "modified", "unchanged"):
        for old, new in pairs:
            if new == path:
                return SideState("renamed_from", old)
    if state.state == "deleted":
        for old, new in pairs:
            if old == path:
                return SideState("renamed_to", new)
    return state


_CACHE: dict[tuple, tuple[list, list]] = {}


def side_states(git: GitRunner, kind: str | None, index: dict[str, dict[int, tuple[str, str]]]
                ) -> dict[str, tuple[SideState, SideState]]:
    """path → (left, right) for all unresolved paths. Renames are computed once per operation and HEAD."""
    base, left, right = commits(git, kind) if index else (None, None, None)
    key = (git.root, base, left, right)
    if key not in _CACHE:
        if len(_CACHE) > 16:
            _CACHE.clear()
        _CACHE[key] = (renames(git, base, left), renames(git, base, right))
    left_pairs, right_pairs = _CACHE[key]
    return {path: (with_renames(path, from_stages(st, 2), left_pairs),
                   with_renames(path, from_stages(st, 3), right_pairs)) for path, st in index.items()}
