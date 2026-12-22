"""The only place for GitHub network calls (sign-in and REST). Only `https://github.com/` and
`https://api.github.com/`, no following of redirects (the `Authorization` header must never go to another address),
with a timeout and a limited response size. The transport is replaceable (`use`): tests never reach the network."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any

from agenticworkspace.i18n import t

ALLOWED = ("https://github.com/", "https://api.github.com/")
MAX_BYTES = 8_000_000
USER_AGENT = "agentic-workspace-desktop"


class HttpError(Exception):
    """The network is not reachable or the request is not allowed (message without credentials)."""


@dataclass(frozen=True)
class Response:
    """HTTP response: status and raw body; `json()` returns None for invalid JSON."""
    status: int
    body: bytes = b""

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8", errors="replace") or "null")
        except ValueError:
            return None


Transport = Callable[[str, str, dict[str, str], bytes | None, float], Response]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 — signature from urllib
        return None          # 30x becomes HTTPError: we return the response to the caller, we do not follow


_opener = urllib.request.build_opener(_NoRedirect)


def _system(method: str, url: str, headers: dict[str, str], data: bytes | None, timeout: float) -> Response:
    req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 — scheme checked
    try:
        with _opener.open(req, timeout=timeout) as resp:
            return Response(resp.status, resp.read(MAX_BYTES))
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_BYTES)
        except (OSError, ValueError, AttributeError):
            body = b""
        finally:
            exc.close()
        return Response(exc.code, body)
    except urllib.error.URLError as exc:
        raise HttpError(str(exc.reason)) from None
    except (OSError, ValueError, HTTPException) as exc:   # timeout, broken connection, invalid response
        raise HttpError(str(exc) or type(exc).__name__) from None


_transport: Transport | None = None


def use(transport: Transport | None) -> None:
    global _transport
    _transport = transport


def request(method: str, url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None,
            timeout: float = 20) -> Response:
    """HTTP request only to the allowed GitHub addresses (`ALLOWED`); the transport is replaceable in tests (`use`)."""
    if not url.startswith(ALLOWED):
        raise HttpError(t("github.http.not_allowed"))
    full = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    return (_transport or _system)(method, url, full, data, timeout)
