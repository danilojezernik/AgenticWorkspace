"""GitRunner: Git commands without a shell, in the project's folder and environment. User input is always one
argument."""
from __future__ import annotations

from agenticworkspace.core import proc
from agenticworkspace.git import credentials
from agenticworkspace.git.errors import GitError, classify
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext

_BASE = ["-c", "core.quotepath=false", "-c", "color.ui=false", "--no-pager"]
_ENV = {"LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"}


__all__ = ["GitError", "GitRunner", "classify", "for_project", "nul_paths"]


class GitRunner:
    """Runs `git` in the root of the project's repository, through the project's environment (Windows or WSL)."""

    def __init__(self, ctx: ProjectContext, runner: proc.Runner | None = None) -> None:
        self.ctx = ctx
        self._runner = runner

    @property
    def root(self) -> str:
        return str(self.ctx.git_root or self.ctx.root)

    def run(self, args: list[str], *, stdin: bytes | None = None, timeout: float = 60,
            check: bool = True, env: dict[str, str] | None = None) -> proc.Result:
        """`env`: extra variables for this command only (e.g. `GIT_INDEX_FILE` for a temporary index)."""
        runner = self._runner or proc.get_runner()
        argv, cwd, extra = self.ctx.env.wrap(["git", *_BASE, *args], self.root,
                                             {**_ENV, **credentials.env_for(self.ctx.env, args[0] if args else None),
                                              **(env or {})})
        result = runner.run(argv, cwd=cwd, env=extra, stdin=stdin, timeout=timeout)
        if check and result.code != 0:
            raise classify(result)
        return result


def for_project(ctx: ProjectContext, git: GitRunner | None = None) -> GitRunner:
    """The given `git` or a new GitRunner of the project; a folder without a repository → GitError("no_repo")."""
    if ctx.git_root is None:
        raise GitError("no_repo", t("git.error.no_repo"))
    return git or GitRunner(ctx)


def nul_paths(paths) -> bytes:
    """Paths for the stdin of commands with `-z` / `--pathspec-file-nul`: UTF-8, each ending with NUL."""
    return b"".join(p.encode("utf-8") + b"\0" for p in paths)
