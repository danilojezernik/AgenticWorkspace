"""Pasting into the terminal: a pasted image and a dropped file become a path pasted into the session.

An image from the clipboard (Ctrl+V in the terminal) is saved to the data folder (`pasted-images/`, never into the
project) and its path is pasted into the terminal — the agent (Claude Code, Codex) reads it as an image. A file
dropped from Explorer gives its full path (NiceGUI in window mode reports it as an `app.native` "drop" event)."""
from __future__ import annotations

import os
import secrets
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from agenticworkspace import paths
from agenticworkspace.i18n import t

FOLDER = "pasted-images"
PREFIX = "image-"
LEGACY_PREFIX = "slika-"  # sl-ok: name of images pasted before the English prefix
MAX_IMAGE_BYTES = 20 * 1024 * 1024
KEEP_S = 7 * 86400                       # older pasted images are deleted on the next paste
_QUOTE = set(" \t&()[]{}^=;!'+,~")       # space and characters cmd/PowerShell interpret (as Windows Terminal)
# They expand in double quotes too: $(…) and $variable (PowerShell, bash), %VARIABLE% (cmd);
# ` is PowerShell's escape character. A foreign file name (e.g. from an archive) would run a command on
# Enter → such paths are not pasted.
_UNSAFE = set("$%`")
UNSAFE_MESSAGE = "terminal.paste.unsafe_name"


def paste_text(paths_: Iterable[str]) -> str:
    """Paths to paste into the terminal: separated by a space, quoted only when needed; no trailing space (the agent
    recognises an image path only when the path alone is pasted). ValueError = a path with a character the shell
    interprets."""
    out = []
    for p in paths_:
        if not p.strip():
            continue
        if any(c in _UNSAFE for c in p):
            raise ValueError(t(UNSAFE_MESSAGE))
        out.append(f'"{p}"' if any(c in _QUOTE for c in p) else p)
    return " ".join(out)


def image_kind(data: bytes) -> str | None:
    """The extension by content (file signature), not by name; None = not a supported image."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def folder() -> Path:
    return paths.data_dir() / FOLDER


def save_image(data: bytes, now: datetime | None = None) -> Path:
    """Saves a pasted image under a new name (never overwrites an existing one) and returns its path. The app chooses
    the name — the client's name is not used. ValueError = not a supported image or too large."""
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(t("terminal.paste.too_large", mb=MAX_IMAGE_BYTES // (1024 * 1024)))
    kind = image_kind(data)
    if kind is None:
        raise ValueError(t("terminal.paste.not_image"))
    target_dir = folder()
    target_dir.mkdir(parents=True, exist_ok=True)
    _prune(target_dir)
    stamp = f"{now or datetime.now():%Y%m%d-%H%M%S}"
    while True:
        path = target_dir / f"{PREFIX}{stamp}-{secrets.token_hex(3)}.{kind}"
        try:
            with path.open("xb") as f:
                f.write(data)
            return path
        except FileExistsError:
            continue


def pasted_image(p: str) -> Path | None:
    r"""The resolved path if it is a pasted image of this app (in `folder()`); None = no, or it is gone. First
    lexically — so a path from a record (e.g. UNC `\\host\…`) is not opened —, then resolved: a symlink or junction
    out of the folder does not count."""
    raw = Path(p)
    root = folder()
    if not raw.is_absolute() or os.path.normcase(str(raw.parent)) != os.path.normcase(str(root)):
        return None
    try:
        resolved = raw.resolve(strict=True)
        if resolved.parent != root.resolve() or not resolved.is_file():
            return None
    except OSError:
        return None
    return resolved


def prune_old() -> None:
    """At app start: screenshots may be sensitive and must not wait for the next paste."""
    target_dir = folder()
    if target_dir.is_dir():
        _prune(target_dir)


def _prune(target_dir: Path) -> None:
    """Deletes only pasted images (`PREFIX` and `LEGACY_PREFIX`) older than `KEEP_S`; an error does not stop
    pasting."""
    limit = time.time() - KEEP_S
    for f in [*target_dir.glob(f"{PREFIX}*"), *target_dir.glob(f"{LEGACY_PREFIX}*")]:
        try:
            if f.is_file() and f.stat().st_mtime < limit:
                f.unlink()
        except OSError:
            continue
