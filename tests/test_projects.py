import os

import pytest

from agenticworkspace.projects import service, tree


def test_open_folder_without_git_does_not_init(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "a.txt").write_text("x")
    ctx = service.open_project(str(proj))
    assert not ctx.is_git and ctx.git_root is None
    assert not (proj / ".git").exists()
    assert service.current_branch(ctx) is None


def test_git_folder_detected_and_branch(tmp_path):
    proj = tmp_path / "p"
    (proj / ".git").mkdir(parents=True)
    (proj / ".git" / "HEAD").write_text("ref: refs/heads/feature/x\n")
    ctx = service.open_project(str(proj))
    assert ctx.is_git and service.current_branch(ctx) == "feature/x"


def test_missing_folder(tmp_path):
    with pytest.raises(ValueError):
        service.open_project(str(tmp_path / "ni"))


def test_recent_and_remove_keeps_files(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "a.txt").write_text("x")
    ctx = service.open_project(str(proj))
    assert [p.id for p in service.recent()] == [ctx.id]
    assert service.last_project_id() == ctx.id
    service.remove_from_recent(ctx.id)
    assert service.recent() == []
    assert (proj / "a.txt").exists()
    assert service.context(ctx.id).root == proj


def test_suggest_env_wsl():
    assert service.suggest_env(r"\\wsl.localhost\Ubuntu\home\x") == ("wsl", "Ubuntu")
    assert service.suggest_env(r"C:\a") == ("windows", None)


def _ctx(tmp_path):
    proj = tmp_path / "moj projekt"
    (proj / "src").mkdir(parents=True)
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "x.js").write_text("")
    (proj / "src" / "main.py").write_text("")
    (proj / "Zed.txt").write_text("")
    (proj / "beta.txt").write_text("")
    return service.open_project(str(proj))


def test_list_dir_order_and_excluded(tmp_path):
    ctx = _ctx(tmp_path)
    entries = tree.list_dir(ctx)
    assert [e.name for e in entries] == ["node_modules", "src", "beta.txt", "Zed.txt"]
    assert entries[0].excluded and not entries[1].excluded
    assert [e.rel_path for e in tree.list_dir(ctx, "src")] == ["src/main.py"]


def test_safe_join_rejects_escape(tmp_path):
    ctx = _ctx(tmp_path)
    for bad in ("../x", "src/../../x", "C:/Windows", "/etc"):
        with pytest.raises(ValueError):
            tree.safe_join(ctx, bad)
    assert tree.safe_join(ctx, "src/main.py") == ctx.root / "src" / "main.py"


def test_safe_join_rejects_symlink_out(tmp_path):
    ctx = _ctx(tmp_path)
    outside = tmp_path / "izven"
    outside.mkdir()
    try:
        os.symlink(outside, ctx.root / "povezava", target_is_directory=True)
    except OSError:
        pytest.skip("simbolne povezave niso dovoljene")
    with pytest.raises(ValueError):
        tree.safe_join(ctx, "povezava")


def test_safe_join_rejects_unresolvable_path(tmp_path, monkeypatch):
    # Windows refuses to traverse a junction created by a non-administrator (WinError 448): where the path leads is
    # unknown, so it counts as outside
    ctx = _ctx(tmp_path)
    real = os.path.realpath

    def realpath(path, **kw):
        if "spoj" in str(path):
            raise OSError(22, "untrusted mount point", str(path), 448)
        return real(path, **kw)

    monkeypatch.setattr(tree.os.path, "realpath", realpath)
    for rel in ("spoj", "spoj/x.txt"):
        with pytest.raises(ValueError, match="spoj"):
            tree.safe_join(ctx, rel)

def test_search_files_walk_skips_excluded(tmp_path):
    ctx = _ctx(tmp_path)
    assert tree.search_files(ctx, "main") == ["src/main.py"]
    assert tree.search_files(ctx, "x.js") == []
    assert sorted(tree.search_files(ctx, "txt")) == ["Zed.txt", "beta.txt"]
