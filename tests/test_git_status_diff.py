import subprocess

import pytest

from agenticworkspace.git import diff as gitdiff
from agenticworkspace.git import status as gitstatus
from agenticworkspace.git.runner import GitError
from agenticworkspace.projects import service
from conftest import git_cmd


@pytest.fixture
def repo(tmp_path, real_git):
    root = tmp_path / "repo z presledki"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    (root / "mapa").mkdir()
    (root / "spremenjena.txt").write_text("a\nb\nc\n")
    (root / "izbrisana.txt").write_text("x\n")
    (root / "staro ime.txt").write_text("vsebina za preimenovanje\nvrstica 2\nvrstica 3\n")
    (root / "mapa" / "staged in unstaged.txt").write_text("1\n")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-q", "-m", "začetek")
    return root


def find(items, path):
    return next(c for c in items if c.path == path)


def test_all_change_kinds(repo) -> None:
    (repo / "spremenjena.txt").write_text("a\nB\nc\n")              # unstaged M
    (repo / "izbrisana.txt").unlink()                                # unstaged D
    git_cmd(repo, "mv", "staro ime.txt", "novo ime.txt")             # staged R
    (repo / "dodana.txt").write_text("nova\n")
    git_cmd(repo, "add", "dodana.txt")                               # staged A
    (repo / "mapa" / "staged in unstaged.txt").write_text("2\n")
    git_cmd(repo, "add", "mapa/staged in unstaged.txt")
    (repo / "mapa" / "staged in unstaged.txt").write_text("3\n")     # still unstaged
    (repo / "nesledena datoteka.txt").write_text("?\n")
    ctx = service.open_project(str(repo))
    st = gitstatus.get_status(ctx)
    assert st.is_repo and st.branch == "main"
    assert find(st.unstaged, "spremenjena.txt").code == "M"
    assert find(st.unstaged, "izbrisana.txt").code == "D"
    ren = find(st.staged, "novo ime.txt")
    assert ren.code == "R" and ren.orig_path == "staro ime.txt"
    assert find(st.staged, "dodana.txt").code == "A"
    assert find(st.staged, "mapa/staged in unstaged.txt").code == "M"
    assert find(st.unstaged, "mapa/staged in unstaged.txt").code == "M"
    assert [c.path for c in st.untracked] == ["nesledena datoteka.txt"]
    assert not st.conflicts


def test_conflicted_file(repo) -> None:
    git_cmd(repo, "checkout", "-q", "-b", "drugo")
    (repo / "spremenjena.txt").write_text("drugo\n")
    git_cmd(repo, "commit", "-qam", "drugo")
    git_cmd(repo, "checkout", "-q", "main")
    (repo / "spremenjena.txt").write_text("main\n")
    git_cmd(repo, "commit", "-qam", "main")
    with pytest.raises(subprocess.CalledProcessError):      # merge ends with code 1 (conflict)
        git_cmd(repo, "merge", "drugo")
    st = gitstatus.get_status(service.open_project(str(repo)))
    assert [(c.path, c.xy) for c in st.conflicts] == [("spremenjena.txt", "UU")]
    assert st.conflicts[0].conflict


def test_diff_unstaged_in_staged(repo) -> None:
    (repo / "spremenjena.txt").write_text("a\nB\nc\nd\n")
    ctx = service.open_project(str(repo))
    st = gitstatus.get_status(ctx)
    model = gitdiff.get_diff(ctx, find(st.unstaged, "spremenjena.txt"))
    assert (model.added, model.removed) == (2, 1)
    assert model.hunks[0].header.startswith("@@ -1,3 +1,4 @@")
    left, right = next(r for r in model.hunks[0].rows if r[0] and r[0].kind == "del")
    assert left.text == "b" and right.text == "B"
    git_cmd(repo, "add", "spremenjena.txt")
    st = gitstatus.get_status(ctx)
    assert not st.unstaged
    assert gitdiff.get_diff(ctx, find(st.staged, "spremenjena.txt")).added == 2


