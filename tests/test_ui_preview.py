"""HTML pages in the workspace (task 6): "Open in browser | ▾" in the file row and the tree menu, a "Preview" tab next
to the code that refreshes on save. Browsers are not started (`browsers.open_file` is fake)."""
import asyncio
import re

import pytest
from nicegui import ui
from nicegui.testing import User, UserInteraction

from agenticworkspace import events, i18n, settings
from agenticworkspace.core import browsers
from agenticworkspace.core.browsers import Browser, Browsers
from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops, service
from agenticworkspace.ui import preview
from agenticworkspace.ui.components import browser, preview_tab, terminal_dock
from agenticworkspace.ui.workspace import centre
from conftest import wait_until

CHROME = Browser("Google_Chrome", "Google Chrome", r"C:\c\chrome.exe")
EDGE = Browser("Microsoft_Edge", "Microsoft Edge", r"C:\e\msedge.exe")


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Spletna stran"
    root.mkdir()
    (root / "index.html").write_text("<p>a</p>\n", encoding="utf-8")
    (root / "style.css").write_text("p{}\n", encoding="utf-8")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    return service.open_project(str(root))


@pytest.fixture
def opened(monkeypatch) -> list:
    """Calls of `browsers.open_file` (path, browser); the browser list is fixed."""
    calls: list = []
    monkeypatch.setattr(browsers, "cached", lambda now=None: Browsers((CHROME, EDGE), EDGE))
    monkeypatch.setattr(browsers, "open_file", lambda path, b: calls.append((path, b)))
    return calls


def _with_mark(user: User, mark: str) -> list[ui.element]:
    return [e for e in user.client.elements.values() if mark in e._markers]


def _frame(user: User) -> ui.element | None:
    return next(iter(_with_mark(user, "preview-frame")), None)


def _token(frame: ui.element) -> str:
    return frame.props["src"].split("/")[2]


async def _workspace(user: User, project, rel: str | None = "index.html"):
    await user.open(f"/work?project={project.id}")
    groups = terminal_dock.ACTIVE[project.id].centre
    if rel is not None:
        user.find(marker=f"tree:{rel}").click()
        await wait_until(lambda: groups.tree.group_of(rel) is not None and _with_mark(user, "editor-menu"))
    return groups


async def test_html_has_preview_and_browser(user: User, project, opened) -> None:
    await _workspace(user, project)
    assert _with_mark(user, "html-preview") and _with_mark(user, "browser-button")
    button = _with_mark(user, "browser-button")[0]
    assert button.visible


async def test_text_has_no_web_buttons(user: User, project, opened) -> None:
    await _workspace(user, project, "a.txt")
    assert not any(e.visible and all(a.visible for a in e.ancestors())
                   for e in _with_mark(user, "browser-button"))


async def test_open_in_default_browser(user: User, project, opened) -> None:
    await _workspace(user, project)
    user.find(marker="browser-button").click()
    await wait_until(lambda: len(opened) == 1)
    path, b = opened[0]
    assert path == project.root / "index.html" and b == EDGE


async def test_browser_menu(user: User, project, opened) -> None:
    await _workspace(user, project)
    user.find(marker="browser-more").click()
    await wait_until(lambda: _with_mark(user, "browser:Google_Chrome"))
    captions = [e.default_slot.children[-1].text for e in _with_mark(user, "browser-menu")[0].descendants()
              if isinstance(e, ui.menu_item)]
    assert captions == ["Privzeti brskalnik (Microsoft Edge)", "Google Chrome", "Microsoft Edge"]
    user.find(marker="browser:Google_Chrome").click()
    await wait_until(lambda: len(opened) == 1)
    assert opened[0][1] == CHROME


async def test_browser_cannot_start(user: User, project, monkeypatch) -> None:
    monkeypatch.setattr(browsers, "cached", lambda now=None: Browsers((CHROME,), CHROME))

    def fail(_path, _b):
        raise OSError(2, "Sistem ne najde datoteke")

    monkeypatch.setattr(browsers, "open_file", fail)
    await _workspace(user, project)
    user.find(marker="browser-button").click()
    await user.should_see("Brskalnika ni mogoče zagnati: Sistem ne najde datoteke")


async def test_preview_next_to_code(user: User, project, opened) -> None:
    groups = await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    frame = _frame(user)
    assert re.fullmatch(r"/preview/[\w-]{20,}/index\.html\?v=\d+", frame.props["src"])
    assert _token(frame) in preview._grants
    assert frame.props["sandbox"] == preview.SANDBOX
    assert frame.props["title"] == "Predogled: index.html"
    keys = [g.keys for g in groups.tree.groups()]
    assert keys == [["index.html"], ["preview:index.html"]]           # next to the page, not over the code
    assert groups.active_key() == "preview:index.html"
    await user.should_see("Predogled: index.html")
    # a second click only shows it (and refreshes), does not open another one
    groups.activate("index.html")
    user.find(marker="html-preview").click()
    await wait_until(lambda: groups.active_key() == "preview:index.html")
    assert len(_with_mark(user, "preview-frame")) == 1


