"""Serving the HTML preview: project files under `/preview/<token>/<path>` for the "Preview" tab
(ui/components/preview_tab.py). The page's relative paths (CSS, scripts, images) resolve by themselves.

Security: a page from the project is foreign code. Every response carries a CSP `sandbox` without `allow-same-origin`
— the document has an opaque origin, so it cannot read the app's pages, cookies and storage, even if someone opens it
outside the frame. The token (random, one per tab, revoked on close) is the only key to the project root; paths
outside the project, `.git` and secrets (`.env`, keys) do not exist — checked on the resolved path, because Windows
opens `.git.` or `GIT~1` as `.git`. `Access-Control-Allow-Origin: null` lets the sandbox read its own resources (JS
modules, fonts, `fetch`) — and with it any document with the `null` origin that knows the token. The page's network
is not restricted (as with a local server)."""
from __future__ import annotations

import os
import re
import secrets
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from nicegui import app
from starlette.responses import FileResponse, PlainTextResponse, Response

from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops, tree
from agenticworkspace.projects.service import ProjectContext

PREFIX = "/preview"
HTML_SUFFIXES = frozenset({".html", ".htm", ".xhtml"})
# no `allow-same-origin` (the app's origin), `allow-top-navigation` (the app window) and
# `allow-popups-to-escape-sandbox`; `allow-popups`: `target=_blank` links open in the system browser — only http(s)
# on a user click (`new_window.py`), in browser mode a new tab, still sandboxed
SANDBOX = "allow-scripts allow-forms allow-modals allow-popups"
HEADERS = {"Content-Security-Policy": f"sandbox {SANDBOX}", "Cache-Control": "no-store",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           "Access-Control-Allow-Origin": "null"}
NOT_FOUND = "preview.not_found"
_UTF8 = "; charset=utf-8"
# own mapping: on Windows `mimetypes` reads the registry, which may have `.js` as `text/plain` (modules do not load)
TYPES = {
    ".html": "text/html", ".htm": "text/html", ".xhtml": "application/xhtml+xml",
    ".css": "text/css" + _UTF8, ".js": "text/javascript" + _UTF8, ".mjs": "text/javascript" + _UTF8,
    ".cjs": "text/javascript" + _UTF8, ".json": "application/json", ".map": "application/json",
    ".webmanifest": "application/manifest+json", ".txt": "text/plain" + _UTF8, ".csv": "text/csv" + _UTF8,
    ".xml": "application/xml", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".avif": "image/avif", ".bmp": "image/bmp",
    ".ico": "image/x-icon", ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".wasm": "application/wasm", ".pdf": "application/pdf",
}
_PRESCAN = 1024             # the browser looks for `<meta charset>` in the first 1024 bytes (HTML "prescan")
_META_CHARSET = re.compile(rb"<meta\b[^>]*\bcharset\b", re.IGNORECASE)
_SECRET_SUFFIXES = frozenset({".pem", ".crt"})  # with `.env` and `.env.*`: the Vite server's default `server.fs.deny`

_grants: dict[str, ProjectContext] = {}         # token (one per Preview tab) → project


def is_html(name: str) -> bool:
    return PurePosixPath(name.casefold()).suffix in HTML_SUFFIXES


def is_web(rel: str) -> bool:
    """A change to this file may change what the preview shows (the page or a resource the page loads)."""
    return PurePosixPath(rel.casefold()).suffix in TYPES


def grant(ctx: ProjectContext) -> str:
    """A new token for one Preview tab; valid until `revoke` (closing the tab or the page)."""
    token = secrets.token_urlsafe(24)
    _grants[token] = ctx
    return token


def revoke(token: str) -> None:
    _grants.pop(token, None)


def url_for(token: str, rel: str, version: int = 0) -> str:
    """The page address for the frame; a new `version` means a new address and so a reload."""
    return f"{PREFIX}/{token}/{quote(rel.replace(chr(92), '/').strip('/'))}?v={version}"


def _html_type(path: Path) -> str:
    """UTF-8, unless the page itself states the charset (`<meta charset>`) — an HTTP header would take precedence over
    it."""
    try:
        with path.open("rb") as f:
            head = f.read(_PRESCAN)
    except OSError:
        head = b""
    return "text/html" if _META_CHARSET.search(head) else "text/html" + _UTF8


def _missing() -> Response:
    return PlainTextResponse(t(NOT_FOUND), status_code=404, headers=HEADERS)


def _hidden(rel: str) -> bool:
    """`.git` and secrets (`.env`, `.env.*`, `*.pem`, `*.crt`) — pages do not need them."""
    if fileops.is_protected(rel):
        return True
    name = PurePosixPath(rel.replace("\\", "/").casefold()).name
    return name == ".env" or name.startswith(".env.") or PurePosixPath(name).suffix in _SECRET_SUFFIXES


def _resolved_rel(ctx: ProjectContext, path: Path) -> str | None:
    """The path as the file system sees it: Windows trims `.git.` or `.git ` to `.git`, `GIT~1` is the short name of
    `.git`, and a link (junction, symbolic) may point to it. None: cannot be resolved."""
    try:
        return os.path.relpath(os.path.realpath(path), os.path.realpath(ctx.root))
    except (OSError, ValueError):
        return None


def respond(token: str, rel: str) -> Response:
    ctx = _grants.get(token)
    if ctx is None or _hidden(rel):
        return _missing()
    try:
        path = tree.safe_join(ctx, rel)
    except (ValueError, OSError):           # OSError: `realpath` through an untrusted junction (WinError 448)
        return _missing()
    real = _resolved_rel(ctx, path)
    if real is None or _hidden(real) or not path.is_file():
        return _missing()
    kind = TYPES.get(path.suffix.casefold(), "application/octet-stream")
    if kind == "text/html":
        kind = _html_type(path)
    response = FileResponse(path, headers=HEADERS, media_type=kind)
    response.headers["content-type"] = kind     # Starlette would add `charset=utf-8` to every `text/*`
    return response


def _serve(token: str, path: str) -> Response:
    """A plain function: FastAPI runs it in a thread — `realpath` and `is_file` in WSL or a network folder do not block
    the loop."""
    return respond(token, path)


def register() -> None:
    route = f"{PREFIX}/{{token}}/{{path:path}}"
    if not any(getattr(r, "path", None) == route for r in app.routes):
        app.add_api_route(route, _serve, methods=["GET"], include_in_schema=False)
