"""Shared refactoring helpers: the project's GitRunner (`for_project`, `nul_paths`); plurals: `test_i18n.py`."""
import pytest

from agenticworkspace.core.env import WindowsEnv
from agenticworkspace.git.errors import GitError
from agenticworkspace.git.runner import GitRunner, for_project, nul_paths
from agenticworkspace.projects.service import ProjectContext


def test_for_project_without_repository_raises_no_repo(tmp_path):
    ctx = ProjectContext(1, "p", tmp_path, WindowsEnv(), False, None)
    with pytest.raises(GitError) as err:
        for_project(ctx)
    assert err.value.kind == "no_repo"


def test_for_project_returns_given_runner_or_new_one(tmp_path):
    ctx = ProjectContext(1, "p", tmp_path, WindowsEnv(), True, tmp_path)
    given = GitRunner(ctx)
    assert for_project(ctx, given) is given
    made = for_project(ctx)
    assert isinstance(made, GitRunner) and made.ctx is ctx


def test_nul_paths_utf8_with_nul_after_each_path():
    assert nul_paths(["a b.txt", "mapa/č.py"]) == "a b.txt\0mapa/č.py\0".encode()
    assert nul_paths([]) == b""
