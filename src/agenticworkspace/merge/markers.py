"""Parsing Git conflict markers (`<<<<<<<`, `|||||||`, `=======`, `>>>>>>>`) into parts.

Text always uses LF line ends (as in `core.textio`). Unclosed blocks stay plain text."""
from __future__ import annotations

from dataclasses import dataclass

START, BASE, MID, END = "<<<<<<<", "|||||||", "=======", ">>>>>>>"


@dataclass(frozen=True)
class TextPart:
    lines: tuple[str, ...]


@dataclass(frozen=True)
class ConflictPart:
    """A conflict block between the `<<<<<<<` and `>>>>>>>` markers: both sides, an optional base (diff3) and the marker
    labels."""
    left: tuple[str, ...]
    right: tuple[str, ...]
    left_label: str = ""
    right_label: str = ""
    base: tuple[str, ...] | None = None
    base_label: str = ""


Part = TextPart | ConflictPart


def _is(line: str, marker: str) -> bool:
    return line == marker or line.startswith(marker + " ")


def _label(line: str, marker: str) -> str:
    return line[len(marker):].strip()


def parse_lines(lines: list[str]) -> list[Part]:
    """Splits lines into text and conflict blocks; an incomplete block stays text."""
    parts: list[Part] = []
    buf: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        if _is(lines[i], START):
            block = _read_block(lines, i)
            if block is not None:
                conflict, nxt = block
                if buf:
                    parts.append(TextPart(tuple(buf)))
                    buf = []
                parts.append(conflict)
                i = nxt
                continue
        buf.append(lines[i])
        i += 1
    if buf:
        parts.append(TextPart(tuple(buf)))
    return parts


def _read_block(lines: list[str], start: int) -> tuple[ConflictPart, int] | None:
    left: list[str] = []
    base: list[str] | None = None
    base_label = ""
    right: list[str] = []
    stage = "left"
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if stage == "left" and _is(line, BASE):
            base, stage, base_label = [], "base", _label(line, BASE)
        elif stage in ("left", "base") and line == MID:
            stage = "right"
        elif stage == "right" and _is(line, END):
            return ConflictPart(tuple(left), tuple(right), _label(lines[start], START), _label(line, END),
                                tuple(base) if base is not None else None, base_label), j + 1
        elif _is(line, START):
            return None                                     # nested start → the block is not valid
        else:
            {"left": left, "right": right}.get(stage, base if base is not None else left).append(line)
    return None


def parse(text: str) -> list[Part]:
    return parse_lines(text.split("\n"))


def marker_lines(text: str) -> list[int]:
    """Line numbers (from 1) with conflict markers that belong to a closed block."""
    lines = text.split("\n")
    out: list[int] = []
    i = 0
    while i < len(lines):
        if _is(lines[i], START) and _read_block(lines, i) is not None:
            _, nxt = _read_block(lines, i)  # type: ignore[misc]
            out.extend(k + 1 for k in range(i, nxt) if _is(lines[k], START) or _is(lines[k], BASE)
                       or lines[k] == MID or _is(lines[k], END))
            i = nxt
        else:
            i += 1
    return out


def has_markers(text: str) -> bool:
    return bool(marker_lines(text))
