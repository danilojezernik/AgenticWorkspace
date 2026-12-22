"""A new empty project: checks the name and location, creates the folder, optional `git init` in the project
environment.

Existing files are never overwritten: an empty existing folder is accepted, a non-empty one or a file with the same
name is rejected.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

from agenticworkspace.core import proc
from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops
from agenticworkspace.projects.service import ProjectContext


class NewProjectError(ValueError):
    """An error for the user (the text is in the interface language and stays in the dialog)."""


def target_path(parent: str, name: str) -> Path:
    """Path of the new folder without reading disk (for the summary while typing); `NewProjectError` on invalid
    input."""
    problem = fileops.validate_name(name)
    if problem:
        raise NewProjectError(problem)
    parent = parent.strip().strip('"')
    if not parent:
        raise NewProjectError(t("new_project.choose_location"))
    base = Path(os.path.expandvars(parent)).expanduser()
    if not base.is_absolute():
        raise NewProjectError(t("new_project.absolute_location"))
    return base / name


def create(parent: str, name: str) -> tuple[Path, bool]:
    """Creates the empty project folder (and missing parents). Returns the path and whether this call created it."""
    target = target_path(parent, name)
    try:
        if target.is_file():
            raise NewProjectError(t("new_project.is_file", path=target))
        if target.is_dir():
            if any(target.iterdir()):
                raise NewProjectError(t("new_project.not_empty", path=target))
            return target, False
        target.mkdir(parents=True)
    except NewProjectError:
        raise
    except OSError as exc:
        raise NewProjectError(t("new_project.create_failed", error=exc.strerror or exc)) from exc
    return target, True


def discard(target: Path) -> None:
    """Removes the folder `create` made, if it is still empty (the project could not be opened)."""
    with contextlib.suppress(OSError):
        target.rmdir()


_GIT_ENV = {"LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"}     # like git/runner.py: stable output, no prompts
_GIT_TIMEOUT = 60


def init_git(ctx: ProjectContext) -> str | None:
    """`git init` in the project root and environment (Windows or WSL). Returns None or a warning; the project stays
    without Git."""
    argv, cwd, env = ctx.env.wrap(["git", "init"], str(ctx.root), dict(_GIT_ENV))
    result = proc.get_runner().run(argv, cwd=cwd, env=env or None, timeout=_GIT_TIMEOUT)
    if result.timed_out:
        return t("new_project.git_timeout", env=ctx.env.label, seconds=_GIT_TIMEOUT)
    if result.code == proc.CODE_MISSING:
        return t("new_project.git_missing", env=ctx.env.label)
    if result.code != 0:
        detail = result.error_text().strip() or t("common.exit_code", code=result.code)
        return t("new_project.git_failed", error=detail)
    return None