async def test_preview_refreshes_on_save(user: User, project, opened) -> None:
    await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    before = _frame(user).props["src"]
    cm = next(e for e in user.client.elements.values() if isinstance(e, ui.codemirror))
    cm.set_value("<p>b</p>\n")
    user.find(kind=ui.button, content="Shrani").click()
    await wait_until(lambda: _frame(user).props["src"] != before)  # at once, not waiting for the folder watcher
    assert (project.root / "index.html").read_text(encoding="utf-8") == "<p>b</p>\n"
    after_save = _frame(user).props["src"]
    # the folder watcher reports the same save again: the page does not load a second time
    events.publish("project.files_changed", project_id=project.id, paths=["index.html"])
    await asyncio.sleep(centre.RELOAD_DELAY_S + 0.2)
    assert _frame(user).props["src"] == after_save


async def test_preview_follows_web_files(user: User, project, opened) -> None:
    await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    before = _frame(user).props["src"]
    events.publish("project.files_changed", project_id=project.id, paths=["README.md", "zapiski/x.py"])
    await asyncio.sleep(centre.RELOAD_DELAY_S + 0.2)
    assert _frame(user).props["src"] == before                    # non-web files do not change the page
    events.publish("project.files_changed", project_id=project.id, paths=["style.css"])
    await wait_until(lambda: _frame(user).props["src"] != before)


async def test_concurrent_changes_one_load(user: User, project, opened) -> None:
    """Several watchers can report the same change (e.g. a page still waiting to reconnect), and saving several files
    comes in several batches: the page loads once, it does not flicker."""
    await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    before = int(_frame(user).props["src"].rsplit("=", 1)[1])
    for path in ("style.css", "style.css", "js/app.js"):
        events.publish("project.files_changed", project_id=project.id, paths=[path])
    await wait_until(lambda: int(_frame(user).props["src"].rsplit("=", 1)[1]) != before)
    await asyncio.sleep(centre.RELOAD_DELAY_S + 0.2)
    assert int(_frame(user).props["src"].rsplit("=", 1)[1]) == before + 1


async def test_manual_refresh(user: User, project, opened) -> None:
    await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    before = _frame(user).props["src"]
    user.find(marker="preview-refresh").click()
    await wait_until(lambda: _frame(user).props["src"] != before)


async def test_preview_from_tree_menu(user: User, project, opened) -> None:
    groups = await _workspace(user, project, None)
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "index.html", "x": 1, "y": 1})
    await wait_until(lambda: _with_mark(user, "tree-menu:preview"))
    user.find(marker="tree-menu:preview").click()
    await wait_until(lambda: _frame(user) is not None)
    assert groups.active_key() == "preview:index.html"


async def test_browser_from_tree_menu(user: User, project, opened) -> None:
    await _workspace(user, project, None)
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "index.html", "x": 1, "y": 1})
    await wait_until(lambda: _with_mark(user, "tree-menu:browser:Google_Chrome"))
    user.find(marker="tree-menu:browser:Google_Chrome").click()
    await wait_until(lambda: len(opened) == 1)
    assert opened[0] == (project.root / "index.html", CHROME)


def _last(user: User, mark: str) -> UserInteraction:
    """The newest element with the mark (closed dialogs stay on the page)."""
    return UserInteraction(user, {max(user.find(marker=mark).elements, key=lambda e: e.id)}, None)


async def test_deleted_page_closes_preview(user: User, project, opened, monkeypatch) -> None:
    monkeypatch.setattr(fileops, "trash_available", lambda _ctx, _rel: False)
    groups = await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "index.html", "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:delete")
    user.find(marker="tree-menu:delete").click()
    await user.should_see(marker="confirm")
    _last(user, "confirm").click()
    await user.should_see("Koš ni na voljo — izbrišem trajno?")
    _last(user, "confirm").click()
    await wait_until(lambda: groups.tree.group_of("preview:index.html") is None)
    assert _frame(user) is None


async def _rename(user: User, old: str, new: str) -> None:
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": old, "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:rename")
    user.find(marker="tree-menu:rename").click()
    await user.should_see(marker="tree-rename-name")
    field = user.find(marker="tree-rename-name")
    field.clear()
    field.type(new)
    user.find(marker="tree-rename-confirm").click()


