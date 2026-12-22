"""The file tree's context menu (modelled on JetBrains): for an HTML page first Preview and Open in browser ›, then
New ›, Cut, Copy, Copy path ›, Paste, Rename…, Refactor ›, Delete…, Show in Explorer, Open terminal here, Add to
.gitignore.

Pure functions compute the items and the reasons for disabling from the target (a row or the root) and the state;
`render` draws them in the branch-menu style. Every action goes through one call `on_action(key, target_rel)`."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from nicegui import ui

from agenticworkspace.core.browsers import Browsers
from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops, tree
from agenticworkspace.ui.components.branch_menu import _SUBMENU, Action, OnAction, keyboard_nav, render_actions
from agenticworkspace.ui.components.browser import OPEN_LABEL, browser_items
from agenticworkspace.ui.preview import is_html

ROOT = "tree.menu.root"
PROTECTED = "fileops.protected"     # = fileops.protected_message()
EMPTY_CLIP = "tree.menu.empty_clip"
NOT_GIT = "fileops.not_git"
SUBMENUS = ("new", "copy_path", "refactor", "browser")
MARKER = "tree-menu"

_LABELS = {"new": "tree.menu.new", "cut": "tree.menu.cut", "copy": "common.copy", "copy_path": "tree.menu.copy_path",
           "paste": "editor.menu.paste", "rename": "tree.menu.rename", "refactor": "tree.menu.refactor",
           "delete": "tree.menu.delete", "reveal": "tree.menu.reveal", "terminal": "tree.menu.terminal",
           "gitignore": "tree.menu.gitignore", "preview": "editor.preview", "browser": OPEN_LABEL}
SHORTCUTS = {"cut": "Ctrl+X", "copy": "Ctrl+C", "paste": "Ctrl+V", "rename": "Shift+F6", "delete": "Delete"}
_NOT_ON_ROOT = {"cut", "copy", "rename", "refactor", "delete", "gitignore"}
_NOT_PROTECTED = {"new", "cut", "paste", "rename", "refactor", "delete", "gitignore", "preview"}
_PARENT = {"copy_abs": "copy_path", "copy_rel": "copy_path", "refactor_rename": "refactor"}


@dataclass(frozen=True)
class Target:
    rel: str                    # "" = the project root
    is_dir: bool


@dataclass(frozen=True)
class MenuState:
    clip: fileops.Clip | None = None
    is_git: bool = False
    terminal: bool = False      # the tree can open a terminal (the "Open terminal here" item)
    preview: bool = False       # the tree can open the "Preview" tab (HTML pages)
    browsers: Browsers | None = None    # browsers for the "Open in browser" submenu (None: only the system default)


def _parent(key: str) -> str:
    head, sep, _rest = key.partition(":")
    return head if sep and head in ("new", "browser") else _PARENT.get(key, key)


def reason(key: str, target: Target, s: MenuState) -> str:
    """Why an action (also a subitem or a key in the tree) is not available; empty = allowed."""
    key = _parent(key)
    if target.rel == "" and key in _NOT_ON_ROOT:
        return t(ROOT)
    if fileops.is_protected(target.rel) and key in _NOT_PROTECTED:
        return t(PROTECTED)
    if key == "paste" and s.clip is None:
        return t(EMPTY_CLIP)
    if key == "gitignore" and not s.is_git:
        return t(NOT_GIT)
    return ""


def _action(key: str, target: Target, s: MenuState) -> Action:
    return Action(key, t(_LABELS[key]), reason(key, target, s), SHORTCUTS.get(key, ""))


def top_actions(target: Target, s: MenuState) -> list[list[Action]]:
    """Groups of the top menu's items (a line between groups)."""
    last = ["reveal", "terminal", "gitignore"] if s.terminal else ["reveal", "gitignore"]
    groups = [["new"], ["cut", "copy", "copy_path", "paste"], ["rename", "refactor", "delete"], last]
    if not target.is_dir and is_html(target.rel):
        groups.insert(0, ["preview", "browser"] if s.preview else ["browser"])
    return [[_action(k, target, s) for k in group] for group in groups]


def sub_actions(key: str, target: Target, s: MenuState) -> list[Action]:
    if key == "new":
        return [Action(f"new:{k.key}", k.label, reason("new", target, s), icon=tree.icon_for("x" + k.ext, k.is_dir))
                for k in fileops.NEW_KINDS]
    if key == "browser":
        return [Action(f"browser:{k}", label, reason(key, target, s), icon="public")
                for k, label in browser_items(s.browsers)]
    if key == "copy_path":
        pairs = [("copy_abs", "tree.menu.copy_abs"), ("copy_rel", "tree.menu.copy_rel")]
    elif key == "refactor":
        pairs = [("refactor_rename", "tree.menu.rename")]
    else:
        return []
    return [Action(k, t(label), reason(k, target, s)) for k, label in pairs]


def _submenu(a: Action, target: Target, s: MenuState, on_action: OnAction, close: Callable[[], None]) -> None:
    with ui.menu_item(auto_close=False).classes("aw-bm-item").props("aria-haspopup=menu") \
            .mark(f"{MARKER}:{a.key}") as item:
        ui.label(a.label).classes("aw-bm-name")
        ui.icon("chevron_right").classes("aw-bm-ic").props("aria-hidden=true")
        if a.reason:
            item.disable()
            ui.tooltip(a.reason)
            return
        with ui.menu().props(_SUBMENU).classes("aw-bm aw-bm-sub") as sub:
            def close_both() -> None:
                sub.close()
                close()

            render_actions(sub_actions(a.key, target, s), target.rel, on_action, MARKER, close_both)
        keyboard_nav(sub)
        sub.on("keydown.left", sub.close)
    item.on("keydown.right", sub.open)


def render(target: Target, s: MenuState, on_action: OnAction, close: Callable[[], None]) -> None:
    """Menu items for target `target` in the current element (the tree menu)."""
    for i, group in enumerate(top_actions(target, s)):
        if i:
            ui.separator()
        for a in group:
            if a.key in SUBMENUS:
                _submenu(a, target, s, on_action, close)
            else:
                render_actions([a], target.rel, on_action, MARKER, close)
