"""The tree context menu items and the reasons for disabling them (pure functions, no drawing)."""
from __future__ import annotations

import pytest

from agenticworkspace import i18n
from agenticworkspace.core.browsers import Browser, Browsers
from agenticworkspace.projects.fileops import Clip
from agenticworkspace.ui.components import tree_menu
from agenticworkspace.ui.components.tree_menu import EMPTY_CLIP, NOT_GIT, PROTECTED, ROOT, MenuState, Target

ROOT_T = Target("", True)
FILE = Target("a.txt", False)
GIT = Target(".git/hooks", True)
CLIP = Clip("a.txt", False, "copy")


@pytest.mark.parametrize(("key", "t", "s", "reason"), [
    ("delete", ROOT_T, MenuState(), ROOT),
    ("cut", ROOT_T, MenuState(), ROOT),
    ("refactor_rename", ROOT_T, MenuState(), ROOT),          # a sub-item inherits the parent's reason
    ("gitignore", ROOT_T, MenuState(is_git=True), ROOT),
    ("copy_path", ROOT_T, MenuState(), ""),
    ("copy_rel", ROOT_T, MenuState(), ""),
    ("new", ROOT_T, MenuState(), ""),
    ("new", GIT, MenuState(), PROTECTED),
    ("new:py", GIT, MenuState(), PROTECTED),
    ("copy", GIT, MenuState(), ""),
    ("paste", GIT, MenuState(clip=CLIP), PROTECTED),
    ("paste", FILE, MenuState(), EMPTY_CLIP),
    ("paste", FILE, MenuState(clip=CLIP), ""),
    ("gitignore", FILE, MenuState(is_git=False), NOT_GIT),
    ("gitignore", FILE, MenuState(is_git=True), ""),
    ("delete", FILE, MenuState(), ""),
    ("reveal", ROOT_T, MenuState(), ""),                     # root: Explorer selects it in the parent folder
    ("reveal", GIT, MenuState(), ""),                        # .git is only shown, not changed
    ("reveal", FILE, MenuState(), ""),
])
def test_reasons(key, t, s, reason) -> None:
    assert tree_menu.reason(key, t, s) == (i18n.t(reason) if reason else "")


def test_top_actions_order() -> None:
    groups = tree_menu.top_actions(FILE, MenuState(is_git=True))
    assert [[a.key for a in g] for g in groups] == [
        ["new"], ["cut", "copy", "copy_path", "paste"], ["rename", "refactor", "delete"], ["reveal", "gitignore"]]
    by_key = {a.key: a for g in groups for a in g}
    assert by_key["reveal"].label == "Pokaži v Raziskovalcu"
    assert by_key["cut"].shortcut == "Ctrl+X"
    assert by_key["rename"].shortcut == "Shift+F6"
    assert by_key["delete"].shortcut == "Delete"
    assert by_key["paste"].reason == i18n.t(EMPTY_CLIP)
    with_terminal = tree_menu.top_actions(FILE, MenuState(terminal=True))
    assert [a.key for a in with_terminal[-1]] == ["reveal", "terminal", "gitignore"]
    new = tree_menu.sub_actions("new", FILE, MenuState())
    assert len(new) == 10
    assert (new[0].key, new[0].label) == ("new:file", "Datoteka")
    assert [a.key for a in tree_menu.sub_actions("copy_path", FILE, MenuState())] == ["copy_abs", "copy_rel"]
    assert [a.key for a in tree_menu.sub_actions("refactor", FILE, MenuState())] == ["refactor_rename"]


# --- HTML: Preview and Open in browser (task 6) ---------------------------------------------------------------------
PAGE = Target("splet/index.HTML", False)
CHROME = Browser("Google_Chrome", "Google Chrome", r"C:\c\chrome.exe")
EDGE = Browser("Microsoft_Edge", "Microsoft Edge", r"C:\e\msedge.exe")


def test_html_has_opening_on_top() -> None:
    groups = tree_menu.top_actions(PAGE, MenuState(preview=True))
    assert [a.key for a in groups[0]] == ["preview", "browser"]
    assert [a.label for a in groups[0]] == ["Predogled", "Odpri v brskalniku"]
    assert [a.key for a in groups[1]] == ["new"]
    assert "browser" in tree_menu.SUBMENUS


def test_no_preview_only_browser() -> None:
    """A tree without a preview host (e.g. standalone in a test) offers only the browser."""
    assert [a.key for a in tree_menu.top_actions(PAGE, MenuState())[0]] == ["browser"]


@pytest.mark.parametrize("t", [FILE, ROOT_T, Target("splet.html", True), Target("a.html.txt", False)])
def test_no_opening_for_others(t) -> None:
    keys = {a.key for g in tree_menu.top_actions(t, MenuState(preview=True)) for a in g}
    assert not keys & {"preview", "browser"}


def test_browsers_in_submenu() -> None:
    s = MenuState(browsers=Browsers((CHROME, EDGE), EDGE))
    pod = tree_menu.sub_actions("browser", PAGE, s)
    assert [(a.key, a.label) for a in pod] == [
        ("browser:", "Privzeti brskalnik (Microsoft Edge)"),
        ("browser:Google_Chrome", "Google Chrome"),
        ("browser:Microsoft_Edge", "Microsoft Edge"),
    ]
    assert all(a.icon == "public" for a in pod)


def test_no_known_browsers_only_default() -> None:
    """The registry does not tell the default: the page opens with the program Windows has for `.html` — that can also
    be an editor, so the caption does not promise a browser."""
    pod = tree_menu.sub_actions("browser", PAGE, MenuState())
    assert [(a.key, a.label) for a in pod] == [("browser:", "Privzeti program za HTML")]
    pod = tree_menu.sub_actions("browser", PAGE, MenuState(browsers=Browsers((CHROME,), None)))
    assert [a.label for a in pod] == ["Privzeti program za HTML", "Google Chrome"]


def test_preview_in_git_unavailable_browser_available() -> None:
    t = Target(".git/index.html", False)
    assert tree_menu.reason("preview", t, MenuState(preview=True)) == i18n.t(PROTECTED)
    assert tree_menu.reason("browser:Google_Chrome", t, MenuState()) == ""      # only looks, does not change