async def test_renamed_page_moves_preview(user: User, project, opened) -> None:
    """The preview follows the new name (like the editor): the same tab and token, the frame loads the new path."""
    groups = await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    frame, token = _frame(user), _token(_frame(user))
    group = groups.tree.group_of("preview:index.html")
    await _rename(user, "index.html", "domov.html")
    await wait_until(lambda: groups.tree.group_of("preview:domov.html") is not None)
    assert groups.tree.group_of("preview:index.html") is None
    assert groups.tree.group_of("preview:domov.html") is group          # the place in the group stays
    assert _frame(user) is frame and token in preview._grants
    assert re.search(r"/domov\.html\?v=\d+$", frame.props["src"]) and frame.props["title"] == "Predogled: domov.html"
    await user.should_see("Predogled: domov.html")
    assert groups.tab("preview:domov.html") is not None                  # the tab finds the menu and closing


async def test_rename_page_to_non_html_closes_preview(user: User, project, opened) -> None:
    """The file is no longer an HTML page: the preview would show plain text — the tab closes, the token stops being
    valid."""
    groups = await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    token = _token(_frame(user))
    await _rename(user, "index.html", "index.txt")
    await wait_until(lambda: groups.tree.group_of("index.txt") is not None)
    await wait_until(lambda: groups.tree.group_of("preview:index.html") is None)
    assert groups.tree.group_of("preview:index.txt") is None
    assert _frame(user) is None and token not in preview._grants


async def test_closed_preview_revokes_token(user: User, project, opened) -> None:
    groups = await _workspace(user, project)
    user.find(marker="html-preview").click()
    await wait_until(lambda: _frame(user) is not None)
    token = _token(_frame(user))
    assert token in preview._grants
    UserInteraction(user, {groups.tab("preview:index.html")}, None).trigger("contextmenu", {"x": 1, "y": 1})
    user.find(marker="tab-close:preview:index.html").click()
    await wait_until(lambda: groups.tree.group_of("preview:index.html") is None)
    assert token not in preview._grants


async def _preview_in_folder(user: User, project):
    (project.root / "stran").mkdir()
    (project.root / "stran" / "o.html").write_text("<p>o</p>\n", encoding="utf-8")
    groups = await _workspace(user, project, None)
    user.find(marker="tree:stran").click()
    await user.should_see(marker="tree:stran/o.html")
    user.find(marker="tree:stran/o.html").click()
    await wait_until(lambda: groups.tree.group_of("stran/o.html") is not None and _with_mark(user, "html-preview"))
    user.find(marker="html-preview").click()
    await wait_until(lambda: groups.tree.group_of("preview:stran/o.html") is not None)
    return groups


async def test_renamed_folder_moves_preview(user: User, project, opened) -> None:
    groups = await _preview_in_folder(user, project)
    await _rename(user, "stran", "domov")
    await wait_until(lambda: groups.tree.group_of("preview:domov/o.html") is not None)
    assert groups.tree.group_of("preview:stran/o.html") is None
    assert re.search(r"/domov/o\.html\?v=\d+$", _frame(user).props["src"])


async def test_deleted_folder_closes_preview(user: User, project, opened, monkeypatch) -> None:
    monkeypatch.setattr(fileops, "trash_available", lambda _ctx, _rel: False)
    groups = await _preview_in_folder(user, project)
    user.find(marker="tree-wrap").trigger("contextmenu", {"rel": "stran", "x": 1, "y": 1})
    await user.should_see(marker="tree-menu:delete")
    user.find(marker="tree-menu:delete").click()
    await user.should_see(marker="confirm")
    _last(user, "confirm").click()
    await user.should_see("Koš ni na voljo — izbrišem trajno?")
    _last(user, "confirm").click()
    await wait_until(lambda: groups.tree.group_of("preview:stran/o.html") is None)
    assert _frame(user) is None


async def test_open_in_browser_edge_cases(user: User, project, opened) -> None:
    await _workspace(user, project, None)
    with user.client:
        await browser.open_in(project.root / "index.html", "Opera")       # the browser was removed meanwhile
    await user.should_see(t(browser.GONE))
    with user.client:
        await browser.open_in(project.root / "a.txt", "")                 # only HTML pages, never a program
    await user.should_see(t(browser.NOT_PAGE))
    (project.root / "index.html").unlink()
    with user.client:
        await browser.open_in(project.root / "index.html", "")
    await user.should_see("Datoteke ni več: index.html")
    assert opened == []


async def test_rename_to_html_shows_buttons(user: User, project, opened) -> None:
    groups = await _workspace(user, project, "a.txt")
    await _rename(user, "a.txt", "a.html")
    await wait_until(lambda: groups.tree.group_of("a.html") is not None)
    await wait_until(lambda: any(e.visible and all(a.visible for a in e.ancestors())
                              for e in _with_mark(user, "browser-button")))


def test_preview_tab_title_in_ui_language() -> None:
    """The preview tab's caption comes from the catalogue."""
    i18n.init("en")
    assert preview_tab._title("index.html") == "Preview: index.html"
