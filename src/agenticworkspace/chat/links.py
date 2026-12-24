"""Paths a chat reply mentions that a click may open: the accepted form (no disk access) and the check on disk.

A reply is untrusted text (prompt injection from a file or a web page), and the user follows its paths with a click,
so the gate is narrow: a path on a local drive that exists as a regular file or a folder. Network and device paths are
refused by their form alone — merely asking Windows whether `\\\\host\\share\\x` exists connects to that host and
offers it the user's credentials. A target is only ever shown (Explorer) or read (the editor), never started.
"""
from __future__ import annotations

import ntpath
import os
import re
import stat
import unicodedata
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass

MAX_CHARS = 1024
_BAD_CHARS = frozenset('<>"|?*')                        # not allowed in a Windows name (`?`, `*`: also wildcards)
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})   # control, format (zero width, direction), line separators
# a line after the path: `a.py:12`, `a.py:12:3`, `a.py:12-20`, `a.py#L12`, `a.py#L12-L20`
_LINE = re.compile(r"(?::(\d+)(?:-\d+)?(?::\d+)?|#L(\d+)(?:-L?\d+)?)$")
_DRIVE = re.compile(r"[A-Za-z]:[\\/]")
_GIT_BASH = re.compile(r"/([A-Za-z])/(.*)", re.DOTALL)      # `/c/Users/…` as Git Bash writes `C:\Users\…`
_FILE_URL_DRIVE = re.compile(r"/[A-Za-z]:")
# names Windows gives to devices in every folder, with any extension (`NUL`, `con.txt`; also `COM¹`, `LPT²` …)
_DEVICES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                      *(f"COM{n}" for n in "123456789¹²³"), *(f"LPT{n}" for n in "123456789¹²³")})
# the folders Windows names with a variable; nothing else from the environment gets into a path (`_expand`)
_FOLDER_VARS = frozenset({"APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "PUBLIC",
                          "PROGRAMDATA", "ALLUSERSPROFILE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
                          "COMMONPROGRAMFILES", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "ONEDRIVE"})
_VAR = re.compile(r"%([^%\\/:]+)%")
_LINK_TAGS = frozenset({stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT})   # a symbolic link, a junction
_HOPS_MAX = 16          # links followed for one path (links in a circle end here)


@dataclass(frozen=True)
class Target:
    """A checked target of a link: a full local path that existed as a file or a folder when it was checked."""

    path: str
    is_dir: bool
    line: int | None = None     # the line a file reference named (`a.py:12`)


def _odd(text: str) -> bool:
    """Characters a path a user may follow must not have: what opens is what is shown."""
    return any(ch in _BAD_CHARS or unicodedata.category(ch) in _BAD_CATEGORIES or (ch.isspace() and ch != " ")
               for ch in text)


def _from_file_url(text: str) -> str | None:
    """`file:///C:/x/a.txt` → `C:/x/a.txt` (with its `#L12`); a URL with a host is a network path."""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.netloc.lower() not in ("", "localhost") or parts.query:
        return None
    path = urllib.parse.unquote(parts.path)
    if _FILE_URL_DRIVE.match(path):
        path = path[1:]
    return f"{path}#{parts.fragment}" if parts.fragment else path


def _vetted(full: str) -> bool:
    """A normalized full path on a local drive whose every part is an ordinary name."""
    if not _DRIVE.match(full) or ":" in full[2:] or _odd(full) or len(full) > MAX_CHARS:
        return False
    for part in full[3:].split("\\"):
        # Windows drops a trailing dot or space of a name, and opens a device for a device name
        if part and (part[-1] in ". " or part.split(".")[0].rstrip(" ").upper() in _DEVICES):
            return False
    return True


def split_line(text: str) -> tuple[str, int | None]:
    """`a.py:12` → (`a.py`, 12); also `:12:3`, `:12-20`, `#L12` and `#L12-L20`. Text without a line stays whole; a
    line starts at 1, so `:0` names none."""
    found = _LINE.search(text)
    if found is None:
        return text, None
    return text[:found.start()], int(found.group(1) or found.group(2)) or None


def _expand(text: str) -> str:
    """`%APPDATA%\\x` with the folder the variable names — only for the folders Windows itself names this way. Any
    other variable stays as written: a reply must not be able to put a secret from the environment (a token) into a
    name that is then looked up on disk."""
    def value(found: re.Match[str]) -> str:
        name = found.group(1).upper()
        return os.environ.get(name, found.group()) if name in _FOLDER_VARS else found.group()

    return _VAR.sub(value, text)


