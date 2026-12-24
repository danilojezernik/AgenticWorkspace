"""File operations on a project for the tree menu: name checks, `.git` protection, creating (New ›), renaming, the
file clipboard (copy/cut/paste), deleting (Recycle Bin or permanently), adding to `.gitignore`, showing in Explorer.

Pure functions over `ProjectContext`; every path goes through `tree.safe_join` (`ValueError` = a path outside the
project). `FileOpError` carries text for the user; `OSError` is a file system error (the interface adds "… failed").
In WSL, copying, moving between folders and permanent deletion run as commands in the project environment (they keep
execute permissions and symbolic links); creating, renaming in the same folder and writing stay in Python via UNC
paths."""
from __future__ import annotations

import html
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agenticworkspace import i18n, win_trash
from agenticworkspace.core import editorconfig, proc, textio
from agenticworkspace.i18n import t
from agenticworkspace.projects import service, tree
from agenticworkspace.projects.service import ProjectContext

_FORBIDDEN = set('<>:"\\|?*') | {chr(c) for c in range(32)}
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
             *(f"{dev}{i}" for dev in ("COM", "LPT") for i in (*range(1, 10), "¹", "²", "³"))}


class FileOpError(Exception):
    """The operation is not possible; the text (`str(exc)`) is for the user."""


class NameConflict(FileOpError):
    """The name already exists in the target folder; `suggestion` is a proposed new name."""

    def __init__(self, name: str, suggestion: str) -> None:
        super().__init__(exists_message(name))
        self.suggestion = suggestion


class SourceMissing(FileOpError):
    """The item (e.g. on the file clipboard) no longer exists."""

    def __init__(self, name: str) -> None:
        super().__init__(t("fileops.missing", name=name))


@dataclass(frozen=True)
class Clip:
    """The application's file clipboard (one item, not connected to the Windows clipboard)."""
    rel: str
    is_dir: bool
    mode: Literal["copy", "cut"]


@dataclass(frozen=True)
class NewKind:
    """An item of the New › submenu (a folder or a file kind) with a dialog title and a default extension."""
    key: str
    label_key: str          # item of the New › submenu (key in the catalog)
    title_key: str          # title of the name dialog (key in the catalog)
    ext: str                # added if the name lacks it
    is_dir: bool

    @property
    def label(self) -> str:
        return t(self.label_key)

    @property
    def title(self) -> str:
        return t(self.title_key)


NEW_KINDS: tuple[NewKind, ...] = (
    NewKind("file", "fileops.new.file", "fileops.new.file_title", "", False),
    NewKind("dir", "fileops.new.dir", "fileops.new.dir_title", "", True),
    NewKind("py", "fileops.new.py", "fileops.new.py_title", ".py", False),
    NewKind("pkg", "fileops.new.pkg", "fileops.new.pkg_title", "", True),
    NewKind("js", "fileops.new.js", "fileops.new.js_title", ".js", False),
    NewKind("ts", "fileops.new.ts", "fileops.new.ts_title", ".ts", False),
    NewKind("vue", "fileops.new.vue", "fileops.new.vue_title", ".vue", False),
    NewKind("html", "fileops.new.html", "fileops.new.html_title", ".html", False),
    NewKind("css", "fileops.new.css", "fileops.new.css_title", ".css", False),
    NewKind("md", "fileops.new.md", "fileops.new.md_title", ".md", False),
)

_VUE = '<script setup lang="ts">\n</script>\n\n<template>\n</template>\n'
_HTML = ('<!doctype html>\n<html lang="{lang}">\n<head>\n  <meta charset="utf-8">\n  <title>{title}</title>\n</head>\n'
         '<body>\n</body>\n</html>\n')


# --- paths and names ---------------------------------------------------------------------------------------------
def is_protected(rel: str) -> bool:
    """`.git` and everything in it (case-insensitive — Windows)."""
    return any(part.casefold() == ".git" for part in rel.replace("\\", "/").split("/"))


def under(rel: str, prefix: str) -> bool:
    return prefix == "" or rel == prefix or rel.startswith(prefix + "/")


def remap(rel: str, old: str, new: str) -> str:
    """The path after moving or renaming `old` → `new` (only if `rel` is under `old`)."""
    if not under(rel, old) or old == "":
        return rel
    return new + rel[len(old):]


