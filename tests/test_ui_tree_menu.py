"""The tree context menu in the UI: the menu's target (a row or the root), opening at the click position, Copy/Cut, Copy
path and keys in the tree."""
from __future__ import annotations

import asyncio

from nicegui import ui
from nicegui.testing import User

from agenticworkspace.projects import service
from agenticworkspace.projects.fileops import Clip, SourceMissing
from agenticworkspace.ui.components import file_tree
from agenticworkspace.ui.components.branch_menu import open_menu_js
from conftest import wait_until


def _project(tmp_path):
    root = tmp_path / "Projekt"
    (root / "mapa" / "pod").mkdir(parents=True)
    (root / "mapa" / "drug.txt").write_text("d\n", encoding="utf-8")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return service.open_project(str(root))


def _page(path: str, ctx) -> dict:
    holder: dict = {}

    @ui.page(path)
    async def page() -> None:
        holder["tree"] = file_tree.FileTree(ctx, lambda _rel: None)
        await holder["tree"].load()
        holder["tree"].expanded.add("mapa")
        holder["tree"].cache["mapa"] = file_tree.tree.list_dir(ctx, "mapa")
        holder["tree"].render()

    return holder


def _item(user: User, key: str):
    return next(iter(user.find(marker=f"tree-menu:{key}").elements))


async def test_right_click_builds_menu_for_target_and_opens_it(user: User, tmp_path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: calls.append(code))
    holder = _page("/_test_menu_tree_open", _project(tmp_path))
    await user.open("/_test_menu_tree_open")
    await user.should_see(marker="tree:a.txt")
    menu = holder["tree"].menu
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "a.txt", "x": 40, "y": 60})
    await wait_until(lambda: any(open_menu_js(menu, 40, 60) == k for k in calls))
    assert _item(user, "delete").enabled
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "", "x": 1, "y": 2})
    await wait_until(lambda: not _item(user, "delete").enabled)
    assert _item(user, "copy_path").enabled
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "a.txt", "x": 1, "y": 2})
    await wait_until(lambda: _item(user, "delete").enabled)
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "../x", "x": 1, "y": 2})     # unknown → root
    await wait_until(lambda: not _item(user, "delete").enabled)


async def test_tree_menu_placed_at_pointer(user: User, tmp_path) -> None:
    holder = _page("/_test_menu_tree_position", _project(tmp_path))
    await user.open("/_test_menu_tree_position")
    await user.should_see(marker="tree:a.txt")
    menu = holder["tree"].menu
    # QMenu.show(evt) honours the event's position only without a model-value binding: with one the opening goes through
    # the server, Quasar loses the event and the menu shows at the top of the tree wrapper. The server opens it on a
    # right click (no-parent-event), not Quasar.
    assert "model-value" not in menu.props
    assert menu.props.get("touch-position") is True
    assert menu.props.get("no-parent-event") is True


def test_open_menu_js_hides_first_then_shows() -> None:
    # `show()` on an already open menu does nothing (Quasar `processShow`): a second right click would leave the menu in
    # the old place with the new target's items. Like Quasar's `contextClick`: hide, then show on the next tick.
    class Menu:
        id = 7
    js = open_menu_js(Menu(), 40, 60)
    assert js.index(".hide()") < js.index("$nextTick") < js.index("show({clientX: 40, clientY: 60})")
    assert "getElement(7)" in js


async def test_mouse_press_in_tree_closes_menu(user: User, tmp_path) -> None:
    # `no-parent-event` turns off Quasar's "mousedown → hide" on the anchor (the tree wrapper), and a click outside does
    # not count presses inside the anchor: without its own listener the menu stays open after a click in the tree.
    holder = _page("/_test_menu_tree_close", _project(tmp_path))
    await user.open("/_test_menu_tree_close")
    await user.should_see(marker="tree:a.txt")
    menu = holder["tree"].menu
    wrap = next(iter(user.find(marker="tree-wrap").elements))
    press = [lst.js_handler or "" for lst in wrap._event_listeners.values() if lst.type == "mousedown"]
    assert press == [f"() => getElement({menu.id})?.hide()"]
    assert all(lst.handler is None for lst in wrap._event_listeners.values() if lst.type == "mousedown")


