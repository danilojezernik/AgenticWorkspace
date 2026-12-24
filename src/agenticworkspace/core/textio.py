"""Reading and writing text files: encoding, BOM, line endings, detection of binary/too large files and a
fingerprint to detect outside changes. In memory the text always has `\\n`; writing restores the original ending."""
from __future__ import annotations

import codecs
import contextlib
import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MAX_BYTES = 2_000_000
_BINARY_PROBE = 8000


@dataclass(frozen=True)
class Fingerprint:
    mtime_ns: int
    size: int
    sha1: str


class NotText(Exception):
    """The file is not suitable for editing as text."""

    def __init__(self, reason: Literal["binary", "too_large"], size: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.size = size


class ExternalChange(Exception):
    """The file on disk differs from the one the application read (or it disappeared)."""


@dataclass(frozen=True)
class TextFile:
    """A text file for the editor: text, encoding, line endings, final newline, fingerprint."""
    text: str
    encoding: str                   # utf-8 | utf-8-sig | utf-16-le | utf-16-be | latin-1
    eol: Literal["\n", "\r\n"]
    mixed_eol: bool
    final_newline: bool
    fingerprint: Fingerprint | None = None


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def fingerprint(path: str | Path) -> Fingerprint | None:
    """The file's fingerprint, or None if it does not exist."""
    try:
        data = Path(path).read_bytes()
        stat = os.stat(path)
    except OSError:
        return None
    return Fingerprint(stat.st_mtime_ns, len(data), _sha1(data))


def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", errors="strict"), "utf-8-sig"
    if data.startswith(codecs.BOM_UTF16_LE):
        return data[2:].decode("utf-16-le", errors="strict"), "utf-16-le"
    if data.startswith(codecs.BOM_UTF16_BE):
        return data[2:].decode("utf-16-be", errors="strict"), "utf-16-be"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"      # lossless fallback


def read_bytes_as_text(data: bytes, fp: Fingerprint | None = None) -> TextFile:
    """Text from bytes (also content from `git show`). `NotText` for binary data."""
    has_bom16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    if not has_bom16 and b"\0" in data[:_BINARY_PROBE]:
        raise NotText("binary", len(data))
    try:
        text, encoding = _decode(data)
    except UnicodeDecodeError:
        raise NotText("binary", len(data)) from None
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    eol: Literal["\n", "\r\n"] = "\r\n" if crlf > lf else "\n"
    text = text.replace("\r\n", "\n")
    return TextFile(text, encoding, eol, crlf > 0 and lf > 0, text.endswith("\n"), fp)


def read_text(path: str | Path, *, max_bytes: int = MAX_BYTES) -> TextFile:
    """Reads a text file with encoding detection; larger than `max_bytes` or binary → NotText."""
    path = Path(path)
    size = path.stat().st_size
    if size > max_bytes:
        raise NotText("too_large", size)
    data = path.read_bytes()
    stat = path.stat()
    return read_bytes_as_text(data, Fingerprint(stat.st_mtime_ns, len(data), _sha1(data)))


def is_text(path: str | Path, *, max_bytes: int = MAX_BYTES) -> bool:
    """Whether `read_text` would open the file, judged by its size and its first bytes only (the encoding of the rest
    is not checked). A file that cannot be read is not text."""
    try:
        if os.stat(path).st_size > max_bytes:
            return False
        with open(path, "rb") as f:
            start = f.read(_BINARY_PROBE)
    except OSError:
        return False
    return start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) or b"\0" not in start


def line_endings(path: str | Path, expect: Fingerprint) -> list[str] | None:
    """The ending of every line (`\\r\\n` or `\\n`; the last line has none) — so writing the changed lines of a file
    with mixed endings does not change the others. None: the file does not exist or the content on disk no longer has
    the fingerprint `expect`."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if _sha1(data) != expect.sha1:
        return None
    return ["\r\n" if line.endswith("\r") else "\n" for line in _decode(data)[0].split("\n")[:-1]]


def _encode(text: str, encoding: str) -> bytes:
    if encoding == "utf-8-sig":
        return codecs.BOM_UTF8 + text.encode("utf-8")
    if encoding == "utf-16-le":
        return codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    if encoding == "utf-16-be":
        return codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    try:
        return text.encode(encoding)
    except UnicodeEncodeError:
        return text.encode("utf-8")      # a character the encoding does not know: better UTF-8 than lost characters


def write_text(path: str | Path, text: str, like: TextFile, *, expect: Fingerprint | None) -> Fingerprint:
    """Atomically writes `text` keeping the encoding, BOM and line ending of file `like`.

    If `expect` is given and the content on disk differs (or the file disappeared), raises `ExternalChange` and writes
    nothing. `expect=None` means an explicit overwrite (the user confirmed it)."""
    path = Path(path)
    if expect is not None:
        current = fingerprint(path)
        if current is None or current.sha1 != expect.sha1 or current.size != expect.size:
            raise ExternalChange(str(path))
    payload = _encode(text.replace("\n", like.eol) if like.eol != "\n" else text, like.encoding)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        with contextlib.suppress(OSError):          # keep the permissions of the existing file
            os.chmod(tmp, os.stat(path).st_mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    stat = os.stat(path)
    return Fingerprint(stat.st_mtime_ns, len(payload), _sha1(payload))
