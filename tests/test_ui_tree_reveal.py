"""The project tree shows a file found elsewhere ("Search everywhere"): expands folders, selects, scrolls."""
from nicegui import ui
from nicegui.testing import User

from agenticworkspace.projects import service
from agenticworkspace.ui.components import file_tree
from conftest import wait_until


def _project(tmp_path):
    root = tmp_path / "Projekt"
    (root / "mapa" / "pod").mkdir(parents=True)
    (root / "mapa" / "pod" / "x.txt").write_text("x\n", encoding="utf-8")
    (root / "mapa" / "drug.txt").write_text("d\n", encoding="utf-8")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return service.open_project(str(root))


def _page(path: str, ctx, opened: list[str]) -> dict:
    holder: dict = {}

    @ui.page(path)
    async def page() -> None:
        holder["tree"] = file_tree.FileTree(ctx, opened.append)
        await holder["tree"].load()

    return holder


def _classes(user: User, rel: str) -> list[str]:
    return list(next(iter(user.find(marker=f"tree:{rel}").elements)).classes)


async def test_reveal_expands_folders_selects_and_scrolls(user: User, tmp_path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: calls.append(code))
    opened: list[str] = []
    holder = _page("/_test_tree_reveal", _project(tmp_path), opened)
    await user.open("/_test_tree_reveal")
    await user.should_see(marker="tree:mapa")
    await user.should_not_see(marker="tree:mapa/pod/x.txt")
    tree = holder["tree"]
    with user:
        await tree.reveal("mapa\\pod\\x.txt")              # a path with "\" (Windows) works the same
    await user.should_see(marker="tree:mapa/pod/x.txt")
    await user.should_see(marker="tree:mapa/drug.txt")     # neighbours in the expanded folder are visible
    assert tree.expanded == {"mapa", "mapa/pod"} and tree.selected == "mapa/pod/x.txt"
    assert "aw-row--on" in _classes(user, "mapa/pod/x.txt")
    row = next(iter(user.find(marker="tree:mapa/pod/x.txt").elements))
    assert any(f"getHtmlElement({row.id})" in k and "scrollIntoView" in k for k in calls)
    assert not any(".focus(" in k for k in calls)           # the focus stays with the editor
    assert opened == []                                     # revealing a file does not open it


async def test_reveal_clears_tree_search(user: User, tmp_path) -> None:
    holder = _page("/_test_tree_reveal_search", _project(tmp_path), [])
    await user.open("/_test_tree_reveal_search")
    tree = holder["tree"]
    with user:
        tree.search.value = "drug"
    await wait_until(lambda: tree.results == ["mapa/drug.txt"])
    await user.should_not_see(marker="tree:a.txt")         # while searching only the matches are visible
    with user:
        await tree.reveal("mapa/drug.txt")
    await user.should_see(marker="tree:a.txt")             # the tree is visible again
    assert tree.query == "" and tree.search.value == "" and tree.results == []
    assert "aw-row--on" in _classes(user, "mapa/drug.txt")


async def test_reveal_path_outside_project_changes_nothing(user: User, tmp_path) -> None:
    holder = _page("/_test_tree_reveal_outside", _project(tmp_path), [])
    await user.open("/_test_tree_reveal_outside")
    tree = holder["tree"]
    with user:
        await tree.reveal("../zunaj/skrivnost.txt")
        await tree.reveal("")
    assert tree.selected is None and tree.expanded == set()
