"""Main window shortcuts (`keys.shortcut`) as a pure function: no page and no NiceGUI client."""
from types import SimpleNamespace

from nicegui.events import KeyboardKey, KeyboardModifiers

from agenticworkspace.ui.workspace.keys import shortcut


def _e(name: str, *, ctrl: bool = False, shift: bool = False, alt: bool = False):
    return SimpleNamespace(key=KeyboardKey(name=name, code="", location=0),
                           modifiers=KeyboardModifiers(alt=alt, ctrl=ctrl, meta=False, shift=shift))


def test_shortcuts_follow_jetbrains() -> None:
    def s(e, is_git=True, has_dock=True):
        return shortcut(e, is_git=is_git, has_dock=has_dock)
    assert s(_e("Escape")) == "esc"
    assert s(_e("j", ctrl=True)) == "dock"
    assert s(_e("B", ctrl=True, shift=True)) == "branches"
    assert s(_e("Tab", ctrl=True)) == "cycle" and s(_e("Tab", ctrl=True), has_dock=False) is None
    assert s(_e("9", alt=True)) == "gitlog"
    assert s(_e("s", ctrl=True, alt=True)) == "settings"
    assert s(_e("K", ctrl=True, shift=True)) == "push" and s(_e("k", ctrl=True)) == "commit"
    assert s(_e("k", ctrl=True), is_git=False) is None and s(_e("t", ctrl=True), is_git=False) is None
    assert s(_e("t", ctrl=True)) == "pull"
    assert s(_e("a", ctrl=True)) is None