def exists_message(name: str) -> str:
    return t("fileops.exists", name=name)


def protected_message() -> str:
    return t("fileops.protected")


def _segment_problem(seg: str) -> str | None:
    if seg in ("", ".", ".."):
        return t("fileops.invalid_name")
    if any(ch in _FORBIDDEN for ch in seg):
        return t("fileops.forbidden_chars")
    if seg.split(".")[0].rstrip(" ").upper() in _RESERVED:      # Windows ignores spaces before the dot ("CON .txt")
        return t("fileops.reserved", name=seg)
    if seg.endswith((".", " ")):
        return t("fileops.trailing")
    if seg.casefold() == ".git":
        return protected_message()
    return None


def validate_name(name: str, *, allow_slash: bool = False) -> str | None:
    """Error text or None. `allow_slash`: `/` separates intermediate folders (New ›), each segment is checked on its
    own."""
    if not name.strip():
        return t("fileops.empty_name")
    if not allow_slash and "/" in name:
        return t("fileops.slash")
    for seg in name.split("/"):
        problem = _segment_problem(seg)
        if problem:
            return problem
    return None


def split_name(name: str, is_dir: bool) -> tuple[str, str]:
    """(name without extension, extension); a folder has no extension."""
    return (name, "") if is_dir else os.path.splitext(name)


def target_dir(rel: str, is_dir: bool) -> str:
    """The folder New or Paste goes into: the row's folder or the folder the file is in."""
    return rel if is_dir else rel.rpartition("/")[0]


def abs_path(ctx: ProjectContext, rel: str) -> str:
    return str(_item_path(ctx, rel))


def project_path(rel: str) -> str:
    return rel or "."


def reveal(ctx: ProjectContext, rel: str) -> None:
    """"Show in Explorer": an Explorer window of the parent folder with the item selected (the project root in its
    parent folder; in WSL a UNC path)."""
    path = _item_path(ctx, rel)
    if not _exists(path):
        raise SourceMissing(rel.rpartition("/")[2] or ctx.root.name)
    reveal_path(path)


def reveal_path(path: str | Path) -> None:
    """An Explorer window of the parent folder with the item `path` selected. The item is only shown, never opened or
    run, so this also serves a path the caller has checked but does not trust (a link in a chat reply, `chat.links`).
    The command is a string because Explorer expects `/select,"path"` without quotes around the whole argument; `"` is
    not allowed in a Windows path, so a quoted path is safe (also with spaces and commas)."""
    target = str(path).rstrip("\\") or str(path)        # a drive root "D:\": Explorer would read `\"` as a quote
    if '"' in target:
        raise FileOpError(t("fileops.reveal_failed"))
    # full path: CreateProcess would look for `explorer.exe` first in the program's folder and the current folder
    explorer = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "explorer.exe")
    subprocess.Popen(f'"{explorer}" /select,"{target}"')     # a windowed program: no shell, does not wait for the end


def _join(parent_rel: str, name: str) -> str:
    return "/".join(p for p in (parent_rel.strip("/"), name) if p)


# --- New › ------------------------------------------------------------------------------------------------------
def _content(kind: NewKind, stem: str) -> str:
    if kind.key == "vue":
        return _VUE
    if kind.key == "html":
        return _HTML.format(title=html.escape(stem), lang=i18n.lang())
    return ""


