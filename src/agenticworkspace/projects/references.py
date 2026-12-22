"""References to a file or folder for Refactor › Rename: a text search for the name across the project and a
preselection of the matches that surely refer to exactly this item (paths, aliases, Markdown links, Python imports).

No language understanding: a match is an occurrence of the whole name; only the ones that resolve to the target are
preselected. All preselected ones are always kept; the limit `OTHER_LIMIT` applies only to unselected ones (bare
occurrences of the name)."""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass

from agenticworkspace.core import proc, textio
from agenticworkspace.projects import fileops, service, tree
from agenticworkspace.projects.service import ProjectContext

OTHER_LIMIT = 1000
MAX_BYTES = 1_000_000
ALIASES = ("~", "@", "#", "~~", "@@")
_GREP_TIMEOUT = 30
_LEFT = re.compile(r"[\w.\-$~@#/]")
_RIGHT = re.compile(r"[\w.\-$/]")
_WORD = re.compile(r"\w")
_FROM = re.compile(r"^\s*from\s+(\.*)([\w.]*)\s+import\b(.*)$")
_IMPORT = re.compile(r"^\s*import\s+(.*)$")
_FROM_NAME = re.compile(r"(\w+)(?:\s+as\s+\w+)?")
_IMPORT_NAME = re.compile(r"([\w.]+)(?:\s+as\s+\w+)?")


@dataclass(frozen=True)
class Ref:
    """A reference to the renamed file or folder in one line: position, old and new text, preselection."""
    rel_path: str
    line: int                   # od 1
    start: int                  # offset in the line; old == text[start:end]
    end: int
    old: str
    new: str
    text: str                   # the whole line
    selected: bool              # preselected (a reference to exactly this item)


@dataclass(frozen=True)
class Found:
    """Result of the reference search: matches up to the limit, the number hidden and fingerprints of the files read."""
    refs: list[Ref]             # by (rel_path, line, start): all preselected + unselected up to the limit
    hidden: int                 # unselected over the limit
    fingerprints: dict[str, textio.Fingerprint]
    cancelled: bool = False


@dataclass(frozen=True)
class _PyItem:
    parts: list[str]            # P: dotted path up to the occurrence (inclusive)
    full: int                   # length of the whole dotted path (from X import y → len(X) + 1)
    dots: int                   # relative import: number of leading dots


# --- paths --------------------------------------------------------------------------------------------------------
def _resolve(file_rel: str, segments: list[str]) -> str | None:
    """A relative path from the folder of the file with the reference; `..` above the root → None."""
    out = file_rel.split("/")[:-1]
    for seg in segments:
        if seg in ("", "."):
            continue
        if seg == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(seg)
    return "/".join(out)


def _path_selected(line: str, pos: int, file_rel: str, target_rel: str, is_dir: bool, stem: str, ext: str) -> bool:
    ts = pos
    while ts > 0 and _LEFT.match(line[ts - 1]):
        ts -= 1
    te = pos + len(stem)
    while te < len(line) and _RIGHT.match(line[te]):
        te += 1
    token = line[ts:te].rstrip(".")
    segments = token.split("/")
    k, off = None, ts
    for idx, seg in enumerate(segments):
        if off == pos:
            k = idx
            break
        off += len(seg) + 1
    if k is None:
        return False
    seg = segments[k]
    if is_dir:
        if seg != stem:
            return False
    elif k != len(segments) - 1 or seg not in (stem, stem + ext):
        return False
    bare_target = target_rel[:-len(ext)] if (ext and seg == stem) else target_rel
    if token.startswith(("./", "../")) or line[max(ts - 2, 0):ts] == "](":
        return _resolve(file_rel, segments[:k + 1]) == bare_target
    if k < 1:
        return False
    if segments[0] in ALIASES or segments[0] == "":
        parts = segments[1:k + 1]
    elif any(s in ("", ".", "..") for s in segments[:k + 1]):
        return False
    else:
        parts = segments[:k + 1]
    want = bare_target.split("/")
    return len(parts) <= len(want) and want[-len(parts):] == parts


# --- Python ------------------------------------------------------------------------------------------------------
def _segments(text: str, offset: int) -> list[tuple[int, str]]:
    out, pos = [], offset
    for seg in text.split("."):
        out.append((pos, seg))
        pos += len(seg) + 1
    return out


def _names(items: dict[int, _PyItem], text: str, offset: int, module: list[str], dots: int) -> None:
    for match in _FROM_NAME.finditer(text):
        items[offset + match.start(1)] = _PyItem([*module, match.group(1)], len(module) + 1, dots)