async def test_show_in_explorer(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    shown: list[str] = []

    def reveal(ctx, rel: str) -> None:
        if rel == "a.txt":
            raise SourceMissing("a.txt")
        shown.append(rel)

    monkeypatch.setattr(file_tree.fileops, "reveal", reveal)
    ctx = _project(tmp_path)
    _page("/_test_menu_tree_explorer", ctx)
    await user.open("/_test_menu_tree_explorer")
    await user.should_see(marker="tree:mapa/drug.txt")
    wrap = user.find(marker="tree-wrap")
    wrap.trigger("contextmenu", {"rel": "mapa/drug.txt", "x": 1, "y": 1})
    await wait_until(lambda: _item(user, "reveal").enabled)
    user.find(marker="tree-menu:reveal").click()
    await wait_until(lambda: shown == ["mapa/drug.txt"])
    wrap.trigger("contextmenu", {"rel": "", "x": 1, "y": 1})                # root
    await wait_until(lambda: not _item(user, "delete").enabled)
    user.find(marker="tree-menu:reveal").click()
    await wait_until(lambda: shown == ["mapa/drug.txt", ""])
    wrap.trigger("contextmenu", {"rel": "a.txt", "x": 1, "y": 1})           # deleted meanwhile
    await wait_until(lambda: _item(user, "delete").enabled)
    user.find(marker="tree-menu:reveal").click()
    await user.should_see("»a.txt« ne obstaja več.")


def test_tree_keys_without_auto_repeat() -> None:
    # holding Delete or Ctrl+V (key auto-repeat) must not trigger the action several times
    assert file_tree._KEY_JS.startswith("(e) => { if (e.repeat) return;")


async def test_copy_cut_and_copy_path(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    written: list[str] = []
    monkeypatch.setattr(file_tree.ui.clipboard, "write", written.append)
    ctx = _project(tmp_path)
    _page("/_test_menu_tree_copy", ctx)
    await user.open("/_test_menu_tree_copy")
    await user.should_see(marker="tree:mapa/drug.txt")
    wrap = user.find(marker="tree-wrap")
    wrap.trigger("contextmenu", {"rel": "mapa/drug.txt", "x": 1, "y": 1})
    await wait_until(lambda: _item(user, "copy").enabled)
    user.find(marker="tree-menu:copy").click()
    await wait_until(lambda: file_tree.CLIPBOARD.get(ctx.id) == Clip("mapa/drug.txt", False, "copy"))
    wrap.trigger("contextmenu", {"rel": "mapa/drug.txt", "x": 1, "y": 1})
    user.find(marker="tree-menu:copy_rel").click()
    await wait_until(lambda: written == ["mapa/drug.txt"])
    await user.should_see("Kopirano: mapa/drug.txt")
    wrap.trigger("contextmenu", {"rel": "mapa/drug.txt", "x": 1, "y": 1})
    user.find(marker="tree-menu:copy_abs").click()
    await wait_until(lambda: written[-1:] == [str(ctx.root / "mapa" / "drug.txt")])
    wrap.trigger("contextmenu", {"rel": "", "x": 1, "y": 1})
    user.find(marker="tree-menu:copy_rel").click()
    await wait_until(lambda: written[-1:] == ["."])
    wrap.trigger("contextmenu", {"rel": "mapa", "x": 1, "y": 1})
    user.find(marker="tree-menu:cut").click()
    await wait_until(lambda: file_tree.CLIPBOARD.get(ctx.id) == Clip("mapa", True, "cut"))


async def test_tree_keys(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(file_tree.ui, "run_javascript", lambda code, **_: None)
    ctx = _project(tmp_path)
    _page("/_test_menu_tree_keys", ctx)
    await user.open("/_test_menu_tree_keys")
    await user.should_see(marker="tree:a.txt")
    wrap = user.find(marker="tree-wrap")
    wrap.trigger("keydown", {"key": "cut", "rel": "a.txt"})
    await wait_until(lambda: file_tree.CLIPBOARD.get(ctx.id) == Clip("a.txt", False, "cut"))
    wrap.trigger("keydown", {"key": "copy", "rel": ""})                    # root: Copy is not available
    await asyncio.sleep(0.1)
    assert file_tree.CLIPBOARD.get(ctx.id) == Clip("a.txt", False, "cut")
    wrap.trigger("keydown", {"key": "copy", "rel": "mapa/drug.txt"})
    await wait_until(lambda: file_tree.CLIPBOARD.get(ctx.id) == Clip("mapa/drug.txt", False, "copy"))