def create(ctx: ProjectContext, parent_rel: str, name: str, kind: NewKind) -> str:
    """Creates a file or folder `name` in `parent_rel` (`/` in the name creates intermediate folders); returns its rel
    path."""
    if is_protected(parent_rel):
        raise FileOpError(protected_message())
    problem = validate_name(name, allow_slash=True)
    if problem:
        raise FileOpError(problem)
    if kind.ext and not name.lower().endswith(kind.ext):
        name += kind.ext
    last = name.rpartition("/")[2]
    rel = _join(parent_rel, name)
    path = tree.safe_join(ctx, rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise FileOpError(exists_message(last))
    try:
        if kind.is_dir:
            path.mkdir()
            if kind.key == "pkg":
                (path / "__init__.py").open("xb").close()
        else:
            text = _content(kind, split_name(last, False)[0])
            if editorconfig.properties(path, ctx.root).get("end_of_line") == "crlf":
                text = text.replace("\n", "\r\n")
            with path.open("xb") as handle:          # does not overwrite a file that appeared in the meantime
                handle.write(text.encode("utf-8"))
    except FileExistsError:
        raise FileOpError(exists_message(last)) from None
    return rel


# --- commands in the project environment (WSL) ---------------------------------------------------------------
def _env_path(ctx: ProjectContext, path: Path) -> str:
    return ctx.env.to_env_path(str(path))


def _run_in_env(ctx: ProjectContext, argv: list[str]) -> None:
    """A command in the project environment (argv passed unchanged, no shell); failure → `OSError` with the error
    output."""
    wrapped, cwd, env = ctx.env.wrap(argv, str(ctx.root))
    result = proc.get_runner().run(wrapped, cwd=cwd, env=env or None, timeout=600)
    if result.code != 0:
        raise OSError(result.error_text().strip() or t("common.exit_code", code=result.code))


def _exists(path: Path) -> bool:
    """Also a link without a target or one Windows does not traverse (WinError 448, `Path.exists` would raise)."""
    return os.path.lexists(path)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _is_junction(path: Path) -> bool:
    """An NTFS junction (also in Python 3.11, which has no `Path.is_junction`)."""
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) == stat.IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def _is_link(path: Path) -> bool:
    return path.is_symlink() or _is_junction(path)


def _item_path(ctx: ProjectContext, rel: str) -> Path:
    """Path of an item for actions on the item itself: a link or junction in the project is not resolved (it may point
    outside — the link is renamed or deleted, not its target). A path THROUGH a link to the outside stays rejected
    (`ValueError`)."""
    raw = rel.replace("\\", "/")
    parent, _, name = raw.rpartition("/")
    if name not in ("", ".", "..") and ":" not in name and not raw.startswith("/"):
        path = tree.safe_join(ctx, parent) / name
        if _is_link(path):
            return path
    return tree.safe_join(ctx, rel)


# --- renaming ---------------------------------------------------------------------------------------------------
def rename_problem(ctx: ProjectContext, rel: str, new_name: str) -> str | None:
    """Why the rename cannot be done (None = it can); does not change disk."""
    if rel == "":
        return t("fileops.rename_root")
    if is_protected(rel):
        return protected_message()
    problem = validate_name(new_name)
    if problem:
        return problem
    src = _item_path(ctx, rel)
    old_name = rel.rpartition("/")[2]
    if not _exists(src):
        return SourceMissing(old_name).args[0]
    dst = src.with_name(new_name)
    # the same file under another spelling (only letter case on NTFS) is not a conflict; another file (WSL) is
    if new_name != old_name and _exists(dst) and not _same_file(src, dst):
        return exists_message(new_name)
    return None


def rename(ctx: ProjectContext, rel: str, new_name: str) -> str:
    """Renames in the same folder; returns the new rel path. A change of letter case only goes through a temporary
    name."""
    problem = rename_problem(ctx, rel, new_name)
    if problem:
        raise FileOpError(problem)
    old_name = rel.rpartition("/")[2]
    if new_name == old_name:
        return rel
    new_rel = _join(rel.rpartition("/")[0], new_name)
    src = _item_path(ctx, rel)
    dst = src.with_name(new_name)
    if _exists(dst):                        # the same file, different letter case
        tmp = src.with_name(f".{old_name}.aw-rename")
        os.rename(src, tmp)
        try:
            os.rename(tmp, dst)
        except OSError:
            os.rename(tmp, src)
            raise
    else:
        os.rename(src, dst)
    return new_rel


# --- file clipboard: copy / cut → paste --------------------------------------------------------------------------
def suggest_copy_name(ctx: ProjectContext, dest_rel: str, name: str, is_dir: bool) -> str:
    """`name-copy.ext`, then `name-copy-2.ext` … — the first one not yet in `dest_rel` (suffix from the catalog)."""
    stem, ext = split_name(name, is_dir)
    base = tree.safe_join(ctx, dest_rel)
    copy = t("fileops.copy_suffix")
    n = 1
    while True:
        candidate = f"{stem}-{copy}{ext}" if n == 1 else f"{stem}-{copy}-{n}{ext}"
        if not _exists(base / candidate):
            return candidate
        n += 1


