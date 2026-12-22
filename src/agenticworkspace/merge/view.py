"""Links between the Merge Tool panes (side ↔ result): which parts of the code belong together, and anchors for
synchronized scrolling.

Everything comes from actual differences, nothing is decorative:
- the side pane shows the actual version from Git (stage 2 or 3);
- the result is the session's middle column (`MergeSession.shown_text()`: text + conflict parts, unresolved as the
  base);
- the "side view" (V) is the result with every conflict part replaced by this side; difflib between the actual side
  (A) and V gives the line mapping A → V, and the session parts give V → result (R);
- the side's changes against the base (stage 1) are non-conflicting changes; "applied" means the same content is at
  the matching place in the result.

Lines count from 0, ranges are half-open [start, end)."""
from __future__ import annotations

import difflib
from dataclasses import dataclass
from functools import lru_cache

from agenticworkspace.merge.session import Hunk, MergeSession, Text

# above this the sides are not compared by lines (the pane shows the side from the markers, no changes): `build`
# runs in the event loop on every link recalculation, and difflib is slow with many repeated lines (measured:
# ~8000 lines ≈ 1 s first calculation, 0.2 s after an edit; about half of that at 5000)
MAX_LINES = 5000


@lru_cache(maxsize=8)
def _opcodes(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[tuple[str, int, int, int, int], ...]:
    """difflib opcodes, cached: base ↔ side does not change while editing, side ↔ view only when the result is edited
    (not when a conflict is selected or markers are toggled)."""
    if a == b:
        return (("equal", 0, len(a), 0, len(b)),)
    return tuple(difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes())


@dataclass(frozen=True)
class Link:
    """A link in the Merge gutter between a side section and the result: a conflict or a non-conflicting change, with
    its state."""
    id: str                     # "k3" = conflict 3, "s2" = the side's non-conflicting change no. 2 (opaque ids)
    kind: str                   # conflict | change
    index: int
    side: tuple[int, int]       # range in the side pane
    result: tuple[int, int]     # range in the result
    state: str                  # conflict: unresolved | ignored | used | other | manual ; change: applied | missing
    change: str = ""            # change: modified | added | deleted (against the base)


@dataclass(frozen=True)
class SideMap:
    """Mapping of one Merge side onto the result: links and anchors for synchronized scrolling."""
    side: str                   # left | right
    lines: int                  # number of lines in the side pane
    links: tuple[Link, ...]
    anchors: tuple[tuple[int, int], ...]     # (side line, result line), monotonic in both
    exact: bool                 # True = the pane shows the actual side from Git


@dataclass(frozen=True)
class _Seg:
    hunk: int | None            # conflict number, or None for text
    v0: int
    v1: int
    r0: int
    r1: int


def _segments(session: MergeSession, side: str) -> list[_Seg]:
    out: list[_Seg] = []
    v = r = k = 0
    for p in session.parts:
        if isinstance(p, Text):
            n = len(p.lines)
            out.append(_Seg(None, v, v + n, r, r + n))
            v, r = v + n, r + n
            continue
        assert isinstance(p, Hunk)
        nv, nr = len(p.left if side == "left" else p.right), len(p.shown())
        out.append(_Seg(k, v, v + nv, r, r + nr))
        v, r, k = v + nv, r + nr, k + 1
    return out


def _state(h: Hunk, side: str) -> str:
    if h.resolution is None:
        return "ignored" if side in h.ignored else "unresolved"
    if h.resolution == "manual":
        return "manual"
    used = side in h.resolution or h.resolution.startswith("both")
    return "used" if used else "other"


class _Map:
    """Maps line bounds A → B by difflib opcodes (equal → exact, otherwise → proportional)."""

    def __init__(self, ops: list[tuple[str, int, int, int, int]], len_a: int, len_b: int) -> None:
        self.ops, self.len_a, self.len_b = ops, len_a, len_b

    def fwd(self, a: int) -> int:
        for tag, i1, i2, j1, j2 in self.ops:
            if i1 <= a < i2 or (a == i2 and i2 == self.len_a):
                if tag == "equal":
                    return j1 + (a - i1)
                return j1 + round((a - i1) * (j2 - j1) / max(i2 - i1, 1))
            if a == i1 == i2:                       # an insertion at this point
                return j1
        return self.len_b

    def back(self, b: int) -> int:
        for tag, i1, i2, j1, j2 in self.ops:
            if j1 <= b < j2 or (b == j2 and j2 == self.len_b):
                if tag == "equal":
                    return i1 + (b - j1)
                return i1 + round((b - j1) * (i2 - i1) / max(j2 - j1, 1))
            if b == j1 == j2:
                return i1
        return self.len_a


def _v2r(segs: list[_Seg], v: int, total_r: int) -> int:
    """A line bound in the side view → a bound in the result (text exact, conflict proportional)."""
    for s in segs:
        if s.v0 <= v < s.v1:
            if s.hunk is None:
                return s.r0 + (v - s.v0)
            return s.r0 + round((v - s.v0) * (s.r1 - s.r0) / max(s.v1 - s.v0, 1))
    return total_r


def build(session: MergeSession, side: str, real: str | None, base: str | None) -> SideMap:
    """Links and anchors for one side. `real` = the actual side content (None → the pane shows the view from the
    markers)."""
    result_lines = session.shown_text().split("\n")
    total_r = len(result_lines)
    view = (session.left_text() if side == "left" else session.right_text()).split("\n")
    a = real.split("\n") if real is not None else view
    exact = real is not None and len(a) + len(view) <= 2 * MAX_LINES
    if not exact:
        a = view
    segs = _segments(session, side)
    ops = list(_opcodes(tuple(a), tuple(view)))
    av = _Map(ops, len(a), len(view))
    hunks = session.hunks()
    links: list[Link] = []
    conflict_spans: list[tuple[int, int]] = []
    for s in segs:
        if s.hunk is None:
            continue
        a0, a1 = av.back(s.v0), av.back(s.v1)
        conflict_spans.append((a0, a1))
        links.append(Link(f"k{s.hunk}", "conflict", s.hunk, (a0, max(a0, a1)), (s.r0, s.r1),
                          _state(hunks[s.hunk], side)))
    b = base.split("\n") if base is not None else []
    if exact and base is not None and len(b) <= MAX_LINES:
        n = 0
        for tag, b1, b2, j1, j2 in _opcodes(tuple(b), tuple(a)):
            if tag == "equal":
                continue
            if any(j1 < c1 and j2 > c0 or (j1 == j2 and c0 <= j1 <= c1) or (c0 == c1 and j1 <= c0 <= j2)
                   for c0, c1 in conflict_spans):
                continue                            # part of a conflict — the link is already a conflict link
            if (side, j1, j2) in session.skipped:   # rejected ("×"): no link, but the number keeps counting,
                n += 1                              # so the ids of the other changes stay the same
                continue
            v0, v1 = av.fwd(j1), av.fwd(j2)
            r0, r1 = _v2r(segs, v0, total_r), _v2r(segs, v1, total_r)
            in_text = all(s.hunk is None for s in segs if s.v0 < max(v1, v0 + 1) and s.v1 > v0)
            if tag == "delete":
                # a deletion on the side: applied when the deleted base lines are no longer at this point in the
                # result; otherwise the result range covers those lines so the arrow (replacing with `a[j1:j1]` =
                # nothing) removes them
                gone = b[b1:b2]
                present = result_lines[r0:r0 + len(gone)] == gone
                applied = in_text and not present
                if present:
                    r1 = r0 + len(gone)
            else:
                applied = in_text and a[j1:j2] == result_lines[r0:r1]
            change = {"replace": "modified", "insert": "added", "delete": "deleted"}[tag]
            links.append(Link(f"s{n}", "change", n, (j1, j2), (r0, max(r0, r1)),
                              "applied" if applied else "missing", change))
            n += 1
    links.sort(key=lambda k: (k.result[0], k.side[0]))
    return SideMap(side, len(a), tuple(links), _anchors(ops, segs, total_r, len(a), av), exact)


def apply_missing(session: MergeSession, real: dict[str, str | None], base: str | None) -> int:
    """Takes all missing non-conflicting changes of both sides into the middle (magic wand). Returns their number.

    Side by side: the links are recalculated for each side, and within a side the transfer goes bottom-up so the ranges
    of the upper changes stay valid. A change that reaches into a conflict part is not taken."""
    done = 0
    with session.batch():
        for side in ("left", "right"):
            text = real.get(side)
            if text is None:
                continue
            lines = text.split("\n")
            m = build(session, side, text, base)
            if not m.exact:
                continue
            spans = [(r.start - 1, r.end) for r in session.regions("result")]
            for k in sorted(m.links, key=lambda k: k.result[0], reverse=True):
                if k.kind != "change" or k.state != "missing":
                    continue
                r0, r1 = k.result
                if any(r0 < b and r1 > a for a, b in spans):
                    continue
                if session.replace_lines(r0, r1, lines[k.side[0]:k.side[1]]):
                    done += 1
    return done


def _anchors(ops, segs: list[_Seg], total_r: int, len_a: int, av: _Map) -> tuple[tuple[int, int], ...]:
    """Monotonic anchors (side line, result line) at the bounds of the opcodes and the session parts."""
    pts: set[tuple[int, int]] = {(0, 0), (len_a, total_r)}
    for _tag, i1, i2, j1, j2 in ops:
        pts.add((i1, _v2r(segs, j1, total_r)))
        pts.add((i2, _v2r(segs, j2, total_r)))
    for s in segs:
        a0, a1 = av.back(s.v0), av.back(s.v1)
        pts.add((a0, s.r0))
        pts.add((a1, s.r1))
    out: list[tuple[int, int]] = []
    for p in sorted(pts):
        if out and p[1] < out[-1][1]:
            continue                                # keeps it monotonic (proportional bounds)
        out.append(p)
    return tuple(out)


def side_lines(side_map: SideMap) -> dict[int, str]:
    """Line classes in the side pane (from 1) for decorations: conflict and non-conflicting changes."""
    out: dict[int, str] = {}
    for k in side_map.links:
        s0, s1 = k.side
        if k.kind == "conflict":
            cls = "aw-cm-cf" + (" aw-cm-cf--done" if k.state != "unresolved" else "")   # also a rejected side
            if k.state == "used":                   # an applied side: the tone of a resolved part of the result
                cls += " aw-cm-cf--used"
        else:
            cls = f"aw-cm-ch aw-cm-ch--{k.change}" + (" aw-cm-ch--applied" if k.state == "applied" else "")
        if s1 > s0:
            for n in range(s0, s1):
                out[n + 1] = cls
        else:                                       # a deletion on this side: a line above the next line
            line = min(s0 + 1, side_map.lines)
            out[line] = out.get(line, "") + (" aw-cm-gap-above" if s0 < side_map.lines else " aw-cm-gap-below")
    return out
