"""Cloning with progress. Target files are never overwritten: a non-empty target is refused BEFORE Git starts."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agenticworkspace.core import proc
from agenticworkspace.core.env import Environment, WindowsEnv
from agenticworkspace.git import credentials
from agenticworkspace.git.errors import GitError, classify_text
from agenticworkspace.i18n import t


class CloneError(GitError):
    pass


@dataclass(frozen=True)
class ClonePlan:
    source: str          # URL for display (credentials masked)
    target: Path


def repo_name(url: str) -> str:
    tail = re.split(r"[/\\:]", url.strip().rstrip("/\\"))[-1]
    name = tail[:-4] if tail.endswith(".git") else tail
    return re.sub(r'[<>:"|?*]', "_", name) or t("git.clone.default_name")


def plan(url: str, parent: str, name: str | None = None) -> ClonePlan:
    """Checks the input and the target; raises `CloneError` if the clone is unsafe or would overwrite files."""
    url = url.strip()
    if not url:
        raise CloneError("no_url", t("git.clone.no_url"))
    if url.startswith("-") or any(c in url for c in "\r\n\0"):
        raise CloneError("bad_url", t("git.clone.bad_url"))
    if not parent.strip():
        raise CloneError("no_target", t("git.clone.no_target"))
    target = Path(parent.strip()).expanduser() / (name or repo_name(url))
    if target.exists() and (target.is_file() or any(target.iterdir())):
        raise CloneError("target_not_empty", t("git.clone.target_not_empty", target=target),
                         t("git.clone.target_not_empty_hint"))
    return ClonePlan(proc.redact(url), target)


def clone(url: str, parent: str, *, name: str | None = None, env: Environment | None = None,
          runner: proc.Runner | None = None, on_line: Callable[[str], None] = lambda _l: None) -> Path:
    """Clones `url` into `parent` (folder `name` or the repository name) in environment `env`; returns the target
    folder. Progress lines (without credentials) go to `on_line`; on failure CloneError classified as for Git."""
    p = plan(url, parent, name)
    env = env or WindowsEnv()
    try:
        p.target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CloneError("bad_target", t("git.clone.bad_target", error=exc)) from exc
    argv, cwd, extra = env.wrap(["git", "clone", "--progress", "--", url.strip(), env.to_env_path(str(p.target))],
                                None, {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
                                       **credentials.env_for(env, "clone", url.strip())})
    result = (runner or proc.get_runner()).stream(argv, cwd=cwd, env=extra,
                                                  on_line=lambda s: on_line(proc.redact(s)))
    if result.code == proc.CODE_MISSING:
        raise CloneError("missing", t("git.error.missing"), t("git.clone.missing_hint"))
    if result.code != 0:
        err = classify_text(proc.redact(result.text()), result.code)
        raise CloneError(err.kind, err.message, err.hint, err.detail)
    return p.target
