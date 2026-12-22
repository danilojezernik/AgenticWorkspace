"""The GitHub account in the app — one facade for the panel and the start screen.

A token in the credential store (browser sign-in or token entry) → GitHub REST, `GhStatus.source == "token"`.
Without a token → the `gh` tool if installed (optional path, `source == "gh"`). The token is never written to the
database, the log, notices or argv."""
from __future__ import annotations

from agenticworkspace.core import proc
from agenticworkspace.core.env import Environment
from agenticworkspace.github import api, token_store
from agenticworkspace.github.gh import GhClient, GhError, GhStatus, Repo
from agenticworkspace.i18n import t

NOT_CONNECTED = "github.not_connected"


class Account:
    """The app's GitHub account: a stored token takes precedence, else the gh tool's sign-in."""
    def __init__(self, env: Environment, runner: proc.Runner | None = None) -> None:
        self.gh = GhClient(env, runner)

    def gh_installed(self) -> bool:
        return self.gh.path() is not None

    def status(self) -> GhStatus:
        """Sign-in state: with a stored token it asks the GitHub API for the user (rejected token → `rejected`), without
        one the gh tool's state."""
        token = token_store.load()
        if token is None:
            st = self.gh.status()
            if not st.installed:           # the gh tool is not needed: without it the account is just "not connected"
                return GhStatus(False, problem=t(NOT_CONNECTED))
            return st
        try:
            login = api.user(token)
        except api.Unauthorized as exc:    # rejected: kept in the store until replaced/removed, no longer handed to Git
            token_store.mark_rejected(token)
            return GhStatus(False, False, None, problem=str(exc), source="token", rejected=True)
        except GhError as exc:             # transient (network, 5xx): the token may be valid — just an error and ⟳
            return GhStatus(False, False, None, problem=str(exc), source="token")
        return GhStatus(False, True, login, source="token")

    def list_repos(self) -> list[Repo]:
        token = token_store.load()
        return api.list_repos(token) if token is not None else self.gh.list_repos()

    def sign_in(self, token: str) -> str:
        """Checks the token with GitHub and only then stores it. Returns the user name; raises `GhError` or
        `token_store.TokenStoreError` (messages for the user, without the token)."""
        token = token.strip()
        if not token_store.valid(token):
            raise GhError(t("github.token.bad_shape_paste"))
        try:
            login = api.user(token)
        except api.Unauthorized:
            raise GhError(t("github.token.rejected")) from None
        token_store.save(token)
        return login

    def sign_out(self) -> None:
        """Removes the token from the credential store. On GitHub the token stays valid until the user revokes it."""
        token_store.clear()