def test_diff_untracked_file_with_spaces_in_path(repo) -> None:
    (repo / "mapa").joinpath("nova datoteka (1).txt").write_text("prva\ndruga\n", encoding="utf-8")
    ctx = service.open_project(str(repo))
    st = gitstatus.get_status(ctx)
    change = find(st.untracked, "mapa/nova datoteka (1).txt")
    model = gitdiff.get_diff(ctx, change)
    assert (model.added, model.removed) == (2, 0)
    assert model.title.startswith("Nova datoteka")
    assert [ln.text for ln in model.hunks[0].lines] == ["prva", "druga"]
    assert (model.before, model.after) == ("", "prva\ndruga\n")      # for syntax colouring of whole files


def test_diff_deleted_and_binary(repo) -> None:
    (repo / "izbrisana.txt").unlink()
    (repo / "slika.bin").write_bytes(b"\0\1\2\3")
    ctx = service.open_project(str(repo))
    st = gitstatus.get_status(ctx)
    assert gitdiff.get_diff(ctx, find(st.unstaged, "izbrisana.txt")).removed == 1
    binary = gitdiff.get_diff(ctx, find(st.untracked, "slika.bin"))
    assert binary.binary and not binary.hunks and binary.note


def test_image_diff_compares_same_versions_as_text(repo, monkeypatch) -> None:
    """An image as in JetBrains: both versions as bytes — staged HEAD↔index, unstaged index↔disk, a new one only
    "after"."""
    a, b, c, n = (b"\x89PNG\r\n\x1a\n" + x for x in (b"A", b"B", b"C", b"N"))
    (repo / "slika.png").write_bytes(a)
    git_cmd(repo, "add", "slika.png")
    git_cmd(repo, "commit", "-q", "-m", "image")
    (repo / "slika.png").write_bytes(b)
    git_cmd(repo, "add", "slika.png")
    (repo / "slika.png").write_bytes(c)
    (repo / "nova.png").write_bytes(n)
    ctx = service.open_project(str(repo))
    st = gitstatus.get_status(ctx)
    staged = gitdiff.get_diff(ctx, find(st.staged, "slika.png"))
    assert staged.image and (staged.image_before, staged.image_after) == (a, b) and not staged.note
    unstaged = gitdiff.get_diff(ctx, find(st.unstaged, "slika.png"))
    assert unstaged.image and (unstaged.image_before, unstaged.image_after) == (b, c)
    new = gitdiff.get_diff(ctx, find(st.untracked, "nova.png"))
    assert new.image and (new.image_before, new.image_after) == (None, n)
    assert new.title.startswith("Nova datoteka")
    monkeypatch.setattr(gitdiff.images, "MAX_BYTES", 4)
    too_large = gitdiff.get_diff(ctx, find(st.untracked, "nova.png"))
    assert not too_large.image and too_large.image_after is None and "prevelika" in too_large.note


def test_folder_without_git_no_diff_no_error(tmp_path, real_git) -> None:
    root = tmp_path / "brez gita"
    root.mkdir()
    (root / "a.txt").write_text("x\n")
    ctx = service.open_project(str(root))
    st = gitstatus.get_status(ctx)
    assert not st.is_repo and st.total == 0
    model = gitdiff.get_diff(ctx, gitstatus.FileChange("a.txt", "?", "untracked"))
    assert not model.hunks and "ni Git" in model.note
    assert not (root / ".git").exists()


def test_missing_git_is_clear_error(tmp_path) -> None:      # the default EmptyRunner: code 127
    root = tmp_path / "r"
    (root / ".git").mkdir(parents=True)
    ctx = service.open_project(str(root))
    with pytest.raises(GitError) as exc:
        gitstatus.get_status(ctx)
    assert exc.value.kind == "missing" and "Git" in str(exc.value)


def test_parse_renames_in_porcelain() -> None:
    data = (b"# branch.head main\0# branch.upstream origin/main\0# branch.ab +2 -1\0"
            b"2 R. N... 100644 100644 100644 aaa bbb R100 novo ime.txt\0staro ime.txt\0? a b.txt\0")
    st = gitstatus.parse(data)
    assert (st.ahead, st.behind, st.upstream) == (2, 1, "origin/main")
    assert st.staged[0].orig_path == "staro ime.txt" and st.untracked[0].path == "a b.txt"
