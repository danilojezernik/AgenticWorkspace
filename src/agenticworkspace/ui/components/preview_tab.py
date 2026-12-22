"""The "Preview" tab: a project HTML page in a frame, as the browser shows it (serving and sandbox: `ui/preview.py`).
Shows the saved version on disk; refreshes on save (the editor or another program — `CentreTabs.files_changed`) and
with a button. A new address version (`?v=`) reloads the frame."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from nicegui import ui

from agenticworkspace.i18n import t
from agenticworkspace.projects import tree
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui import preview
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.browser import BrowserButton

PREFIX = "preview:"
RELOAD_LABEL = "preview.reload"
FOLLOWS_SAVES = "preview.follows_saves"
RELOAD_TIP = "preview.reload_tip"


def tab_key(rel: str) -> str:
    return f"{PREFIX}{rel}"


def _title(name: str) -> str:
    return t("preview.tab_title", name=name)


class PreviewTab:
    def __init__(self, ctx: ProjectContext, rel: str, tabs: ui.tabs, panels: ui.tab_panels,
                 on_close: Callable[[PreviewTab], None]) -> None:
        self.ctx = ctx
        self.rel = rel
        self.key = tab_key(rel)
        self.name = rel.rpartition("/")[2]
        self.version = 0
        self.token = preview.grant(ctx)       # the page sees it in its address: valid only while the tab is open
        title = _title(self.name)
        with tabs:
            with ui.tab(self.key, label="").props("no-caps") as self.tab:
                ui.icon("visibility").classes("text-base")
                self._tab_label = ui.label(title).classes("aw-tab-title")
                theme.attrs(ui.icon("close").classes("aw-tab-x").props("role=button tabindex=0"),
                            {"aria-label": t("common.close_tab")}) \
                    .on("click.stop", lambda: on_close(self))
        with panels:
            with ui.tab_panel(self.tab) as self.panel:
                with ui.row().classes("aw-filebar"):
                    self._path_label = ui.label(rel).classes("aw-mono aw-name aw-fill")
                    ui.label(t(FOLLOWS_SAVES)).classes("aw-note aw-preview-note")
                    with ui.element("div").classes("aw-web-tools"):
                        reload = ui.button(icon="refresh", color=None, on_click=self.reload) \
                            .classes("aw-btn aw-btn--sm aw-btn--ghost").props("no-caps").mark("preview-refresh")
                        theme.attrs(reload, {"aria-label": t(RELOAD_LABEL)})
                        reload.tooltip(t(RELOAD_TIP))
                        BrowserButton(self.path)
                self.frame = theme.attrs(ui.element("iframe").classes("aw-preview"), {
                    "src": preview.url_for(self.token, rel, self.version), "sandbox": preview.SANDBOX,
                    "title": title, "referrerpolicy": "no-referrer"}).mark("preview-frame")

    def path(self) -> Path:
        return tree.safe_join(self.ctx, self.rel)

    def reload(self) -> None:
        self.version += 1
        theme.attrs(self.frame, {"src": preview.url_for(self.token, self.rel, self.version)})
        self.frame.update()

    def retarget(self, rel: str) -> None:
        """The page was renamed or moved (tree): the tab gets the new path and key (the tab's and panel's name — the
        groups find it by it), the frame loads the new path. The token stays: it is valid for the project, not the
        path."""
        self.rel = rel
        self.key = tab_key(rel)
        self.name = rel.rpartition("/")[2]
        for el in (self.tab, self.panel):
            el._props["name"] = self.key
            el.update()
        self._tab_label.set_text(_title(self.name))
        self._path_label.set_text(rel)
        theme.attrs(self.frame, {"title": _title(self.name)})
        self.reload()

    def close(self) -> None:
        """Revokes the token (closing the tab or the page); the caller removes the elements."""
        preview.revoke(self.token)
