"""Simple conflicts: a three-way merge of one conflict group without guessing.

Resolvable when both sides are equal, when only one changed against the base, or when the changes of both sides do
not overlap or touch at the word level (like "Resolve Simple Conflicts" in JetBrains)."""
from __future__ import annotations

import difflib
import re

_TOKEN = re.compile(r"\w+|\s+|[^\w\s]")
MAX_TOKENS = 1500           # above this no word-level merge (difflib is quadratic: 2000 tokens ≈ 0.4 s)

Lines = tuple[str, ...]


def _changes(base: list[str], side: list[str]) -> list[tuple[int, int, tuple[str, ...]]]:
    ops = difflib.SequenceMatcher(None, base, side, autojunk=False).get_opcodes()
    return [(i1, i2, tuple(side[j1:j2])) for tag, i1, i2, j1, j2 in ops if tag != "equal"]


def _tokens(lines: Lines) -> list[str]:
    """Tokens of a text in which every line ends with a line end: so "no lines" (no tokens) differs from "one empty
    line" (one token) and the merged text splits back into lines unambiguously."""
    return _TOKEN.findall("".join(line + "\n" for line in lines))


def merge(base: Lines | None, left: Lines, right: Lines) -> Lines | None:
    """The merged content, or None if the conflict is real (or there is no base and the sides differ)."""
    if left == right:
        return left
    if base is None:
        return None
    if left == base:
        return right
    if right == base:
        return left
    b, lt, rt = (_tokens(x) for x in (base, left, right))
    if not b or max(len(b), len(lt), len(rt)) > MAX_TOKENS:
        return None
    cl, cr = _changes(b, lt), _changes(b, rt)
    for a1, a2, ra in cl:
        for b1, b2, rb in cr:
            if a1 <= b2 and b1 <= a2 and (a1, a2, ra) != (b1, b2, rb):
                return None                 # the changes overlap or touch
    out = list(b)
    for i1, i2, rep in sorted(set(cl) | set(cr), reverse=True):
        out[i1:i2] = rep
    text = "".join(out)
    if text and not text.endswith("\n"):
        # Safeguard: the last token of each side holds a line end, and the touching rule does not let the merge lose it.
        # Should that ever happen, the split below would silently drop the last line — a real conflict is better.
        return None
    return tuple(text.split("\n")[:-1])
