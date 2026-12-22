"""The system browser: opening an address (links in the terminal, GitHub) and a project file (HTML pages).

If the address cannot be opened (no default browser), a notice shows the address and offers "Copy address". The
caller checks which addresses are allowed. An HTML page is opened by the split button "Open in browser | ▾" (the
editor's file bar and the Preview tab) or the tree submenu; both offer the same list (`browser_items`)."""
from __future__ import annotations

import webbrowser
from collections.abc import Callable
from pathlib import Path

from nicegui import run, ui

from agenticworkspace.core import browsers
from agenticworkspace.i18n import t
from agenticworkspace.ui import preview
from agenticworkspace.ui.components import theme, toast
from agenticworkspace.ui.components.branch_menu import keyboard_nav

# the registry does not name the default: the system opens the page with the program Windows has for `.html`
# (may be an editor)
DEFAULT_PROGRAM = "browser.default_program"
OPEN_LABEL = "browser.open"
PICK_LABEL = "browser.pick"
GONE = "browser.gone"
NOT_PAGE = "browser.not_page"


async def open_url(url: str) -> bool:
    """Returns whether the browser accepted the address."""
    opened = await run.io_bound(webbrowser.open, url)
    if opened is False:         # None: the app is shutting down (`run.io_bound`), a notice no longer makes sense
        def copy() -> None:
            ui.clipboard.write(url)
            toast.notify(t("browser.url_copied"), type="info")
        toast.notify(t("browser.open_failed"), type="warning", caption=t("browser.open_manually", url=url),
                     action=toast.Action(t("browser.copy_url"), copy))
    return bool(opened)


def browser_items(found: browsers.Browsers | None) -> list[tuple[str, str]]:
    """(key, caption) for choosing a browser: first the default ("" — also when the registry does not name it: the
    system opens it), then the installed ones by name."""
    default = found.default if found is not None else None
    items = [("", t("browser.default", name=default.name) if default is not None else t(DEFAULT_PROGRAM))]
    return items + [(b.key, b.name) for b in (found.installed if found is not None else ())]


async def open_in(path: Path, key: str) -> None:
    """Opens an HTML page in the browser with key `key` ("" = default). Errors are reported by a notice. Other files are
    refused: without a default browser `os.startfile` would run them (e.g. `.bat`)."""
    if not preview.is_html(path.name):
        toast.notify(t(NOT_PAGE), type="warning")
        return
    found = browsers.cached()
    chosen = found.find(key)
    if key and chosen is None:
        toast.notify(t(GONE), type="warning")
        return
    if not await run.io_bound(path.is_file):
        toast.notify(t("browser.file_gone", name=path.name), type="warning")
        return
    try:
        await run.io_bound(browsers.open_file, path, chosen)
    except OSError as exc:
        toast.notify(t("browser.start_failed", error=exc.strerror or exc), type="negative")


class BrowserButton:
    """The split button (`.aw-splitbtn`): the main part opens the default browser, ▾ lists the default and the installed
    ones. The list is re-read when the menu opens (`browsers.cached`) and redrawn only if it changed."""

    def __init__(self, path: Callable[[], Path]) -> None:
        self._path = path
        self._shown: browsers.Browsers | None = None
        with ui.element("div").classes("aw-splitbtn") as self.root:
            self.main = ui.button(t(OPEN_LABEL), icon="public", color=None, on_click=lambda: self.pick("")) \
                .classes("aw-btn aw-btn--sm aw-splitbtn-main").props("no-caps").mark("browser-button")
            with self.main:
                self.tip = ui.tooltip("")
            with ui.button(icon="expand_more", color=None, on_click=self._fill) \
                    .classes("aw-btn aw-btn--sm aw-splitbtn-more").mark("browser-more") as more:
                theme.attrs(more, {"aria-haspopup": "menu", "aria-label": t(PICK_LABEL)})
                theme.menu_tip(t(PICK_LABEL))
                self.menu = ui.menu().classes("aw-bm aw-bm-sub").mark("browser-menu")
        keyboard_nav(self.menu)
        self._fill()

    def _fill(self) -> None:
        found = browsers.cached()
        if found == self._shown:
            return
        self._shown = found
        default = found.default
        self.tip.set_text(t("browser.open_default_tip", name=default.name) if default is not None
                          else t("browser.open_program_tip"))
        self.menu.clear()
        with self.menu:
            for key, label in browser_items(found):
                with ui.menu_item(on_click=lambda _e, k=key: self.pick(k)).classes("aw-bm-item") \
                        .mark(f"browser:{key}"):
                    ui.icon("public").classes("aw-bm-ic").props("aria-hidden=true")
                    ui.label(label).classes("aw-bm-name")
                if key == "" and found.installed:
                    ui.separator()

    async def pick(self, key: str) -> None:
        await open_in(self._path(), key)