def local_path(raw: str, cwd: str) -> tuple[str, int | None] | None:
    """Text from a reply → (full local path, line) by its form alone; None = not a path a click may follow. A relative
    path is under `cwd` (the chat's folder). No disk or network access."""
    text = raw.strip()
    if not text or len(text) > MAX_CHARS or _odd(text):
        return None
    if text[:5].lower() == "file:":
        text = _from_file_url(text) or ""
    text, line = split_line(text)
    if text == "~" or text[:2] in ("~/", "~\\"):
        text = ntpath.expanduser(text)
    if "%" in text:
        text = _expand(text)
    git_bash = _GIT_BASH.fullmatch(text)
    if git_bash is not None:
        text = f"{git_bash.group(1).upper()}:/{git_bash.group(2)}"
    if not text or (len(text) > 1 and text[0] in "\\/" and text[1] in "\\/"):
        return None                                     # a network or device path (`\\host\…`, `//host/…`, `\\?\…`)
    if _DRIVE.match(text):
        full = text
    elif text[0] in "\\/" or ":" in text:
        return None             # from the drive's root, on a drive without a folder (`C:x`), a protocol, a data stream
    else:
        full = ntpath.join(cwd, text)
    full = ntpath.normpath(full)
    return (full, line) if _vetted(full) else None


def _kind(path: str) -> bool | None:
    """True = a folder, False = a regular file, None = neither or gone."""
    try:
        mode = os.stat(path).st_mode
    except (OSError, ValueError):
        return None
    return True if stat.S_ISDIR(mode) else False if stat.S_ISREG(mode) else None


def _link_path(stored: str, folder: str) -> str | None:
    """The full local path that the stored target of a link names (`\\\\?\\C:\\x`, `C:\\x`, `..\\x` beside the link in
    `folder`); None when it leads anywhere else — `\\\\?\\UNC\\host\\…`, `\\\\host\\…`, a volume without a letter, a
    device, the root of the link's drive."""
    if stored[:4] in ("\\\\?\\", "\\??\\"):
        stored = stored[4:]
        if not _DRIVE.match(stored):
            return None
    if _DRIVE.match(stored):
        full = stored
    elif not stored or stored[0] in "\\/" or ":" in stored:
        return None
    else:
        full = ntpath.join(folder, stored)
    full = ntpath.normpath(full)
    return full if _vetted(full) else None


def _stays_local(path: str, plain: set[str]) -> bool:
    """Whether looking at `path` stays on the local drives. `os.stat` follows links, so a symbolic link in the chat's
    folder that leads to `\\\\host\\share` (a repository checked out with its symlinks) would send the look-up — and
    the user's credentials — to that host as soon as a reply naming a path under it is drawn, without any click. The
    path is therefore walked folder by folder: a link is read by itself (`lstat`, `readlink`), never looked through,
    and a target that is not a path on a local drive ends the walk. `plain` remembers the folders already seen not to
    be links (one check asks about many paths of the same folder)."""
    for _ in range(_HOPS_MAX):
        parts = [part for part in path[3:].split("\\") if part]
        current = path[:3]
        for n, part in enumerate(parts):
            current = ntpath.join(current, part)
            if current in plain:
                continue
            try:
                tag = getattr(os.lstat(current), "st_reparse_tag", 0)
            except (OSError, ValueError):
                return True             # nothing there: the look-up ends at this name by itself
            if tag not in _LINK_TAGS:
                plain.add(current)
                continue
            try:
                target = _link_path(os.readlink(current), ntpath.dirname(current))
            except (OSError, ValueError):
                target = None
            if target is None:
                return False
            path = ntpath.normpath(ntpath.join(target, *parts[n + 1:]))
            if not _vetted(path):
                return False
            break                       # the path behind the link is walked from its root
        else:
            return True
    return False


def resolve(candidates: Iterable[str], cwd: str) -> dict[str, Target | None]:
    """Each candidate text → its target, None when it is not a local path or nothing is there. Reads the disk: call it
    in a thread."""
    out: dict[str, Target | None] = {}
    plain: set[str] = set()
    for raw in candidates:
        spec = local_path(raw, cwd)
        is_dir = _kind(spec[0]) if spec is not None and _stays_local(spec[0], plain) else None
        out[raw] = None if spec is None or is_dir is None else Target(spec[0], is_dir, None if is_dir else spec[1])
    return out


def recheck(target: Target) -> Target | None:
    """The target as it is now (at the click): None when it is gone or no longer a file or a folder. The stored path
    is taken as a path, not as text from a reply. Reads the disk: call it in a thread."""
    if (not _vetted(target.path) or ntpath.normpath(target.path) != target.path
            or not _stays_local(target.path, set())):
        return None
    is_dir = _kind(target.path)
    return None if is_dir is None else Target(target.path, is_dir, None if is_dir else target.line)


def inside(root: str, path: str) -> str | None:
    """`path` relative to folder `root`, with "/" and the letter case as given; None when it is not under it."""
    try:
        rel = ntpath.relpath(path, root)
    except ValueError:              # another drive
        return None
    if rel in (".", "..") or rel.startswith("..\\"):
        return None
    return rel.replace("\\", "/")