def _python_items(lines: list[str]) -> list[dict[int, _PyItem]]:
    """For each line: the offset where the name starts in an import → the dotted path up to it."""
    result: list[dict[int, _PyItem]] = []
    cont: tuple[int, list[str]] | None = None       # from X import ( … continues
    for line in lines:
        items: dict[int, _PyItem] = {}
        code = line.split("#", 1)[0]
        if cont is not None:
            body = code.split(")", 1)[0]
            _names(items, body, 0, cont[1], cont[0])
            if ")" in code:
                cont = None
        elif match := _FROM.match(code):
            dots, module_text, rest = len(match.group(1)), match.group(2), match.group(3)
            module = module_text.split(".") if module_text else []
            if module_text:
                for k, (pos, _seg) in enumerate(_segments(module_text, match.start(2))):
                    items[pos] = _PyItem(module[:k + 1], len(module) + 1, dots)
            _names(items, rest.split(")", 1)[0], match.start(3), module, dots)
            if "(" in rest and ")" not in rest:
                cont = (dots, module)
        elif match := _IMPORT.match(code):
            for name in _IMPORT_NAME.finditer(match.group(1)):
                dotted = name.group(1).split(".")
                for k, (pos, _seg) in enumerate(_segments(name.group(1), match.start(1) + name.start(1))):
                    items[pos] = _PyItem(dotted[:k + 1], len(dotted), 0)
        result.append(items)
    return result


def _python_selected(item: _PyItem, file_rel: str, module: list[str], is_dir: bool) -> bool:
    if item.dots:
        base = file_rel.split("/")[:-1]
        up = item.dots - 1
        if up > len(base):
            return False
        return base[:len(base) - up] + item.parts == module
    n = len(item.parts)
    if is_dir:
        return item.full >= 2 and module[-n:] == item.parts
    return n >= 2 and module[-n:] == item.parts


# --- search -------------------------------------------------------------------------------------------------------
def scan_text(text: str, file_rel: str, target_rel: str, is_dir: bool, new_name: str) -> list[Ref]:
    """Occurrences of the target's name in text (lines separated by `\\n`) with replacement and preselection; reads no
    disk."""
    stem, ext = fileops.split_name(target_rel.rpartition("/")[2], is_dir)
    new_stem, new_ext = fileops.split_name(new_name, is_dir)
    pattern = re.compile(rf"(?<![\w\-$]){re.escape(stem)}(?![\w\-$])")
    lines = text.split("\n")
    module: list[str] | None = None
    if file_rel.endswith((".py", ".pyi")):
        if is_dir:
            module = target_rel.split("/")
        elif target_rel.endswith(".py"):
            module = target_rel[:-3].split("/")
    py_items = _python_items(lines) if module is not None else []
    refs: list[Ref] = []
    for idx, line in enumerate(lines):
        for match in pattern.finditer(line):
            pos, end = match.start(), match.end()
            old, new = stem, new_stem
            if (not is_dir and ext and ext != new_ext and line[end:end + len(ext)] == ext
                    and not _WORD.match(line[end + len(ext):end + len(ext) + 1])):
                old, new = stem + ext, new_stem + new_ext
            if old == new:
                continue
            selected = _path_selected(line, pos, file_rel, target_rel, is_dir, stem, ext)
            if not selected and module is not None:
                item = py_items[idx].get(pos)
                selected = item is not None and item.parts[-1] == stem and _python_selected(
                    item, file_rel, module, is_dir)
            refs.append(Ref(file_rel, idx + 1, pos, pos + len(old), old, new, line, selected))
    return refs


def _excluded(rel: str, excluded: frozenset[str]) -> bool:
    return any(part in excluded for part in rel.split("/")[:-1])


def candidate_files(ctx: ProjectContext, needle: str) -> list[str]:
    """Project files that contain `needle` (case-sensitive). Git: `git grep` (honors `.gitignore`)."""
    excluded = service.excluded_dirs(ctx)
    if ctx.is_git:
        argv, cwd, env = ctx.env.wrap(
            ["git", "grep", "-l", "-I", "-F", "-z", "--untracked", "--no-color", "-e", needle, "--"], str(ctx.root))
        result = proc.get_runner().run(argv, cwd=cwd, env=env or None, timeout=_GREP_TIMEOUT)
        if result.code == 1:
            return []
        if result.code == 0:
            names = result.stdout.decode("utf-8", errors="replace").split("\0")
            return sorted(rel for rel in names if rel and not _excluded(rel, excluded))
    found: list[str] = []
    for rel in tree.project_files(ctx):
        try:
            if needle in textio.read_text(tree.safe_join(ctx, rel), max_bytes=MAX_BYTES).text:
                found.append(rel)
        except (textio.NotText, OSError, ValueError):
            continue
    return found


