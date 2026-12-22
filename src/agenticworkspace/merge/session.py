"""MergeSession: file parts, choices (left/right/both/manual), undo/redo, rendering of the result.

Two texts: `text()` is the content for the file (an unresolved conflict = Git's marker block with both sides, nothing
is lost), `shown_text()` is the middle column (an unresolved conflict = the base or the hand-edited middle, no
markers)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from agenticworkspace.merge import auto, markers
from agenticworkspace.merge.markers import ConflictPart, TextPart

HOWS = ("left", "right", "both_lr", "both_rl")
MAX_UNDO = 300
CONTEXT = 3             # lines of common text that confirm a base match (`set_ancestors`)


@dataclass(frozen=True)
class Hunk:
    """A conflict block in the Merge Tool: both sides (and the base), the chosen resolution or hand-edited text."""
    left: tuple[str, ...]
    right: tuple[str, ...]
    left_label: str = ""
    right_label: str = ""
    base: tuple[str, ...] | None = None
    base_label: str = ""
    resolution: str | None = None            # None | left | right | both_lr | both_rl | manual
    manual: tuple[str, ...] = ()
    work: tuple[str, ...] | None = None      # hand-edited middle of an unresolved part (only resolved goes to the file)
    ancestor: tuple[str, ...] | None = None  # base for display only, when the markers lack it (from the stages in Git)
    ignored: frozenset[str] = frozenset()    # rejected sides of an unresolved part ("×")

    @property
    def origin(self) -> tuple[str, ...] | None:
        return self.base if self.base is not None else self.ancestor

    def shown(self) -> tuple[str, ...]:
        """Lines in the middle column."""
        if self.resolution is not None:
            return self.rendered()
        return self.work if self.work is not None else (self.origin or ())

    def rendered(self) -> tuple[str, ...]:
        """The block's lines in the result: an unresolved one has conflict markers, otherwise the chosen side, both or
        manual text."""
        r = self.resolution
        if r is None:
            out = [f"{markers.START} {self.left_label}".rstrip(), *self.left]
            if self.base is not None:
                out += [f"{markers.BASE} {self.base_label}".rstrip(), *self.base]
            return tuple(out + [markers.MID, *self.right, f"{markers.END} {self.right_label}".rstrip()])
        return {"left": self.left, "right": self.right, "both_lr": self.left + self.right,
                "both_rl": self.right + self.left, "manual": self.manual}[r]


Text = TextPart
Part = Text | Hunk


@dataclass(frozen=True)
class Region:
    """Range of a conflict block in one Merge Tool column (markers in the gutter, jump to a conflict)."""
    index: int          # conflict number (from 0)
    start: int          # first line (from 1)
    end: int            # last line; end < start = empty
    resolved: bool


def _from_parsed(parts: list[markers.Part]) -> list[Part]:
    out: list[Part] = []
    for p in parts:
        if isinstance(p, ConflictPart):
            out.append(Hunk(p.left, p.right, p.left_label, p.right_label, p.base, p.base_label))
        else:
            out.append(p)
    return out


def _merge_text(parts: list[Part]) -> list[Part]:
    out: list[Part] = []
    for p in parts:
        if isinstance(p, Text):
            if not p.lines:
                continue
            if out and isinstance(out[-1], Text):
                out[-1] = Text(out[-1].lines + p.lines)
                continue
        out.append(p)
    return out


@dataclass
class MergeSession:
    """Merge Tool state for one file: parts (text, conflicts), resolutions, rejected non-conflicting changes and
    undo/redo. No NiceGUI — the UI only calls actions and renders the result."""
    parts: list[Part]
    skipped: frozenset[tuple[str, int, int]] = frozenset()     # rejected non-conflicting changes (side, range)
    _undo: list[tuple[tuple[Part, ...], frozenset]] = field(default_factory=list)
    _redo: list[tuple[tuple[Part, ...], frozenset]] = field(default_factory=list)
    _editing: bool = False
    _batch: bool = False

    @classmethod
    def from_text(cls, text: str) -> MergeSession:
        return cls(_merge_text(_from_parsed(markers.parse(text))))

    # --- rendering -------------------------------------------------------------------------------------------
    def _lines(self, pick) -> list[str]:
        out: list[str] = []
        for p in self.parts:
            out.extend(p.lines if isinstance(p, Text) else pick(p))
        return out

    def text(self) -> str:
        return "\n".join(self._lines(lambda h: h.rendered()))

    def shown_text(self) -> str:
        return "\n".join(self._lines(lambda h: h.shown()))

    @property
    def has_work(self) -> bool:
        """An unresolved part has a hand-edited middle that is not in the file (yet)."""
        return any(h.resolution is None and h.work is not None for h in self.hunks())

    def set_ancestors(self, found: Iterable[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]) -> None:
        """Base for display, by conflict — for parts whose markers lack it. `found` are parts (left, right, base) in
        order; common text between conflicts may sit in between as the same lines three times. A session conflict
        matches one part or a run of consecutive parts whose sides joined give exactly its side (Git merges nearby
        conflicts into one block in the working file). Without a match the part stays without a base. Not an undo
        step."""
        segs = [s for s in found if s[0] or s[1]]
        at = 0
        for i, p in enumerate(self.parts):
            if not isinstance(p, Hunk) or p.base is not None:
                continue
            for k in range(at, len(segs)):
                if segs[k][0] == segs[k][1]:               # a conflict does not start with common text
                    continue
                lf: tuple[str, ...] = ()
                rt: tuple[str, ...] = ()
                bs: tuple[str, ...] = ()
                hit = None
                for m in range(k, len(segs)):
                    lf, rt, bs = lf + segs[m][0], rt + segs[m][1], bs + segs[m][2]
                    if lf == p.left and rt == p.right:
                        hit = m
                        break
                    if p.left[:len(lf)] != lf or p.right[:len(rt)] != rt:
                        break
                if hit is not None and self._same_context(i, segs, k, hit):
                    self.parts[i] = replace(p, ancestor=bs)
                    at = hit + 1
                    break

    def _same_context(self, i: int, segs: list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]],
                      k: int, m: int) -> bool:
        """A match by side content is confirmed by the surroundings too: the common text right before and right after
        the part must equal the session's (up to `CONTEXT` lines). Without this a conflict lacking its own part would
        take the base of a later block among repeated equal blocks. Where the neighbor in the output with the base is a
        conflict (the user already resolved it into text in the session), that side is not compared."""
        for seg, part, tail in ((segs[k - 1] if k else None, self.parts[i - 1] if i else None, True),
                                (segs[m + 1] if m + 1 < len(segs) else None,
                                 self.parts[i + 1] if i + 1 < len(self.parts) else None, False)):
            if seg is None or not seg[0] == seg[1] == seg[2]:   # not common text: the neighbor is a conflict
                continue
            if not isinstance(part, Text):
                return False                               # the output has common text here, the session does not
            n = min(CONTEXT, len(seg[0]), len(part.lines))
            if n and (seg[0][-n:] != part.lines[-n:] if tail else seg[0][:n] != part.lines[:n]):
                return False
        return True

    def left_text(self) -> str:
        return "\n".join(self._lines(lambda h: h.left))

    def right_text(self) -> str:
        return "\n".join(self._lines(lambda h: h.right))

    def base_text(self) -> str | None:
        """The base version from the markers (diff3); None if the markers do not contain it."""
        hs = self.hunks()
        if not hs or any(h.base is None for h in hs):
            return None
        return "\n".join(self._lines(lambda h: h.base or ()))

    def hunks(self) -> list[Hunk]:
        return [p for p in self.parts if isinstance(p, Hunk)]

    def regions(self, side: str) -> list[Region]:
        """Ranges of the conflict blocks in column `side` (`left` | `right` | `result`); lines count from 1."""
        pick = {"left": lambda h: h.left, "right": lambda h: h.right, "result": lambda h: h.shown()}[side]
        out: list[Region] = []
        line, idx = 1, 0
        for p in self.parts:
            if isinstance(p, Text):
                line += len(p.lines)
                continue
            n = len(pick(p))
            out.append(Region(idx, line, line + n - 1, p.resolution is not None))
            line += n
            idx += 1
        return out

    @property
    def unresolved_count(self) -> int:
        return sum(1 for h in self.hunks() if h.resolution is None)

    def _hunk_pos(self, n: int) -> int:
        seen = -1
        for i, p in enumerate(self.parts):
            if isinstance(p, Hunk):
                seen += 1
                if seen == n:
                    return i
        raise IndexError(n)

    # --- actions ---------------------------------------------------------------------------------------------
    def _snap(self) -> tuple[tuple[Part, ...], frozenset]:
        return tuple(self.parts), self.skipped

    def _push(self) -> None:
        if self._batch:
            return
        self._undo.append(self._snap())
        del self._undo[:-MAX_UNDO]
        self._redo.clear()

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Several actions as one undo step; no step without a change. A nested call is part of the outer one."""
        if self._batch:
            yield
            return
        before = self._snap()
        redo = list(self._redo)
        self._push()
        self._batch = True
        try:
            yield
        finally:
            self._batch = False
            self._editing = False
            if self._snap() == before and self._undo and self._undo[-1] == before:
                self._undo.pop()
                self._redo = redo

    def resolve(self, n: int, how: str) -> None:
        """Resolve conflict `n` the way `how` (one of `HOWS`); the previous state goes onto the undo stack."""
        if how not in HOWS:
            raise ValueError(how)
        i = self._hunk_pos(n)
        self._push()
        self._editing = False
        self.parts[i] = replace(self.parts[i], resolution=how, manual=(),  # type: ignore[type-var]
                                ignored=frozenset())

    def apply_side(self, n: int, side: str) -> str | None:
        """The arrow next to a conflict: takes the side into the result. If the other side is already used, appends this
        side after it (order = click order). Returns the new resolution, or None if the side is already in the
        result."""
        if side not in ("left", "right"):
            raise ValueError(side)
        current = self.hunks()[n].resolution
        other = "right" if side == "left" else "left"
        if current is None or current == "manual":
            how = side
        elif current == other:
            how = "both_lr" if side == "right" else "both_rl"
        else:
            return None
        self.resolve(n, how)
        return how

    def ignore_side(self, n: int, side: str) -> bool:
        """"×" next to a conflict: the side is not used. When both are rejected, the part is resolved with what is in
        the middle."""
        if side not in ("left", "right"):
            raise ValueError(side)
        i = self._hunk_pos(n)
        h = self.parts[i]
        assert isinstance(h, Hunk)
        if h.resolution is not None or side in h.ignored:
            return False
        self._push()
        self._editing = False
        if h.ignored:
            self.parts[i] = replace(h, resolution="manual", manual=h.shown(), ignored=frozenset())
        else:
            self.parts[i] = replace(h, ignored=frozenset({side}))
        return True

    def skip_change(self, side: str, start: int, end: int) -> bool:
        """"×" next to a non-conflicting change: do not take it (a range in the side pane, which does not change)."""
        key = (side, start, end)
        if key in self.skipped:
            return False
        self._push()
        self._editing = False
        self.skipped = self.skipped | {key}
        return True

    def auto_resolve(self) -> int:
        """Resolve simple conflicts (`auto.merge`); leave the rest untouched. Returns the number resolved; one step."""
        done = 0
        with self.batch():
            for i, h in enumerate(self.parts):
                if not isinstance(h, Hunk) or h.resolution is not None or h.work is not None or h.ignored:
                    continue
                merged = auto.merge(h.origin, h.left, h.right)
                if merged is None:
                    continue
                how = "left" if merged == h.left else "right" if merged == h.right else "manual"
                self.parts[i] = replace(h, resolution=how, manual=merged if how == "manual" else ())
                done += 1
        return done

    def replace_lines(self, start: int, end: int, lines: list[str] | tuple[str, ...]) -> bool:
        """Replaces middle lines [start, end) (e.g. taking a non-conflicting change) as one undo step."""
        current = self.shown_text().split("\n")
        self._editing = False
        changed = self.apply_edit("\n".join(current[:start] + list(lines) + current[end:]))
        self._editing = False
        return changed

    def reset(self, n: int) -> None:
        """Returns conflict `n` to the unresolved state (also discards manual changes); the step goes onto the undo
        stack."""
        i = self._hunk_pos(n)
        self._push()
        self._editing = False
        self.parts[i] = replace(self.parts[i], resolution=None, manual=(), work=None,  # type: ignore[type-var]
                                ignored=frozenset())

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> bool:
        """Undo the last change; `False` if there is none."""
        if not self._undo:
            return False
        self._redo.append(self._snap())
        parts, self.skipped = self._undo.pop()
        self.parts = list(parts)
        self._editing = False
        return True

    def redo(self) -> bool:
        """Redo the undone change; `False` if there is none."""
        if not self._redo:
            return False
        self._undo.append(self._snap())
        parts, self.skipped = self._redo.pop()
        self.parts = list(parts)
        self._editing = False
        return True

    # --- manual editing of the result ------------------------------------------------------------------------
    def apply_edit(self, new_text: str) -> bool:
        """Maps the user's edit of the middle back into parts. Returns False if the text did not change.

        Text stays text, a resolved conflict becomes manually resolved, an unresolved one gets a manual middle and stays
        unresolved. An edit across several parts keeps all conflicts: the first part hit gets the new content."""
        old = self.shown_text().split("\n")
        new = new_text.split("\n")
        if old == new:
            return False
        p = 0
        while p < len(old) and p < len(new) and old[p] == new[p]:
            p += 1
        s = 0
        while s < len(old) - p and s < len(new) - p and old[len(old) - 1 - s] == new[len(new) - 1 - s]:
            s += 1
        old_end = len(old) - s                     # changed range of the old lines: [p, old_end)
        added = new[p:len(new) - s]
        spans: list[tuple[int, int]] = []
        pos = 0
        for part in self.parts:
            n = len(part.lines if isinstance(part, Text) else part.shown())
            spans.append((pos, pos + n))
            pos += n
        if p == old_end:                           # a pure insertion: into text rather than into a conflict
            at = [i for i, (a, b) in enumerate(spans) if a <= p <= b]
            pick = ([i for i in at if isinstance(self.parts[i], Text)]
                    or [i for i in at if spans[i][1] > spans[i][0]] or at)[:1]
        else:
            pick = [i for i, (a, b) in enumerate(spans) if a < old_end and b > p]
        if not self._editing:
            self._push()
        self._editing = True
        if not pick:                               # no parts the edit could rest on
            self.parts = _merge_text([Text(tuple(new))])
            return True
        for i in pick:
            part = self.parts[i]
            a = spans[i][0]
            lines = list(part.lines if isinstance(part, Text) else part.shown())
            content = tuple(lines[:max(0, p - a)] + (added if i == pick[0] else []) + lines[max(0, old_end - a):])
            if isinstance(part, Text):
                self.parts[i] = Text(content)
            elif part.resolution is None:               # back to base = no manual middle (wand does not skip it)
                self.parts[i] = replace(part, work=None if content == (part.origin or ()) else content)
            else:
                self.parts[i] = replace(part, resolution="manual", manual=content)
        self.parts = _merge_text(self.parts)
        return True
