"""Reading `.editorconfig`: properties that apply to a project file (the editor takes the indentation from them).

Files are searched from the file's folder up to the project root (never above it); the search stops at `root = true`.
A nearer file wins over a farther one, and within a file a later section wins over an earlier one. Only reads disk."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

NAME = ".editorconfig"
MAX_BYTES = 256_000
_RANGE = re.compile(r"\{(-?\d+)\.\.(-?\d+)\}")
_MAX_RANGE = 1000
_MAX_WILDCARDS = 4

Section = tuple[str, dict[str, str]]


def _balanced(pattern: str) -> bool:
    depth, i = 0, 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def _translate(pattern: str) -> str:
    """EditorConfig pattern → regular expression: `*`, `**`, `?`, `[…]`, `[!…]`, `{a,b}`, `{1..3}`, escape `\\`."""
    out: list[str] = []
    braces = _balanced(pattern)
    depth, i, n = 0, 0, len(pattern)
    while i < n:
        c = pattern[i]
        i += 1
        if c == "\\" and i < n:
            out.append(re.escape(pattern[i]))
            i += 1
        elif c == "*":
            if i < n and pattern[i] == "*":
                start = i - 1
                i += 1
                if i < n and pattern[i] == "/" and (start == 0 or pattern[start - 1] == "/"):
                    out.append("(?:.*/)?")       # `**/` also covers zero folders
                    i += 1
                else:
                    out.append(".*")
            else:
                out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            end = pattern.find("]", i + 1)
            body = pattern[i:end] if end != -1 else ""
            negate = body[:1] in ("!", "^")
            chars = body[1:] if negate else body
            if not chars or "/" in chars:
                out.append(r"\[")
            else:
                chars = chars.replace("\\", "\\\\").replace("[", "\\[").replace("^", "\\^")
                out.append(f"[{'^' if negate else ''}{chars}]")
                i = end + 1
        elif c == "{" and braces:
            m = _RANGE.match(pattern, i - 1)
            if m and abs(int(m[2]) - int(m[1])) <= _MAX_RANGE:
                lo, hi = sorted((int(m[1]), int(m[2])))
                out.append("(?:" + "|".join(str(k) for k in range(lo, hi + 1)) + ")")
                i = m.end()
            else:
                out.append("(?:")
                depth += 1
        elif c == "," and depth:
            out.append("|")
        elif c == "}" and depth:
            out.append(")")
            depth -= 1
        else:
            out.append(re.escape(c))
    return "".join(out)


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str] | None:
    if pattern.startswith("/"):
        regex = _translate(pattern[1:])
    elif "/" in pattern:
        regex = _translate(pattern)
    else:
        regex = "(?:.*/)?" + _translate(pattern)      # a pattern without `/` applies to a name at any depth
    if regex.count("*") > _MAX_WILDCARDS:           # many `*` = endless backtracking; .editorconfig is foreign content
        return None
    try:
        return re.compile(regex)
    except re.error:
        return None


def matches(pattern: str, rel: str) -> bool:
    """Whether a section pattern covers the file; `rel` is a path with `/` relative to the folder of `.editorconfig`."""
    compiled = _compile(pattern)
    return compiled is not None and compiled.fullmatch(rel) is not None


def _parse(path: Path) -> tuple[bool, list[Section]] | None:
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_BYTES)
    except OSError:
        return None
    is_root = False
    sections: list[Section] = []
    current: dict[str, str] | None = None
    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        if s[0] == "[" and s[-1] == "]" and len(s) > 2:
            current = {}
            sections.append((s[1:-1], current))
            continue
        key, sep, value = s.partition("=")
        key, value = key.strip().lower(), value.strip().lower()
        if not sep or not key:
            continue
        if current is None:
            if key == "root":
                is_root = value == "true"
        else:
            current[key] = value
    return is_root, sections


def properties(path: Path, root: Path) -> dict[str, str]:
    """Properties (lowercase keys and values) that apply to `path`; empty if not inside `root` or there are no files."""
    try:
        path, root = path.resolve(), root.resolve()
        path.relative_to(root)
    except (OSError, ValueError):
        return {}
    found: list[tuple[Path, list[Section]]] = []
    folder = path.parent
    while True:
        parsed = _parse(folder / NAME)
        if parsed is not None:
            found.append((folder, parsed[1]))
            if parsed[0]:
                break
        if folder == root or folder.parent == folder:
            break
        folder = folder.parent
    props: dict[str, str] = {}
    for folder, sections in reversed(found):
        rel = path.relative_to(folder).as_posix()
        for pattern, pairs in sections:
            if matches(pattern, rel):
                props.update(pairs)
    return props
