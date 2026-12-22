"""Project tree: lazy listing of one level, exclusions, file search, icons by type, safe path joining."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agenticworkspace.core import proc
from agenticworkspace.i18n import t
from agenticworkspace.projects import file_icons
from agenticworkspace.projects.service import ProjectContext, excluded_dirs


@dataclass(frozen=True)
class Entry:
    """A file tree row: name, relative path, folder or file, icon, excluded from search."""
    name: str
    rel_path: str           # always with `/`
    is_dir: bool
    icon: str
    excluded: bool


def icon_for(name: str, is_dir: bool = False) -> str:
    """Folder: single-color Lucide `folder`; file: a colored icon by name or extension (`fi-<icon>`, file_icons)."""
    if is_dir:
        return "folder"
    return file_icons.file_icon(name)


def safe_join(ctx: ProjectContext, rel_path: str) -> Path:
    """Absolute path inside the project root. Rejects (`ValueError`) absolute paths, `..`, symbolic links that lead
    outside and a path that cannot be resolved (WinError 448: Windows does not traverse a junction created by a
    non-administrator)."""
    raw = rel_path.replace("\\", "/")
    rel = raw.strip("/")
    pure = PurePosixPath(rel) if rel else PurePosixPath()
    if (raw.startswith("/") and rel) or pure.is_absolute() or ":" in rel or any(part == ".." for part in pure.parts):
        raise ValueError(t("tree.outside_project", path=rel_path))
    target = ctx.root.joinpath(*pure.parts)
    try:
        real_root = os.path.realpath(ctx.root)
        real = os.path.realpath(target)
    except OSError as exc:
        raise ValueError(t("tree.outside_project", path=rel_path)) from exc
    if os.path.commonpath([os.path.normcase(real_root), os.path.normcase(real)]) != os.path.normcase(real_root):
        raise ValueError(t("tree.outside_project", path=rel_path))
    return target


def list_dir(ctx: ProjectContext, rel_path: str = "") -> list[Entry]:
    """One level: folders first, then alphabetically (case-insensitive). An inaccessible folder → an empty list."""
    base = safe_join(ctx, rel_path)
    excluded = excluded_dirs(ctx)
    prefix = rel_path.replace("\\", "/").strip("/")
    entries: list[Entry] = []
    try:
        with os.scandir(base) as it:
            for item in it:
                try:
                    is_dir = item.is_dir()
                except OSError:
                    is_dir = False
                rel = f"{prefix}/{item.name}" if prefix else item.name
                entries.append(Entry(item.name, rel, is_dir, icon_for(item.name, is_dir),
                                     is_dir and item.name in excluded))
    except OSError:
        return []
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries


def _matches(path: str, tokens: list[str]) -> bool:
    low = path.lower()
    return all(token in low for token in tokens)


def _walk(ctx: ProjectContext, tokens: list[str], limit: int, excluded: frozenset[str]) -> list[str]:
    found: list[str] = []
    root = str(ctx.root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in excluded)
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        for name in sorted(filenames):
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if _matches(rel, tokens):
                found.append(rel)
                if len(found) >= limit:
                    return found
    return found


def _git_files(ctx: ProjectContext) -> list[str] | None:
    """`git ls-files -co --exclude-standard -z` in the project folder (no shell); None if Git is not usable."""
    if not ctx.is_git:
        return None
    argv, cwd, env = ctx.env.wrap(["git", "ls-files", "-co", "--exclude-standard", "-z"], str(ctx.root))
    result = proc.get_runner().run(argv, cwd=cwd, env=env or None, timeout=30)
    if result.code != 0:
        return None
    return [p for p in result.stdout.decode("utf-8", errors="replace").split("\0") if p]


@dataclass(frozen=True)
class Hit:
    """A text search match: file, line (from 1) and the line's text (shortened)."""
    rel_path: str
    line: int
    text: str


TEXT_MIN = 2                # a shorter text query would match almost everything
_TEXT_MAX_BYTES = 1_000_000
_TEXT_LINE = 200
_PER_FILE = 5
_GREP_TIMEOUT = 10
_EOL = re.compile(r"\r\n|\r|\n")


def project_files(ctx: ProjectContext) -> list[str]:
    """All project files (without excluded folders; in a Git repository without ignored ones), sorted by path."""
    excluded = excluded_dirs(ctx)
    files = _git_files(ctx)
    if files is None:
        return _walk(ctx, [], 50_000, excluded)
    return sorted(rel for rel in set(files) if not any(part in excluded for part in rel.split("/")[:-1]))


