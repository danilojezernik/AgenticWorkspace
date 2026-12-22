"""GitHub token for Git's network commands (fetch, pull, push, clone, ls-remote) when the user is signed in to the
app. The token goes to Git in the ENVIRONMENT of the child process (not in argv, not on disk, not in Git's settings):
the credential helper applies only to `https://github.com` and only to this command — like `gh auth setup-git`, just
without writing `.gitconfig`. The first (empty) value clears the inherited helper list for github.com, so Git does not
ask Git Credential Manager for this host; other hosts and terminals stay unchanged."""
from __future__ import annotations

import os
from urllib.parse import urlsplit

from agenticworkspace.core.env import Environment
from agenticworkspace.github import token_store

NETWORK = frozenset({"fetch", "pull", "push", "clone", "ls-remote"})
TOKEN_VAR = "AW_GH_TOKEN"  # noqa: S105 — variable name, not a value
_KEY = "credential.https://github.com.helper"
# fixed script: reads the token from the environment; user input is not part of the script
_HELPER = ("!f() { test \"$1\" = get && printf 'username=x-access-token\\npassword=%s\\n' \"$" + TOKEN_VAR
           + "\"; }; f")


def _github_https(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
        return parts.scheme.lower() == "https" and (parts.hostname or "").lower() == "github.com"
    except ValueError:
        return False


def env_for(env: Environment, command: str | None = None, url: str | None = None) -> dict[str, str]:
    """Extra environment for Git. Empty if `command` is not a network command, if no token is stored or GitHub rejected
    it (then Git should ask the system helpers again) or if the given `url` is not `https://github.com/…` (clone and
    ls-remote know the URL; fetch/pull/push do not — there the helper itself applies only to github.com)."""
    if command is not None and command not in NETWORK:
        return {}
    if url is not None and not _github_https(url):
        return {}
    token = token_store.load()
    if not token or token_store.rejected():
        return {}
    start = 0
    if env.kind == "windows":          # the process's existing GIT_CONFIG_* stay: continue the numbering
        try:
            start = max(int(os.environ.get("GIT_CONFIG_COUNT", "0")), 0)
        except ValueError:
            start = 0
    return {
        "GIT_CONFIG_COUNT": str(start + 2),
        f"GIT_CONFIG_KEY_{start}": _KEY, f"GIT_CONFIG_VALUE_{start}": "",
        f"GIT_CONFIG_KEY_{start + 1}": _KEY, f"GIT_CONFIG_VALUE_{start + 1}": _HELPER,
        TOKEN_VAR: token,
    }
