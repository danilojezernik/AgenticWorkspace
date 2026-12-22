"""Excluded folders (`project.excluded_folders`: `.git`, `.venv`, `node_modules` …) are dimmed in the tree but expand
like any folder (like in JetBrains); they stay excluded only from search and change watching."""
from nicegui import ui
from nicegui.testing import User

from agenticworkspace.projects import service
from agenticworkspace.ui.components import file_tree
from conftest import wait_until


def _project(tmp_path):
    root = tmp_path / "Projekt"
    (root / ".venv" / "Lib").mkdir(parents=True)
    (root / ".venv" / "pyvenv.cfg").write_text("home = x\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print(1)\n", encoding="utf-8")
    return service.open_project(str(root))


def _classes(user: User, rel: str) -> list[str]:
    return list(next(iter(user.find(marker=f"tree:{rel}").elements)).classes)


async def test_excluded_folder_expands_and_content_stays_dimmed(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    ctx = _project(tmp_path)
    holder: dict = {}

    @ui.page("/_test_tree_excluded")
    async def page() -> None:
        holder["tree"] = file_tree.FileTree(ctx, lambda _rel: None)
        await holder["tree"].load()

    await user.open("/_test_tree_excluded")
    await user.should_see(marker="tree:.venv")
    assert "aw-dim" in _classes(user, ".venv")
    user.find(marker="tree:.venv").click()
    await user.should_see(marker="tree:.venv/pyvenv.cfg")
    await user.should_see(marker="tree:.venv/Lib")
    assert holder["tree"].expanded == {".venv"}
    assert "aw-dim" in _classes(user, ".venv/pyvenv.cfg")          # the excluded folder's content is dimmed too
    assert "aw-dim" in _classes(user, ".venv/Lib")
    user.find(marker="tree:src").click()
    await user.should_see(marker="tree:src/main.py")
    assert "aw-dim" not in _classes(user, "src/main.py")
    user.find(marker="tree:.venv").click()                          # a second click closes it
    await user.should_not_see(marker="tree:.venv/pyvenv.cfg")
    await wait_until(lambda: holder["tree"].expanded == {"src"})


async def test_large_excluded_folder_draws_only_first_n(user: User, tmp_path, monkeypatch) -> None:
    """`node_modules` can have thousands of entries on one level: `DIM_LEVEL_MAX` of them are drawn, then a row "… and N
    more" (a right click on it applies to the folder — e.g. "Show in Explorer")."""
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    monkeypatch.setattr(file_tree, "DIM_LEVEL_MAX", 5)
    ctx = _project(tmp_path)
    for i in range(8):
        (ctx.root / ".venv" / "Lib" / f"m{i}.py").write_text("", encoding="utf-8")

    @ui.page("/_test_tree_excluded_limit")
    async def page() -> None:
        tree = file_tree.FileTree(ctx, lambda _rel: None)
        await tree.load()

    await user.open("/_test_tree_excluded_limit")
    user.find(marker="tree:.venv").click()
    await user.should_see(marker="tree:.venv/Lib")
    user.find(marker="tree:.venv/Lib").click()
    await user.should_see(marker="tree:.venv/Lib/m4.py")
    await user.should_not_see(marker="tree:.venv/Lib/m5.py")
    vec = next(iter(user.find(marker="tree-more:.venv/Lib").elements))
    assert vec.props["data-aw-rel"] == ".venv/Lib"
    await user.should_see("… in še 3")