def find_references(ctx: ProjectContext, rel: str, is_dir: bool, new_name: str,
                    state: dict | None = None) -> Found:
    """All references to `rel` across the project. `state`: `total`/`done` for progress, `cancel` (set by the caller)
    to cancel."""
    state = {} if state is None else state
    if state.get("cancel"):
        return Found([], 0, {}, cancelled=True)
    stem = fileops.split_name(rel.rpartition("/")[2], is_dir)[0]
    files = candidate_files(ctx, stem)
    state["total"], state["done"] = len(files), 0
    selected: list[Ref] = []
    others: list[Ref] = []
    hidden = 0
    fingerprints: dict[str, textio.Fingerprint] = {}
    for file_rel in files:
        if state.get("cancel"):
            return Found([], 0, {}, cancelled=True)
        try:
            text_file = textio.read_text(tree.safe_join(ctx, file_rel), max_bytes=MAX_BYTES)
        except (textio.NotText, OSError, ValueError):
            state["done"] += 1
            continue
        refs = scan_text(text_file.text, file_rel, rel, is_dir, new_name)
        if refs and text_file.fingerprint is not None:
            fingerprints[file_rel] = text_file.fingerprint
        for ref in refs:
            if ref.selected:
                selected.append(ref)
            elif len(others) < OTHER_LIMIT:
                others.append(ref)
            else:
                hidden += 1
        state["done"] += 1
    refs = sorted(selected + others, key=lambda r: (r.rel_path, r.line, r.start))
    return Found(refs, hidden, fingerprints)


def _apply_file(ctx: ProjectContext, path_rel: str, refs: list[Ref], expected: textio.Fingerprint | None) -> bool:
    path = tree.safe_join(ctx, path_rel)
    text_file = textio.read_text(path, max_bytes=MAX_BYTES)
    current = text_file.fingerprint
    if expected is None or current is None or (current.sha1, current.size) != (expected.sha1, expected.size):
        return False
    lines = text_file.text.split("\n")
    for ref in sorted(refs, key=lambda r: (r.line, r.start), reverse=True):
        idx = ref.line - 1
        if idx >= len(lines) or lines[idx][ref.start:ref.end] != ref.old:
            return False
        lines[idx] = lines[idx][:ref.start] + ref.new + lines[idx][ref.end:]
    body, like = "\n".join(lines), text_file
    if text_file.mixed_eol:                 # each line keeps its own ending, otherwise unrelated lines would change too
        ends = textio.line_endings(path, current)
        if ends is None or len(ends) != len(lines) - 1:
            return False
        body = "".join(line + end for line, end in zip(lines, [*ends, ""], strict=True))
        like = dataclasses.replace(text_file, eol="\n")
    textio.write_text(path, body, like, expect=current)
    return True


def apply(ctx: ProjectContext, refs: list[Ref], fingerprints: dict[str, textio.Fingerprint], old_rel: str,
          new_rel: str) -> list[str]:
    """Writes the chosen replacements (after renaming `old_rel` → `new_rel`); keeps encoding and line endings. A file
    that changed since the search stays wholly unchanged. Returns the files not updated (with the new path)."""
    by_file: dict[str, list[Ref]] = {}
    for ref in refs:
        by_file.setdefault(ref.rel_path, []).append(ref)
    failed: list[str] = []
    for rel, items in by_file.items():
        path_rel = fileops.remap(rel, old_rel, new_rel)
        try:
            ok = _apply_file(ctx, path_rel, items, fingerprints.get(rel))
        except (OSError, textio.ExternalChange, textio.NotText, ValueError):
            ok = False
        if not ok:
            failed.append(path_rel)
    return failed


def preview_parts(ref: Ref, width: int = 120) -> tuple[str, str, str, str]:
    """(before, old, new, after) for a preview row: `before` at most 50 characters, all together at most `width`."""
    before = ref.text[:ref.start].lstrip()
    if len(before) > 50:
        before = "…" + before[-50:]
    after = ref.text[ref.end:]
    room = width - len(before) - len(ref.old) - len(ref.new)
    if len(after) > room:
        after = after[:room - 1] + "…" if room >= 1 else ""
    return before, ref.old, ref.new, after
