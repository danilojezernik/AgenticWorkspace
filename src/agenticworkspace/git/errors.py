"""GitError and classification of Git output into user messages with a next step.

Git runs with `LC_ALL=C`, so its messages are English and stable; we recognise them by their text."""
from __future__ import annotations

from agenticworkspace.core import proc
from agenticworkspace.i18n import t


class GitError(Exception):
    """A Git error with an understandable message and a next step."""

    def __init__(self, kind: str, message: str, hint: str = "", detail: str = "") -> None:
        # masked on creation: `str(exc)` goes into notices, notes and the task log without further cleaning
        message, detail = proc.redact(message), proc.redact(detail)
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.hint = hint
        self.detail = detail          # Git output (for the bottom panel, not for the notice)

    def __str__(self) -> str:
        return f"{self.message} {self.hint}".strip()


def bad_name(path: str) -> GitError:
    """The name is not valid UTF-8 (e.g. Latin-1 from a repository on Linux): it shows with "�", Git cannot find such a
    path."""
    return GitError("bad_name", t("git.error.bad_name", path=path), t("git.error.bad_name_hint"))


# (kind, lower-case substrings of the output, message key, next-step key); the first match wins
_RULES: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    ("no_repo", ("not a git repository",), "git.error.no_repo", "git.error.no_repo_hint"),
    ("worktree_busy", ("already used by worktree at", "already checked out at", "checked out at"),
     "git.error.worktree_busy", "git.error.worktree_busy_hint"),
    ("conflict", ("automatic merge failed", "conflict (", "could not apply", "fix conflicts"),
     "git.error.conflict", "git.error.conflict_hint"),
    ("unrelated", ("unrelated histories",), "git.error.unrelated", "git.error.unrelated_hint"),
    ("divergent", ("divergent branches", "need to specify how to reconcile"),
     "git.error.divergent", "git.error.divergent_hint"),
    ("local_changes", ("would be overwritten", "commit your changes or stash", "local changes to the following"),
     "git.error.local_changes", "git.error.local_changes_hint"),
    ("no_upstream", ("has no upstream branch", "no tracking information", "no upstream configured"),
     "git.error.no_upstream", "git.error.no_upstream_hint"),
    ("no_remote", ("no configured push destination", "no remote repository specified", "no such remote",
                   "does not appear to be a git repository"),
     "git.error.no_remote", "git.error.no_remote_hint"),
    ("rejected", ("non-fast-forward", "[rejected]", "failed to push some refs", "fetch first",
                  "updates were rejected"),
     "git.error.rejected", "git.error.rejected_hint"),
    ("auth", ("authentication failed", "permission denied", "could not read username", "terminal prompts disabled",
              "access denied", "repository not found", "returned error: 403", "publickey"),
     "git.error.auth", "git.error.auth_hint"),
    ("network", ("could not resolve host", "unable to access", "connection timed out", "network is unreachable",
                 "failed to connect"),
     "git.error.network", "git.error.network_hint"),
    ("no_identity", ("please tell me who you are", "empty ident name", "unable to auto-detect email"),
     "git.error.no_identity", "git.error.no_identity_hint"),
    ("nothing", ("nothing to commit", "nothing added to commit"), "git.error.nothing", "git.error.nothing_hint"),
    ("already_up_to_date", ("already up to date",), "git.error.already_up_to_date", ""),
)


def classify_text(text: str, code: int = 1) -> GitError:
    """GitError from Git output by the `_RULES` rules; with no match kind `failed` with the first line of the output."""
    low = text.lower()
    for kind, needles, message, hint in _RULES:
        if any(n in low for n in needles):
            return GitError(kind, t(message), t(hint) if hint else "", detail=text.strip())
    first = text.strip().splitlines()[0] if text.strip() else t("git.error.exit_code", code=code)
    return GitError("failed", first, detail=text.strip())


def ensure_ran(result: proc.Result) -> proc.Result:
    """For yes/no commands (code 0 = yes, another = no): Git not reachable, not started or not responding → GitError
    with that reason, not "no" (else the user would see e.g. "repository has no commits yet" or "branch does not
    exist")."""
    if result.code in (proc.CODE_MISSING, proc.CODE_LAUNCH) or result.timed_out:
        raise classify(result)
    return result


def classify(result: proc.Result) -> GitError:
    """GitError from a command result: Git missing, timeout or classification of the output (`classify_text`)."""
    if result.code == proc.CODE_MISSING:
        return GitError("missing", t("git.error.missing"), t("git.error.missing_hint"))
    if result.timed_out:
        return GitError("timeout", t("git.error.timeout"), t("git.error.timeout_hint"))
    combined = (result.error_text() + "\n" + result.text()).strip()
    return classify_text(combined, result.code)
