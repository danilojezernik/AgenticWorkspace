"""Sign-in through GitHub in the browser (OAuth "device flow", as in JetBrains tools): the app shows a code, the user
confirms it on github.com, the app waits for the token. The OAuth app's client ID is not a secret; no client secret is
used. The token is returned to the caller — `account.Account` stores it, nothing is written here."""
from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from agenticworkspace import settings
from agenticworkspace.github import http
from agenticworkspace.i18n import t

DEVICE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105 — a URL, not a password
VERIFY_PREFIX = "https://github.com/"
SCOPE = "repo"
ENV_CLIENT_ID = "AW_GITHUB_CLIENT_ID"
_CLIENT_ID = re.compile(r"[A-Za-z0-9._-]{8,80}")
_USER_CODE = re.compile(r"[A-Za-z0-9-]{4,16}")
_URI_BAD = re.compile(r"[\x00-\x20\x7f\"'<>\\^`{|}]")
_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


class OAuthError(Exception):
    """Sign-in failed; `kind` for logic (e.g. `cancelled`), the message for the user."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class DeviceCode:
    """GitHub's response at the start of a device sign-in: the code for the user, the URL and the polling interval."""
    device_code: str
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


def client_id() -> str:
    """Client ID of the OAuth app: the "GitHub" setting, else an environment variable. Empty = browser sign-in is not
    available (the button is hidden)."""
    value = str(settings.get("github.oauth_client_id") or "").strip() or os.environ.get(ENV_CLIENT_ID, "").strip()
    return value if _CLIENT_ID.fullmatch(value) else ""


def verify_ok(uri: str) -> bool:
    """The confirmation URL may go to the browser only if it really is `https://github.com/…` (the host, not just a
    prefix) and has no spaces, quotes or control characters."""
    if not uri.startswith(VERIFY_PREFIX) or len(uri) > 500 or _URI_BAD.search(uri):
        return False
    try:
        parts = urlsplit(uri)
        return parts.scheme == "https" and parts.hostname == "github.com" and parts.port is None \
            and not parts.username and not parts.password
    except ValueError:
        return False


def _post(url: str, fields: dict[str, str]) -> dict:
    try:
        resp = http.request("POST", url, data=urlencode(fields).encode("ascii"),
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    except http.HttpError as exc:
        raise OAuthError("network", t("github.unreachable", error=exc)) from None
    data = resp.json()
    if not isinstance(data, dict):
        if resp.status == 404:
            raise OAuthError("bad_client", t("github.oauth.bad_client"))
        raise OAuthError("bad_response", t("github.oauth.bad_status", status=resp.status))
    return data


def _fail(data: dict) -> OAuthError:
    kind = str(data.get("error") or "unknown")
    known = {
        "expired_token": "github.oauth.expired",
        "token_expired": "github.oauth.expired",
        "access_denied": "github.oauth.denied",
        "device_flow_disabled": "github.oauth.no_device_flow",
        "incorrect_client_credentials": "github.oauth.bad_client",
        "unsupported_grant_type": "github.oauth.bad_grant",
        "incorrect_device_code": "github.oauth.bad_device_code",
    }
    return OAuthError(kind, t(known[kind]) if kind in known else t("github.oauth.failed", kind=kind))


def _int(value: object, default: int, low: int, high: int) -> int:
    try:
        return min(max(int(value), low), high)        # type: ignore[call-overload]
    except (TypeError, ValueError):
        return default


def start(cid: str) -> DeviceCode:
    """Requests a device code. Raises `OAuthError`."""
    if not _CLIENT_ID.fullmatch(cid):
        raise OAuthError("no_client", t("github.oauth.no_client"))
    data = _post(DEVICE_URL, {"client_id": cid, "scope": SCOPE})
    if data.get("error"):
        raise _fail(data)
    device, user, uri = (str(data.get(k) or "") for k in ("device_code", "user_code", "verification_uri"))
    if not device or not user:
        raise OAuthError("bad_response", t("github.oauth.no_code"))
    if not _USER_CODE.fullmatch(user):
        raise OAuthError("bad_response", t("github.oauth.bad_code"))
    if not verify_ok(uri):                         # we open only github.com in the browser
        raise OAuthError("bad_response", t("github.oauth.bad_uri"))
    return DeviceCode(device, user, uri, _int(data.get("expires_in"), 900, 30, 1800),
                      _int(data.get("interval"), 5, 1, 60))


def poll(cid: str, code: DeviceCode, cancel: threading.Event, *,
         wait: Callable[[float], bool] | None = None, clock: Callable[[], float] = time.monotonic) -> str:
    """Waits for the user to confirm the code and returns the token. `cancel.set()` stops the wait
    (`OAuthError("cancelled")`). Transient errors while waiting (network, a response that is not JSON — e.g. a 502/503
    page) do not stop the sign-in (until the code expires)."""
    wait = wait or cancel.wait
    interval = code.interval
    deadline = clock() + code.expires_in
    while True:
        if wait(interval) or cancel.is_set():
            raise OAuthError("cancelled", t("github.oauth.cancelled"))
        if clock() >= deadline:
            raise _fail({"error": "expired_token"})
        try:
            data = _post(TOKEN_URL, {"client_id": cid, "device_code": code.device_code, "grant_type": _GRANT})
        except OAuthError as exc:
            if exc.kind in ("network", "bad_response"):
                continue
            raise
        token = data.get("access_token")
        if isinstance(token, str) and token:
            return token
        error = data.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval = _int(data.get("interval"), interval + 5, interval + 1, 120)
            continue
        raise _fail(data)