def paste(ctx: ProjectContext, clip: Clip, dest_rel: str, name: str | None = None) -> str | None:
    """Copy or move of the clipboard item into folder `dest_rel`; returns the new rel path. `None`: cut and paste into
    the same folder (nothing happens). The name already exists → `NameConflict` with a suggestion; call again with
    `name`."""
    src_name = clip.rel.rpartition("/")[2]
    src = tree.safe_join(ctx, clip.rel)
    if not clip.rel or not _exists(src):
        raise SourceMissing(src_name or ctx.root.name)
    if is_protected(dest_rel):
        raise FileOpError(protected_message())
    dest_dir = tree.safe_join(ctx, dest_rel)
    if not dest_dir.is_dir():
        raise FileOpError(t("fileops.folder_missing", name=dest_rel or ctx.root.name))
    if clip.is_dir and under(dest_rel, clip.rel):
        raise FileOpError(t("fileops.move_into_itself") if clip.mode == "cut" else t("fileops.copy_into_itself"))
    if clip.mode == "cut" and clip.rel.rpartition("/")[0] == dest_rel and name in (None, src_name):
        return None
    if name is not None:
        problem = validate_name(name)
        if problem:
            raise FileOpError(problem)
    target = name or src_name
    new_rel = _join(dest_rel, target)
    dst = tree.safe_join(ctx, new_rel)
    if _exists(dst):
        raise NameConflict(target, suggest_copy_name(ctx, dest_rel, target, clip.is_dir))
    # the target may appear between the check and the action: no branch overwrites it or goes into it
    if ctx.env.kind == "wsl":               # keep execute bits and links; -T: target is not a folder to insert into
        tool = ["cp", "-a", "-T", "-n"] if clip.mode == "copy" else ["mv", "-T", "-n"]
        _run_in_env(ctx, [*tool, "--", _env_path(ctx, src), _env_path(ctx, dst)])
        return new_rel
    try:
        if clip.mode == "cut":
            os.rename(src, dst)             # Windows: existing target → FileExistsError (shutil.move would enter it)
        elif src.is_symlink():
            shutil.copy2(src, dst, follow_symlinks=False)
        elif clip.is_dir:
            shutil.copytree(src, dst, symlinks=True)
        else:
            _copy_new_file(src, dst)
    except (FileExistsError, PermissionError):
        if not os.path.lexists(dst):        # PermissionError without a target is a real error (e.g. a locked source)
            raise
        raise NameConflict(target, suggest_copy_name(ctx, dest_rel, target, clip.is_dir)) from None
    return new_rel


def _copy_new_file(src: Path, dst: Path) -> None:
    """Copies a file to a target that does not exist yet (`xb`); leaves no partial copy on error."""
    with open(src, "rb") as fin, open(dst, "xb") as fout:
        try:
            shutil.copyfileobj(fin, fout)
        except BaseException:
            fout.close()
            os.unlink(dst)
            raise
    shutil.copystat(src, dst)


# --- deleting ---------------------------------------------------------------------------------------------------
def is_wsl_path(ctx: ProjectContext) -> bool:
    """A project on a WSL path (wsl.localhost or wsl$): there is no Recycle Bin, deletion is permanent."""
    return service.suggest_env(str(ctx.root))[0] == "wsl"


def trash_available(ctx: ProjectContext, rel: str) -> bool:
    return not is_wsl_path(ctx) and win_trash.available(abs_path(ctx, rel))


def count_files(ctx: ProjectContext, rel: str, limit: int = 10_000) -> int:
    """Files in a folder (links not followed); over `limit` returns `limit + 1` at once (the confirmation does not
    wait)."""
    base = _item_path(ctx, rel)
    if _is_link(base) or not base.is_dir():
        return 0
    n = 0
    for _dirpath, _dirnames, filenames in os.walk(base):
        n += len(filenames)
        if n > limit:
            return limit + 1
    return n


