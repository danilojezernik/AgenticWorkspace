"""GitHub token store: Windows Credential Manager (through `keyring`), never the database, the log, a URL or argv.

The backend is replaceable (`use`, like `proc.use`): tests use `MemoryBackend` and never touch the real Credential
Manager. The value read is kept in process memory so that not every Git command reads the store again."""
from __future__ import annotations

import re
import sys
import threading
from typing import Protocol

from agenticworkspace.i18n import t

SERVICE = "agentic-workspace:github.com"
ACCOUNT = "zeton"  # sl-ok: account name stored in Credential Manager; renaming it would lose stored tokens
# GitHub tokens (classic, fine-grained, OAuth) are letters, digits and underscores; no spaces or newlines
_VALID = re.compile(r"[A-Za-z0-9_]{20,255}")


class TokenStoreError(Exception):
    """The store is not reachable or the token does not have a valid form (the message is for the user)."""


class Backend(Protocol):
    def get(self) -> str | None: ...
    def set(self, token: str) -> None: ...
    def delete(self) -> None: ...


class MemoryBackend:
    """Store in memory (tests)."""

    def __init__(self, token: str | None = None) -> None:
        self.token = token

    def get(self) -> str | None:
        return self.token

    def set(self, token: str) -> None:
        self.token = token

    def delete(self) -> None:
        self.token = None


class KeyringBackend:
    """The system credential store. On Windows explicitly `WinVaultKeyring`: in the packaged app (PyInstaller) automatic
    discovery of backends through entry points does not work reliably."""

    @staticmethod
    def _keyring():
        try:
            if sys.platform == "win32":
                from keyring.backends.Windows import WinVaultKeyring
                return WinVaultKeyring()
            import keyring
            return keyring.get_keyring()
        except Exception as exc:  # noqa: BLE001 — missing package or backend: an understandable error, not a traceback
            raise TokenStoreError(t("github.token.store_missing", error=exc)) from exc

    def get(self) -> str | None:
        try:
            return self._keyring().get_password(SERVICE, ACCOUNT)
        except TokenStoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TokenStoreError(t("github.token.read_failed", error=exc)) from exc

    def set(self, token: str) -> None:
        try:
            self._keyring().set_password(SERVICE, ACCOUNT, token)
        except TokenStoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TokenStoreError(t("github.token.save_failed", error=exc)) from exc

    def delete(self) -> None:
        try:
            ring = self._keyring()
            if ring.get_password(SERVICE, ACCOUNT) is not None:
                ring.delete_password(SERVICE, ACCOUNT)
        except TokenStoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TokenStoreError(t("github.token.delete_failed", error=exc)) from exc


_lock = threading.Lock()
_backend: Backend | None = None
_cached: tuple[str | None] | None = None      # (value,) = read; None = not read yet
_rejected = False                             # GitHub rejected the stored token (401) — holds until save/clear/use


def use(backend: Backend | None) -> None:
    """Replaces the backend (tests); `None` returns the system store. The cache is emptied."""
    global _backend, _cached, _rejected
    with _lock:
        _backend, _cached, _rejected = backend, None, False


def _current() -> Backend:
    return _backend if _backend is not None else KeyringBackend()


def valid(token: str) -> bool:
    return bool(_VALID.fullmatch(token))


def load() -> str | None:
    """The stored token or `None`. If the store is not reachable or the value is corrupt, returns `None` (the app goes
    on without sign-in); only `save`/`clear` show a store error."""
    global _cached
    with _lock:
        if _cached is None:
            try:
                value = _current().get()
            except TokenStoreError:
                return None           # no caching: try again next time
            _cached = (value if value and valid(value) else None,)
        return _cached[0]


def mark_rejected(token: str) -> None:
    """GitHub rejected this token (HTTP 401): it is no longer handed to Git (`credentials.env_for`), but stays in the
    store until the user replaces or removes it. If another token was stored meanwhile, nothing happens."""
    global _rejected
    with _lock:
        if _cached is not None and _cached[0] == token:
            _rejected = True


def rejected() -> bool:
    with _lock:
        return _rejected


def save(token: str) -> None:
    """Stores the token (after checking its form); a previous rejection is forgotten."""
    global _cached, _rejected
    token = token.strip()
    if not valid(token):
        raise TokenStoreError(t("github.token.bad_shape"))
    with _lock:
        _current().set(token)
        _cached, _rejected = (token,), False


def clear() -> None:
    """Removes the token from the store."""
    global _cached, _rejected
    with _lock:
        _current().delete()
        _cached, _rejected = (None,), False
