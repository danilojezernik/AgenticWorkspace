"""Images for the preview in the center: kind by extension, `data:` URL for `<img>`, SVG size from the root tag.

The image goes to the browser as a `data:` URL in an element property — no new web route that would serve project
files (design 2026-11-29-predogled-slik). The size limit protects the connection and the server's memory.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agenticworkspace.core import textio

Kind = Literal["raster", "svg"]

MIME: dict[str, str] = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".bmp": "image/bmp", ".ico": "image/x-icon", ".avif": "image/avif", ".svg": "image/svg+xml",
}
RASTER: frozenset[str] = frozenset(MIME) - {".svg"}
MAX_BYTES = 8_000_000           # ≈ 11 MB of base64 per connection; one constant, so a measurement can change it

_TAG = re.compile(r"<!--|<svg\b", re.I)
_ATTR = re.compile(r"""(?<![\w:-])(width|height|viewBox)\s*=\s*("[^"]*"|'[^']*')""")
_PX = re.compile(r"\d+(?:\.\d+)?(?:px)?")


class TooLarge(Exception):
    """The image is over the preview limit."""

    def __init__(self, size: int) -> None:
        super().__init__(size)
        self.size = size


@dataclass(frozen=True)
class ImageFile:
    """An image for the preview: `data:` URL, size, fingerprint (detects changes on disk) and SVG size."""
    url: str
    size: int
    fingerprint: textio.Fingerprint
    dims: tuple[float, float] | None = None     # SVG only; the browser measures raster images


def kind_for(name: str) -> Kind | None:
    """Image kind by extension: `svg`, `raster` or None (not an image)."""
    ext = os.path.splitext(name.lower())[1]
    if ext == ".svg":
        return "svg"
    return "raster" if ext in RASTER else None


def data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def svg_text_url(text: str) -> str:
    """Editor text as SVG: it goes as UTF-8, hence `charset` (wins over an XML declaration in the text)."""
    return data_url(text.encode("utf-8"), "image/svg+xml;charset=utf-8")


def _number(value: str) -> float | None:
    value = value.strip()
    if not _PX.fullmatch(value):
        return None
    n = float(value.removesuffix("px"))
    return n if n > 0 else None


def _root_attrs(text: str) -> str | None:
    """Attribute text of the first `<svg …>` outside comments. One pass from left to right — the regular expression
    `<!--.*?-->` would search quadratically long with many unclosed `<!--` and freeze the preview while typing."""
    pos = 0
    while (tag := _TAG.search(text, pos)) is not None:
        if tag.group() == "<!--":
            end = text.find("-->", tag.end())
            if end < 0:
                return None                         # an unclosed comment runs to the end
            pos = end + 3
            continue
        end = text.find(">", tag.end())
        return None if end < 0 else text[tag.end():end]
    return None


def svg_size(text: str) -> tuple[float, float] | None:
    """Natural size from the root `<svg>`: `width`/`height` in px or unitless, otherwise `viewBox`, otherwise None.
    Reads only the root tag's attributes — no XML parsing (entities)."""
    raw_attrs = _root_attrs(text)
    if raw_attrs is None:
        return None
    attrs = {name: raw[1:-1] for name, raw in _ATTR.findall(raw_attrs)}
    w, h = _number(attrs.get("width", "")), _number(attrs.get("height", ""))
    if w is not None and h is not None:
        return w, h
    parts = re.split(r"[\s,]+", attrs.get("viewBox", "").strip())
    if len(parts) == 4:
        try:
            vw, vh = float(parts[2]), float(parts[3])
        except ValueError:
            return None
        if vw > 0 and vh > 0:
            return vw, vh
    return None


def read_image(path: str | Path, *, max_bytes: int = MAX_BYTES) -> ImageFile:
    """Reads an image for the preview. `TooLarge` over the limit (before reading), `OSError` passed on."""
    path = Path(path)
    size = path.stat().st_size
    if size > max_bytes:
        raise TooLarge(size)
    data = path.read_bytes()
    stat = path.stat()
    fp = textio.Fingerprint(stat.st_mtime_ns, len(data), hashlib.sha1(data, usedforsecurity=False).hexdigest())
    ext = path.suffix.lower()
    dims = svg_size(data.decode("utf-8", "replace")) if ext == ".svg" else None
    return ImageFile(data_url(data, MIME.get(ext, "application/octet-stream")), len(data), fp, dims)
