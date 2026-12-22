"""Main window keyboard: shortcuts, modal windows and Search Everywhere."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nicegui import ui

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")


def shortcut(e, *, is_git: bool, has_dock: bool) -> str | None:
    """Shortcut name for key `e` (JetBrains) or None; `is_git`/`has_dock` = a Git project / the session dock already
    exists."""
    m = e.modifiers
    if e.key == "Escape":
        return "esc"
    if e.key.name in ("j", "J") and m.ctrl and not m.shift and not m.alt:
        return "dock"
    if e.key.name in ("b", "B") and m.ctrl and m.shift and not m.alt:
        return "branches"
    if e.key.name == "Tab" and m.ctrl and not m.alt and has_dock:
        return "cycle"
    if e.key.name == "9" and m.alt and not m.ctrl and not m.shift:      # like the Git icon: without Git an empty state
        return "gitlog"
    if e.key.name in ("s", "S") and m.ctrl and m.alt and not m.shift:      # JetBrains: Settings
        return "settings"
    # Git as in JetBrains: Ctrl+Shift+K push, Ctrl+K commit, Ctrl+T pull (the terminal is exempt: xterm = textarea)
    if e.key.name in ("k", "K") and m.ctrl and not m.alt and is_git:
        return "push" if m.shift else "commit"
    if e.key.name in ("t", "T") and m.ctrl and not m.shift and not m.alt and is_git:
        return "pull"
    return None


class Keys:
    """Window shortcuts (not over a modal window), focus in the editor and Search Everywhere."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    def modal_open(self) -> bool:
        return any(isinstance(el, ui.dialog) and el.value for el in list(self.ws.client.elements.values()))

    async def focus_in_editor(self) -> bool:
        """Focus in the editor (CodeMirror): there Ctrl+Shift+K deletes a line, so push does not open."""
        try:
            return bool(await ui.run_javascript(
                "!!(document.activeElement && document.activeElement.closest('.cm-editor'))", timeout=1.0))
        except Exception:               # the browser did not answer: the Push window sends nothing unconfirmed
            return False

    async def on_key(self, e) -> None:
        if not e.action.keydown or e.action.repeat:     # a held key: the action only once (no repeats)
            return
        key = shortcut(e, is_git=self.ws.ctx.is_git, has_dock=self.ws.dock is not None)
        # shortcuts do not reach behind a modal window (Esc closes it); elements are inspected only for a known shortcut
        if key is None or self.modal_open():
            return
        if key == "esc":
            self.ws.layout.close_overlay()
        elif key == "dock":
            self.ws.layout.toggle_view("terminal")
        elif key == "branches":
            await self.ws.actions.open_branch_menu(from_keyboard=True)
        elif key == "gitlog":
            self.ws.layout.toggle_view("git")
        elif key == "settings":
            self.ws.appearance.open_settings()
        elif key == "push":
            if not await self.focus_in_editor():
                await self.ws.actions.branch_action("push", None)
        elif key in ("commit", "pull"):
            await self.ws.actions.branch_action(key, None)
        else:
            self.ws.dock.cycle(-1 if e.modifiers.shift else 1)

    def search_everywhere(self, _e=None) -> None:
        if not self.modal_open():                # not over another window; an open search is modal too (no duplicates)
            self.ws.search.open()
