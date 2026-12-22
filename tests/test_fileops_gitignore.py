"""Add to .gitignore (tree menu): a line relative to the repository root, kept line endings, detection of tracked
files, escaped special characters. Real Git on a temporary repository `R`, the project is the subfolder `R/app`."""
from __future__ import annotations

import os
import subprocess

import pytest

from agenticworkspace.projects import fileops, service
from agenticworkspace.projects.fileops import FileOpError
from conftest import git_cmd


@pytest.fixture
def repo(tmp_path, real_git):
    root = tmp_path / "R"
    (root / "app" / "dist").mkdir(parents=True)
    git_cmd(root, "init", "-q")
    return root


@pytest.fixture
def ctx(repo):
    return service.open_project(str(repo / "app"))


def test_line_relative_to_repository_root(ctx) -> None:
    assert fileops.gitignore_line(ctx, "dist", True) == "/app/dist/"
    assert fileops.gitignore_line(ctx, "a.txt", False) == "/app/a.txt"


def test_name_with_newline_rejected(ctx, repo) -> None:
    # a name from Linux (WSL) with a newline would write several lines, e.g. `*`, which ignores the whole repository
    for name in ("x\n*", "x\r*"):
        with pytest.raises(FileOpError, match=r"^Imena z novo vrstico ni mogoče dodati v \.gitignore\.$"):
            fileops.add_to_gitignore(ctx, name, False)
    assert not (repo / ".gitignore").exists()


def test_link_to_folder_without_slash(ctx, repo) -> None:
    (repo / "app" / "cilj").mkdir()
    try:
        os.symlink(repo / "app" / "cilj", repo / "app" / "link", target_is_directory=True)
    except OSError:
        pytest.skip("simbolne povezave niso dovoljene (Windows brez načina za razvijalce)")
    # Git stores a link as a file: `/app/link/` would not match it
    assert fileops.add_to_gitignore(ctx, "link", True).line == "/app/link"


def test_appends_and_keeps_crlf(ctx, repo) -> None:
    (repo / ".gitignore").write_bytes(b"x\r\ny")
    (repo / "app" / "a.txt").write_text("a\n", encoding="utf-8")
    result = fileops.add_to_gitignore(ctx, "a.txt", False)
    assert result.line == "/app/a.txt"
    assert result.added is True
    assert (repo / ".gitignore").read_bytes() == b"x\r\ny\r\n/app/a.txt\r\n"
    again = fileops.add_to_gitignore(ctx, "a.txt", False)
    assert again.added is False
    assert (repo / ".gitignore").read_bytes() == b"x\r\ny\r\n/app/a.txt\r\n"


def test_creates_gitignore_and_detects_tracked(ctx, repo) -> None:
    (repo / "app" / "a.txt").write_text("a\n", encoding="utf-8")
    (repo / "app" / "b.txt").write_text("b\n", encoding="utf-8")
    git_cmd(repo, "add", "app/a.txt")
    git_cmd(repo, "commit", "-q", "-m", "prvi")
    result = fileops.add_to_gitignore(ctx, "a.txt", False)
    assert result.tracked is True
    assert (repo / ".gitignore").read_bytes() == b"/app/a.txt\n"
    assert fileops.add_to_gitignore(ctx, "b.txt", False).tracked is False


def test_special_characters_ignore_only_this_file(ctx, repo) -> None:
    (repo / "app" / "a[1].txt").write_text("x\n", encoding="utf-8")
    (repo / "app" / "a1.txt").write_text("y\n", encoding="utf-8")
    fileops.add_to_gitignore(ctx, "a[1].txt", False)

    def ignored(path: str) -> int:
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=repo, check=False).returncode

    assert ignored("app/a[1].txt") == 0
    assert ignored("app/a1.txt") == 1
    assert fileops.gitignore_line(ctx, "zv*zda?.txt", False) == "/app/zv\\*zda\\?.txt"


def test_no_git_and_root(tmp_path, ctx) -> None:
    plain = tmp_path / "P"
    plain.mkdir()
    (plain / "a.txt").write_text("a\n", encoding="utf-8")
    with pytest.raises(FileOpError, match="^Projekt ni Git repozitorij\\.$"):
        fileops.add_to_gitignore(service.open_project(str(plain)), "a.txt", False)
    with pytest.raises(FileOpError, match="^Korena projekta ni mogoče dodati v .gitignore\\.$"):
        fileops.add_to_gitignore(ctx, "", True)
    with pytest.raises(FileOpError, match="^Mapa .git je zaščitena\\.$"):
        fileops.add_to_gitignore(ctx, ".git/config", False)
