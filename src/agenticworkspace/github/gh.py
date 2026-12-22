"""Wrapper of the `gh` tool (GitHub CLI): status, user, repositories, sign-in/sign-out. Read only; sign-in and
sign-out run in a real terminal (`login_launch`/`logout_launch`) started by the user. The app does not read the gh
tool's tokens (status without `--show-token`), but the output is cleaned anyway (`proc.redact`). The gh tool is an
optional path: sign-in in the app (token in the credential store) is handled by `account.Account`."""
from __future__ import annotations

import json
from dataclasses import dataclass

from agenticworkspace.core import proc
from agenticworkspace.core.env import Environment
from agenticworkspace.i18n import t
from agenticworkspace.terminal.agents import Launch

MISSING_HINT = "github.gh.missing"


class GhError(Exception):
    """A gh error with an understandable message."""


@dataclass(frozen=True)
class GhStatus:
    """GitHub sign-in state (the gh tool or the app's token) with an explanation when something is wrong."""
    installed: bool
    logged_in: bool = False
    user: str | None = None
    host: str = "github.com"
    detail: str = ""             # cleaned output, for the bottom panel / explanation
    problem: str | None = None   # explanation for the user when something is wrong
    source: str = "gh"           # "gh" = the gh tool's sign-in · "token" = token stored in the app (account.py)
    rejected: bool = False       # GitHub rejected the stored token (401): replace or remove it


@dataclass(frozen=True)
class Repo:
    """A GitHub repository for the list in the panel: clone URLs (HTTPS, SSH) and web, visibility, last push."""
    name: str                    # owner/name
    description: str
    private: bool
    https_url: str
    ssh_url: str
    web_url: str
    permission: str = ""
    updated: str = ""            # last push (ISO 8601 from the GitHub API), for "3 days ago" in the list

    def clone_url(self, protocol: str) -> str:
        return self.ssh_url if protocol == "ssh" else self.https_url


def parse_repos(data: list) -> list[Repo]:
    """List from the `GET /user/repos` response (the same for the gh tool and for REST with a token)."""
    repos: list[Repo] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        perms = item.get("permissions") or {}
        perm = "admin" if perms.get("admin") else "push" if perms.get("push") else "pull" if perms else ""
        repos.append(Repo(item.get("full_name", ""), item.get("description") or "",
                          bool(item.get("private")), item.get("clone_url", ""), item.get("ssh_url", ""),
                          item.get("html_url", ""), perm,
                          str(item.get("pushed_at") or item.get("updated_at") or "")))
    return repos


class GhClient:
    """The `gh` tool in the project's environment: program path, sign-in state, repository list, sign-in and
    sign-out."""
    def __init__(self, env: Environment, runner: proc.Runner | None = None) -> None:
        self.env = env
        self._runner = runner

    @property
    def runner(self) -> proc.Runner:
        return self._runner or proc.get_runner()

    def path(self) -> str | None:
        return self.env.which("gh", self.runner)

    def _run(self, args: list[str], timeout: float = 30) -> proc.Result:
        path = self.path()
        if path is None:
            return proc.Result(["gh", *args], proc.CODE_MISSING)
        argv, cwd, extra = self.env.wrap([path, *args], None, {"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"})
        return self.runner.run(argv, cwd=cwd, env=extra, timeout=timeout)

    def status(self) -> GhStatus:
        """Sign-in state from `gh auth status` (cleaned output); gh missing, not responding or not starting →
        `problem`."""
        result = self._run(["auth", "status", "--hostname", "github.com"])
        if result.code == proc.CODE_MISSING:
            return GhStatus(False, problem=t(MISSING_HINT))
        detail = proc.redact((result.text() + "\n" + result.error_text()).strip())
        if result.timed_out:
            return GhStatus(True, detail=detail, problem=t("github.gh.timeout"))
        if result.code == proc.CODE_LAUNCH:        # gh did not start at all: we know nothing about the sign-in
            return GhStatus(True, detail=detail, problem=t("github.gh.launch", detail=detail))
        if result.code != 0:
            low = detail.lower()
            if "not logged" in low or "no github hosts" in low or "gh auth login" in low:
                problem = t("github.gh.not_logged_in")
            else:
                problem = t("github.gh.expired")
            return GhStatus(True, False, None, detail=detail, problem=problem)
        who = self._run(["api", "user", "--jq", ".login"])
        user = who.text().strip() if who.code == 0 and who.text().strip() else None
        return GhStatus(True, True, user, detail=detail)

    def list_repos(self, *, pages: int = 5) -> list[Repo]:
        """Accessible repositories (own, collaborator, organisations). Raises `GhError` on an error."""
        repos: list[Repo] = []
        for page in range(1, pages + 1):
            result = self._run(["api", "-X", "GET", "user/repos", "-f", "per_page=100", "-f", f"page={page}",
                                "-f", "sort=updated", "-f", "affiliation=owner,collaborator,organization_member"],
                               timeout=60)
            if result.code == proc.CODE_MISSING:
                raise GhError(t(MISSING_HINT))
            if result.code != 0:
                text = proc.redact(result.error_text() + result.text())
                if "403" in text or "SAML" in text:
                    raise GhError(t("github.gh.forbidden"))
                if "401" in text or "auth" in text.lower():
                    raise GhError(t("github.gh.auth_expired"))
                raise GhError(t("github.gh.repos_failed", detail=text.strip()[:200]))
            try:
                data = json.loads(result.text() or "[]")
            except ValueError as exc:
                raise GhError(t("github.gh.unreadable")) from exc
            if not isinstance(data, list):
                raise GhError(t("github.unexpected"))
            repos.extend(parse_repos(data))
            if len(data) < 100:
                break
        return repos

    def login_launch(self, protocol: str = "https") -> Launch:
        """Argv for signing in in a real terminal (the user runs the sign-in; the app has no password)."""
        return self._launch(["auth", "login", "--hostname", "github.com", "--web", "--git-protocol",
                             "ssh" if protocol == "ssh" else "https"])

    def logout_launch(self) -> Launch:
        return self._launch(["auth", "logout", "--hostname", "github.com"])

    def _launch(self, args: list[str]) -> Launch:
        path = self.path()
        if path is None:
            raise GhError(t(MISSING_HINT))
        argv, cwd, extra = self.env.wrap([path, *args], None, None)
        return Launch(argv, cwd, extra)


def filter_repos(repos: list[Repo], query: str) -> list[Repo]:
    """Repositories whose name or description contains `query` (case-insensitive)."""
    q = query.strip().lower()
    if not q:
        return repos
    return [r for r in repos if q in r.name.lower() or q in r.description.lower()]