def delete(ctx: ProjectContext, rel: str, *, permanent: bool) -> None:
    """To the Recycle Bin (Windows) or permanently (WSL: `rm -rf` in the environment; Windows: a link as a link, a
    folder with its contents)."""
    if rel == "":
        raise FileOpError(t("fileops.delete_root"))
    if is_protected(rel):
        raise FileOpError(protected_message())
    path = _item_path(ctx, rel)
    if not _exists(path):
        raise SourceMissing(rel.rpartition("/")[2])
    link = _is_link(path)                   # a link: only the link itself — never to the Recycle Bin or with its target
    if ctx.env.kind == "wsl" and (permanent or link):
        _run_in_env(ctx, ["rm", "-rf", "--", _env_path(ctx, path)])         # rm does not follow the link
    elif link:
        os.rmdir(path) if _is_junction(path) else os.unlink(path)
    elif not permanent:
        win_trash.send(str(path))
    elif not path.is_dir():
        _unlink_writable(path)
    elif sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_retry_writable)
    else:
        shutil.rmtree(path, onerror=_retry_writable)


def _unlink_writable(path: Path) -> None:
    """Permanent deletion of a file, also a "read-only" one (Windows would not delete it otherwise)."""
    try:
        os.unlink(path)
    except PermissionError:                 # a locked file fails on the retry too
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def _retry_writable(func, path, exc) -> None:
    """For `shutil.rmtree` (`onexc`: the exception, `onerror`: exc_info): makes a "read-only" item writable and
    deletes it again; re-raises any other error."""
    err = exc[1] if isinstance(exc, tuple) else exc
    if not isinstance(err, PermissionError) or func not in (os.unlink, os.remove, os.rmdir):
        raise err
    os.chmod(path, stat.S_IWRITE)
    func(path)


# --- Add to .gitignore ------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class IgnoreResult:
    line: str
    added: bool                             # False: the line was already in .gitignore
    tracked: bool                           # Git already tracks the file — .gitignore does not hide it


def gitignore_line(ctx: ProjectContext, rel: str, is_dir: bool) -> str:
    """A line that ignores exactly this item: the path from the repository root, the pattern's special characters
    escaped."""
    base = ctx.root.relative_to(ctx.git_root).as_posix() if ctx.git_root else ""
    path = "/".join(p for p in (base if base != "." else "", rel) if p)
    line = "/" + "".join("\\" + ch if ch in "\\*?[" else ch for ch in path)
    if is_dir:
        line += "/"
    body = line.rstrip(" ")
    return body + "\\ " * (len(line) - len(body))


def _is_tracked(ctx: ProjectContext, rel: str) -> bool:
    argv, cwd, env = ctx.env.wrap(["git", "ls-files", "-z", "--", f":(literal){rel}"], str(ctx.root))
    result = proc.get_runner().run(argv, cwd=cwd, env=env or None)
    return result.code == 0 and bool(result.stdout.strip(b"\0"))


def add_to_gitignore(ctx: ProjectContext, rel: str, is_dir: bool) -> IgnoreResult:
    """Appends a line to `.gitignore` in the repository root (keeps encoding and line endings); does not duplicate an
    existing one. `tracked`: Git already tracks the item (for the warning that the user must remove it from the
    index)."""
    if not ctx.is_git or ctx.git_root is None:
        raise FileOpError(t("fileops.not_git"))
    if rel == "":
        raise FileOpError(t("fileops.ignore_root"))
    if is_protected(rel):
        raise FileOpError(protected_message())
    if "\n" in rel or "\r" in rel:          # a name from Linux: would write several lines (e.g. `*`, ignoring all)
        raise FileOpError(t("fileops.ignore_newline"))
    if is_dir and _item_path(ctx, rel).is_symlink():
        is_dir = False                      # Git stores a link as a file: `/path/` would not match it
    line = gitignore_line(ctx, rel, is_dir)
    path = ctx.git_root / ".gitignore"
    if path.exists():
        like = textio.read_text(path)
        if line in like.text.split("\n"):
            return IgnoreResult(line, False, _is_tracked(ctx, rel))
        text = like.text + ("\n" if like.text and not like.text.endswith("\n") else "") + line + "\n"
        textio.write_text(path, text, like, expect=like.fingerprint)
    else:
        textio.write_text(path, line + "\n", textio.TextFile("", "utf-8", "\n", False, False), expect=None)
    return IgnoreResult(line, True, _is_tracked(ctx, rel))