def find_files(ctx: ProjectContext, query: str, limit: int = 50, files: list[str] | None = None) -> list[str]:
    """File search for the "Search everywhere" dialog: every word must be in the path; matches in the file name first
    (the start of the name before the middle, shorter paths first). Matches only in the path (a folder name) show only
    when there are none in the name — otherwise e.g. "workspace" would list every file in the folder
    `agenticworkspace`. `files`: a list already read (`project_files`), so it is not read again on every keystroke."""
    tokens = [tok for tok in query.lower().replace("\\", "/").split() if tok]
    if not tokens:
        return []
    ranked: list[tuple[int, int, str]] = []
    for rel in (project_files(ctx) if files is None else files):
        if not _matches(rel, tokens):
            continue
        name = rel.rpartition("/")[2].lower()
        if name.startswith(tokens[0]):
            rank = 0
        elif all(tok in name for tok in tokens):
            rank = 1
        elif any(tok in name for tok in tokens):
            rank = 2
        else:
            rank = 3
        ranked.append((rank, len(rel), rel))
    ranked.sort()
    if ranked and ranked[0][0] < 3:
        ranked = [r for r in ranked if r[0] < 3]
    found: list[str] = []
    for _rank, _len, rel in ranked:
        if (ctx.root / rel).is_file():          # the Git index may list a deleted file
            found.append(rel)
            if len(found) >= limit:
                break
    return found


def parse_grep(out: str, excluded: frozenset[str], limit: int) -> list[Hit]:
    """Output of `git grep -n -z`: `path NUL line NUL text` (older Git: `path NUL line:text`)."""
    hits: list[Hit] = []
    for row in out.split("\n"):
        rel, sep, rest = row.partition("\0")
        number, sep2, text = rest.partition("\0")
        if not sep2:
            number, sep2, text = rest.partition(":")
        if not sep or not sep2 or not number.isdigit():
            continue
        if any(part in excluded for part in rel.split("/")[:-1]):
            continue
        hits.append(Hit(rel, int(number), text.strip()[:_TEXT_LINE]))
        if len(hits) >= limit:
            break
    return hits


def _scan_text(ctx: ProjectContext, needle: str, limit: int) -> list[Hit]:
    """Search without Git: text files up to 1 MB, case-insensitive."""
    hits: list[Hit] = []
    low = needle.lower()
    for rel in project_files(ctx):
        path = ctx.root / rel
        try:
            if path.stat().st_size > _TEXT_MAX_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:                # binary file
            continue
        in_file = 0
        # only line breaks as in Git and the editor (`splitlines` would also split on FF, U+2028 …)
        for number, line in enumerate(_EOL.split(data.decode("utf-8", errors="replace")), 1):
            if low in line.lower():
                hits.append(Hit(rel, number, line.strip()[:_TEXT_LINE]))
                in_file += 1
                if len(hits) >= limit:
                    return hits
                if in_file >= _PER_FILE:
                    break
    return hits


def find_text(ctx: ProjectContext, query: str, limit: int = 50) -> list[Hit]:
    """Search in file contents (literal, case-insensitive; at most five matches per file). In a Git repository
    `git grep` in the project environment (honors `.gitignore`, works in WSL too), otherwise reading from disk."""
    needle = query.strip()
    if len(needle) < TEXT_MIN:
        return []
    if ctx.is_git:
        argv, cwd, env = ctx.env.wrap(
            ["git", "grep", "-n", "-I", "-F", "-i", "-z", "--untracked", "--no-color", "-m", str(_PER_FILE),
             "-e", needle, "--"], str(ctx.root))
        result = proc.get_runner().run(argv, cwd=cwd, env=env or None, timeout=_GREP_TIMEOUT)
        if result.timed_out:                # repository too large: reading from disk would be even slower
            return []
        if result.code in (0, 1):           # 1 = no matches
            return parse_grep(result.stdout.decode("utf-8", errors="replace"), excluded_dirs(ctx), limit)
    return _scan_text(ctx, needle, limit)


def search_files(ctx: ProjectContext, query: str, limit: int = 300) -> list[str]:
    """Search by paths (every word of the query must be in the path). In a Git repository honors `.gitignore`."""
    tokens = [tok for tok in query.lower().split() if tok]
    excluded = excluded_dirs(ctx)
    files = _git_files(ctx)
    if files is None:
        return _walk(ctx, tokens, limit, excluded)
    found: list[str] = []
    for rel in sorted(set(files)):
        if any(part in excluded for part in rel.split("/")[:-1]):
            continue
        if _matches(rel, tokens) and (ctx.root / rel).is_file():
            found.append(rel)
            if len(found) >= limit:
                break
    return found
