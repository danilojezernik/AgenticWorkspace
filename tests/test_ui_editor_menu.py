"""The editor's context menu: Cut · Copy · Paste · Select all (right click / Shift+F10 in the code)."""
from __future__ import annotations

import json

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import events, i18n, settings
from agenticworkspace.projects import service
from agenticworkspace.ui.components import editor_tab
from agenticworkspace.ui.components.editor_tab import EditorTab, edit_js, paste_js
from conftest import wait_until

ITEMS = [("cut", "Izreži", "Ctrl+X"), ("copy", "Kopiraj", "Ctrl+C"), ("paste", "Prilepi", "Ctrl+V"),
            ("select_all", "Izberi vse", "Ctrl+A")]
NOTICE = "Odložišče ni dosegljivo — prilepi s Ctrl+V."


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "projekt"
    root.mkdir()
    (root / "a.txt").write_text("ena\ndva\n", encoding="utf-8")
    return service.open_project(str(root))


async def _open(user: User) -> ui.codemirror:
    await user.open("/work")
    user.find(marker="tree:a.txt").click()
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    return next(e for e in user.client.elements.values() if isinstance(e, ui.codemirror))


def _menus(user: User) -> list[ui.context_menu]:
    return [e for e in user.client.elements.values() if "editor-menu" in e._markers]


def _js_capture(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(editor_tab.ui, "run_javascript", lambda code, **_: calls.append(code))
    return calls


async def test_menu_has_four_items(user: User, project) -> None:
    await _open(user)
    [menu] = _menus(user)
    assert isinstance(menu, ui.context_menu)
    assert {"aw-bm", "aw-bm-sub"} <= set(menu.classes)
    order = [m.split(":", 1)[1] for e in menu.descendants() for m in e._markers
                  if m.startswith("editor-menu:")]
    assert order == [k for k, _, _ in ITEMS]
    for key, caption, shortcut in ITEMS:
        [line] = user.find(marker=f"editor-menu:{key}").elements
        assert "aw-bm-item" in line.classes
        texts = [getattr(d, "text", None) for d in line.descendants()]
        assert caption in texts and shortcut in texts
        [kbd] = [d for d in line.descendants() if getattr(d, "text", None) == shortcut]
        assert "aw-kbd" in kbd.classes
    children = list(menu.default_slot.children)
    types = [type(e) for e in children]
    i_paste = next(i for i, e in enumerate(children) if "editor-menu:paste" in e._markers)
    assert types[i_paste + 1] is ui.separator
    assert "editor-menu:select_all" in children[i_paste + 2]._markers


async def test_paste_inserts_clipboard_text(user: User, project, monkeypatch) -> None:
    cm = await _open(user)
    monkeypatch.setattr(editor_tab.win_clipboard, "read_text", lambda: "x\r\ny")
    calls = _js_capture(monkeypatch)
    user.find(marker="editor-menu:paste").click()
    await wait_until(lambda: any("replaceSelection" in k for k in calls))
    assert [k for k in calls if "replaceSelection" in k] == [paste_js(cm.id, "x\r\ny")]


async def test_paste_without_clipboard_notifies(user: User, project, monkeypatch) -> None:
    await _open(user)
    calls = _js_capture(monkeypatch)
    monkeypatch.setattr(editor_tab.win_clipboard, "read_text", lambda: None)
    user.find(marker="editor-menu:paste").click()
    await user.should_see(NOTICE)
    assert not any("replaceSelection" in k for k in calls)


async def test_paste_of_empty_clipboard_does_nothing(user: User, project, monkeypatch) -> None:
    await _open(user)
    calls = _js_capture(monkeypatch)
    was_read: list[bool] = []
    monkeypatch.setattr(editor_tab.win_clipboard, "read_text", lambda: was_read.append(True) or "")
    user.find(marker="editor-menu:paste").click()
    await wait_until(lambda: was_read)
    await user.should_not_see(NOTICE)
    assert not any("replaceSelection" in k for k in calls)


async def _tab(user: User, project, path: str) -> EditorTab:
    created: list[EditorTab] = []

    @ui.page(path)
    async def page() -> None:
        tabs = ui.tabs()
        panels = ui.tab_panels(tabs)
        tab = EditorTab(project, "a.txt", tabs, panels, "darcula", on_close=lambda _e: None, on_state=lambda: None)
        created.append(tab)
        await tab.load()

    await user.open(path)
    await wait_until(lambda: created and created[0].editor is not None)
    return created[0]


async def test_paste_into_replaced_editor_does_not_insert(user: User, project, monkeypatch) -> None:
    """The editor is replaced while the clipboard is read (reload): the text does not go into the new one."""
    tab = await _tab(user, project, "/_test_paste_replaced")
    calls = _js_capture(monkeypatch)
    with user:
        other = ui.codemirror("drugo")

    def read_clip() -> str:
        tab.editor = other
        return "x"

    monkeypatch.setattr(editor_tab.win_clipboard, "read_text", read_clip)
    await tab._paste()
    assert not any("replaceSelection" in k for k in calls)


async def test_paste_after_tab_closed_does_not_notify(user: User, project, monkeypatch) -> None:
    tab = await _tab(user, project, "/_test_paste_closed")

    def read_clip() -> None:
        tab.closed = True
        return None

    monkeypatch.setattr(editor_tab.win_clipboard, "read_text", read_clip)
    with user:
        await tab._paste()
    await user.should_not_see(NOTICE)


def test_action_js() -> None:
    assert "getElement(7)" in edit_js(7, "copy") and "execCommand('copy')" in edit_js(7, "copy")
    assert "execCommand('cut')" in edit_js(7, "cut")
    choose = edit_js(7, "select_all")
    assert "anchor: 0" in choose and "doc.length" in choose
    paste = paste_js(7, 'a"\n')
    assert json.dumps('a"\n') in paste and "replaceSelection" in paste and "'input.paste'" in paste


async def test_reload_does_not_duplicate_menu(user: User, project) -> None:
    created: list[EditorTab] = []

    @ui.page("/_test_menu_editor")
    async def page() -> None:
        tabs = ui.tabs()
        panels = ui.tab_panels(tabs)
        tab = EditorTab(project, "a.txt", tabs, panels, "darcula", on_close=lambda _e: None, on_state=lambda: None)
        created.append(tab)
        await tab.load()

    await user.open("/_test_menu_editor")
    await wait_until(lambda: len(_menus(user)) == 1)
    await created[0].load()
    assert len(_menus(user)) == 1


async def test_save_message_in_ui_language(user: User, project) -> None:
    """The message after saving comes from the catalogue (English UI: "Saved: a.txt")."""
    i18n.init("en")
    tab = await _tab(user, project, "/_test_save_en")
    texts: list[str] = []
    unsubscribe = events.subscribe("message", lambda **kw: texts.append(kw["text"]))
    try:
        tab.editor.value = "three\n"
        assert await tab.save()
    finally:
        unsubscribe()
    assert texts == ["Saved: a.txt"]
