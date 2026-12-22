"""Separate: access to the GitHub API ↔ Git access (push/pull over HTTPS/SSH). Success is not shown when only one of
them is checked."""
from __future__ import annotations

from dataclasses import dataclass

from agenticworkspace.core import proc
from agenticworkspace.core.env import Environment
from agenticworkspace.git import credentials
from agenticworkspace.git.errors import classify_text
from agenticworkspace.github.gh import GhStatus
from agenticworkspace.i18n import t


@dataclass(frozen=True)
class Access:
    """Outcome of checking the GitHub connection: API access (sign-in) and Git access to the chosen repository."""
    api: bool | None = None       # None = not checked
    git: bool | None = None
    api_note: str = ""
    git_note: str = ""

    @property
    def ok(self) -> bool:
        """Success only if both are checked AND successful."""
        return self.api is True and self.git is True

    def summary(self) -> str:
        """A row for the GitHub panel: the overall verdict and the state of both accesses with notes."""
        def part(name: str, value: bool | None, note: str) -> str:
            state = t("github.access.unchecked" if value is None else "github.access.works" if value
                      else "github.access.fails")
            return (t("github.access.part_note", name=name, state=state, note=note) if note
                    else t("github.access.part", name=name, state=state))
        text = part(t("github.access.api"), self.api, self.api_note) + " · " \
            + part(t("github.access.git"), self.git, self.git_note)
        return t("github.access.ok" if self.ok else "github.access.not_ok", parts=text)


def api_access(status: GhStatus) -> tuple[bool, str]:
    """Whether the app has access to the GitHub API (a token or the gh tool's sign-in) and a short note."""
    if status.logged_in:          # sign-in first: with a token in the app the gh tool is not needed
        return True, t("github.access.user", user=status.user) if status.user else ""
    if status.source == "gh" and not status.installed:
        return False, t("github.access.no_login")
    return False, status.problem or t("github.access.no_login")


def git_access(env: Environment, url: str, runner: proc.Runner | None = None) -> tuple[bool, str]:
    """`git ls-remote` on the chosen URL (read only; no password prompts)."""
    argv, cwd, extra = env.wrap(["git", "ls-remote", "--exit-code", "--heads", "--", url], None,
                                {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GCM_INTERACTIVE": "never",
                                 **credentials.env_for(env, "ls-remote", url)})
    result = (runner or proc.get_runner()).run(argv, cwd=cwd, env=extra, timeout=30)
    if result.code in (0, 2):         # 2 = repository reachable, no branches
        return True, ""
    if result.code == proc.CODE_MISSING:
        return False, t("github.access.no_git")
    return False, classify_text(result.error_text() + result.text(), result.code).message


def check(env: Environment, status: GhStatus, url: str | None, runner: proc.Runner | None = None) -> Access:
    """Checks API access and, if a repository `url` is chosen, also Git's access to it."""
    api, api_note = api_access(status)
    if not url:
        return Access(api, None, api_note, t("github.access.pick_repo"))
    git, git_note = git_access(env, url, runner)
    return Access(api, git, api_note, git_note)
