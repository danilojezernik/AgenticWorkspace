"""Main window theme: the choice in the theme menu, applying it everywhere at once, the Settings window."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from nicegui import Client, helpers, run, ui

from agenticworkspace import settings
from agenticworkspace.ui import settings as settings_dialog
from agenticworkspace.ui.components import theme

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")


async def is_dark(client: Client) -> bool:
    t = theme.get_theme(settings.get("ui.theme"))
    if t is not None:
        return t.dark
    if helpers.is_user_simulation():
        return True
    try:
        await asyncio.wait_for(client.connected(), 5)
    except TimeoutError:
        return True
    return await system_dark()


async def system_dark() -> bool:
    """Whether the system has a dark theme (`prefers-color-scheme`); dark in tests and on an error."""
    if helpers.is_user_simulation():
        return True
    try:
        return bool(await ui.run_javascript("matchMedia('(prefers-color-scheme: dark)').matches", timeout=3))
    except TimeoutError:
        return True


class Appearance:
    """UI theme: the choice in the menu, immediate use and settings."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    # --- theme ---
    def update_theme_button(self) -> None:
        current = settings.get("ui.theme")
        for key, mark in self.ws.chrome.theme_marks.items():
            mark.set_visibility(key == current)

    async def set_theme(self, key: str) -> None:
        """A choice in the theme menu: applies at once (tokens, Quasar, CodeMirror, xterm) and is saved in
        `ui.theme`."""
        self.ws.chrome.theme_menu.close()
        if key == settings.get("ui.theme"):
            return
        await run.io_bound(settings.set, "ui.theme", key)
        await self.apply_theme_now(key)

    async def apply_theme_now(self, key: str) -> None:
        """Apply theme `key` (already saved) everywhere: tokens, Quasar, CodeMirror, xterm, the theme menu."""
        t = theme.get_theme(key)
        dark_now = t.dark if t is not None else await system_dark()
        self.ws.state.dark, self.ws.state.cm_theme = dark_now, theme.editor_theme(dark_now)
        theme.set_body_theme(key)
        self.ws.dark_mode.set_value(None if t is None else dark_now)
        theme.apply_look("ui.code_font")          # the theme's code font (Islands: JetBrains Mono); terminals: set_dark
        for e in self.ws.centre.editors.values():
            e.set_theme(self.ws.state.cm_theme)
        item = self.ws.conflicts.active_merge()
        if item is not None:
            item.set_theme(self.ws.state.cm_theme)
        self.ws.dock.set_dark(dark_now)
        self.update_theme_button()

    async def on_settings_applied(self, key: str) -> None:
        """Settings window: theme, density, font and panels apply at once (the workspace does not reload)."""
        if key == "ui.theme":
            await self.apply_theme_now(settings.get("ui.theme"))
        elif key.startswith("ui.panel."):
            self.ws.layout.reload_from_settings()
        else:
            theme.apply_look(key)

    def open_settings(self) -> None:
        settings_dialog.open_settings(on_applied=self.on_settings_applied, project_id=self.ws.ctx.id)
