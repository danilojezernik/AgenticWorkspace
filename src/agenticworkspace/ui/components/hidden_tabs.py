"""The ▾ "Hidden tabs" button for a tab row (centre and dock, DESIGN §6.3): the row has no scroll arrows; the menu
lists the tabs not fully visible in the row. The browser measures which (`assets/tabs.js`), the server maps the ids
to this row's tabs and builds the menu (design 2026-11-29-seznam-skritih-zavihkov)."""
from __future__ import annotations

from collections.abc import Callable

from nicegui import ui

from agenticworkspace.i18n import t
from agenticworkspace.ui.components import theme

_CLICK_JS = "(e) => emit({ids: window.awTabs ? window.awTabs.hidden(e.currentTarget) : []})"


def tab_title(tab: ui.element) -> str:
    """A tab's human name: the first non-empty mark in it (editor, diff, terminal), otherwise the caption (`label`),
    otherwise the name — a ▾ menu item is never empty."""
    label = next((e for e in tab.descendants() if isinstance(e, ui.label) and e.text.strip()), None)
    if label is not None:
        return label.text
    return str(tab.props.get("label") or tab.props.get("name") or "")


class HiddenTabs:
    """▾ right after `tabs` (in the current container); picking an item calls `on_pick(tab name)`."""

    def __init__(self, tabs: ui.tabs, on_pick: Callable[[str], object], *, mark: str) -> None:
        self._tabs = tabs
        self._on_pick = on_pick
        label = t("editor.groups.hidden_tabs")
        with theme.attrs(ui.button(icon="expand_more", color=None).classes("aw-btn aw-btn--icon aw-tab-more")
                         .props("flat aria-haspopup=menu aria-expanded=false"), {"aria-label": label}) \
                .mark(f"hidden-tabs {mark}") as self.button:
            theme.menu_tip(label)
            self.menu = ui.menu().props("no-parent-event").classes("aw-bm")
        self.menu.on_value_change(
            lambda e: self.button.props(f"aria-expanded={'true' if e.value else 'false'}"))
        self.button.on("click", self._open, js_handler=_CLICK_JS)

    def _open(self, e) -> None:
        if self.menu.value:          # toggle: Quasar does not count an anchor click as outside; the menu would stay
            self.menu.close()
            return
        args = e.args if isinstance(e.args, dict) else {}
        ids = args.get("ids")
        wanted = {i for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()
        hidden = [t for t in self._tabs.default_slot.children if t.html_id in wanted]   # the row's order
        self.menu.clear()
        with self.menu:
            for tab in hidden:
                name = tab.props.get("name")
                ui.menu_item(tab_title(tab), on_click=lambda name=name: self._pick(name)) \
                    .mark(f"hidden-tab:{name}")
        if hidden:
            self.menu.open()

    def _pick(self, name: str) -> None:
        """A tab that meanwhile disappeared from the row (closed, moved) does nothing — otherwise the row would get a
        value without a tab (an empty panel in the dock)."""
        if any(t.props.get("name") == name for t in self._tabs.default_slot.children):
            self._on_pick(name)
