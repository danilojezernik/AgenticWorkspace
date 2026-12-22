"""Layout of the main window's panels (ARCHITECTURE §18.4): visibility, sizes, maximising, window thresholds.

The caller builds the dividers (`ui.splitter`) and hands them over with `attach`; the class keeps the state and
applies it to them.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from nicegui import run

from agenticworkspace import settings

MIN = {"left": 180, "right": 200, "bottom": 120}
MAX = 600
CENTRE_MIN = 360
RAIL = 48
WIDE, MID = 1100, 900

_VISIBLE_KEY = {k: f"ui.panel.{k}.visible" for k in MIN}
_SIZE_KEY = {"left": "ui.panel.left.width", "right": "ui.panel.right.width", "bottom": "ui.panel.bottom.height"}
_VIEW_KEY = "ui.panel.bottom.view"
VIEWS = ("terminal", "git")             # tool windows of the bottom area (one visible at a time, as in JetBrains)


def _stored_view() -> str:
    view = settings.get(_VIEW_KEY)
    return view if view in VIEWS else VIEWS[0]


class PanelLayout:
    def __init__(self, *, on_change: Callable[[], None] | None = None) -> None:
        self.on_change = on_change
        self.visible: dict[str, bool] = {k: bool(settings.get(key)) for k, key in _VISIBLE_KEY.items()}
        self.sizes: dict[str, int] = {n: int(settings.get(key)) for n, key in _SIZE_KEY.items()}
        self._saved = dict(self.sizes)
        self.bottom_view: str = _stored_view()
        self.bottom_max = False
        self.width = 1280
        self.overlay: str | None = None          # "left" / "right": a panel opened as an overlay drawer
        self.splitters: dict[str, Any] = {}
        self._applied: dict[str, int] = {}       # last applied size (not the user's choice)

    def attach(self, *, left: Any, right: Any, bottom: Any) -> None:
        self.splitters = {"left": left, "right": right, "bottom": bottom}
        self.apply()

    # --- calculation ----------------------------------------------------------------------------------------
    @property
    def mode(self) -> str:
        return "wide" if self.width >= WIDE else "mid" if self.width >= MID else "narrow"

    def _mode_allows(self, which: str) -> bool:
        if which == "right":
            return self.mode == "wide"
        if which == "left":
            return self.mode != "narrow"
        return True

    def docked(self, which: str) -> bool:
        """Whether the panel is actually shown in its divider (the user's choice and the window mode)."""
        return self.visible[which] and self._mode_allows(which)

    def shown(self, which: str) -> bool:
        """The panel is visible: docked or opened as a drawer."""
        return self.docked(which) or self.overlay == which

    def applied_size(self, which: str) -> int:
        """The applied (not saved) size; the centre keeps at least CENTRE_MIN."""
        size = max(MIN[which], min(MAX, self.sizes[which]))
        if which == "bottom":
            return size
        if self.overlay == which:
            return min(size, max(MIN[which], self.width - RAIL))
        other = "right" if which == "left" else "left"
        other_w = max(MIN[other], min(MAX, self.sizes[other])) if self.docked(other) else 0
        free = self.width - RAIL - CENTRE_MIN
        if which == "right":                      # the left one has priority; the right one gets the rest
            other_w = min(other_w, max(MIN["left"], free - MIN["right"]))
        return max(MIN[which], min(size, free - other_w))

    # --- actions --------------------------------------------------------------------------------------------
    def toggle(self, which: str) -> None:
        if not self._mode_allows(which):
            self.overlay = None if self.overlay == which else which      # narrow window: a drawer, the setting stays
        else:
            self.visible[which] = not self.visible[which]
            self.overlay = None
            if which == "bottom" and not self.visible[which]:
                self.bottom_max = False
            settings.set(_VISIBLE_KEY[which], self.visible[which])
        self._changed()

    def bottom_shown(self, view: str) -> bool:
        """The bottom tool window `view` is visible (the panel is open or maximised and shows that window)."""
        return (self.visible["bottom"] or self.bottom_max) and self.bottom_view == view

    def show_bottom(self, view: str = "terminal") -> None:
        """Show the bottom panel with window `view` (Terminal by default: a new session at the bottom must not stay
        hidden)."""
        if view != self.bottom_view:
            self.bottom_view = view
            settings.set(_VIEW_KEY, view)
        if not self.visible["bottom"]:
            self.toggle("bottom")
        else:
            self._changed()

    def toggle_view(self, view: str) -> None:
        """A window icon on the left rail: a shown window hides the panel, otherwise the panel shows that window."""
        if self.bottom_shown(view):
            self.toggle("bottom")
        else:
            self.show_bottom(view)

    def close_overlay(self) -> None:
        if self.overlay:
            self.overlay = None
            self._changed()

    def set_bottom_max(self, on: bool) -> None:
        self.bottom_max = bool(on)
        if on and not self.visible["bottom"]:
            self.visible["bottom"] = True
            settings.set(_VISIBLE_KEY["bottom"], True)
        self._changed()

    def on_width(self, width: int) -> None:
        width = int(width)
        if width <= 0 or width == self.width:
            return
        self.width = width
        if self.overlay and self.docked(self.overlay):
            self.overlay = None
        self._changed()

    def reload_from_settings(self) -> None:
        """The Settings window changed a panel's visibility or size: take the saved values and apply them."""
        self.visible = {k: bool(settings.get(key)) for k, key in _VISIBLE_KEY.items()}
        self.bottom_view = _stored_view()
        for name, key in _SIZE_KEY.items():
            stored = int(settings.get(key))
            if stored != self._saved.get(name):     # the window changed it; an unsaved drag stays
                self.sizes[name] = self._saved[name] = stored
        self._changed()

    def remember(self, which: str, value: Any) -> None:
        """Dragging a handle: remember the size only for a panel that is actually docked."""
        if value is None or not self.docked(which) or int(value) < MIN[which] or int(value) == self._applied.get(which):
            return
        self.sizes[which] = min(MAX, int(value))

    async def flush_sizes(self) -> None:
        for name, value in self.sizes.items():
            if self._saved.get(name) != value:
                self._saved[name] = value
                await run.io_bound(settings.set, _SIZE_KEY[name], value)

    # --- applying -------------------------------------------------------------------------------------------
    def apply(self) -> None:
        for which, sp in self.splitters.items():
            over = self.overlay == which
            if self.docked(which) or (which == "bottom" and self.bottom_max):
                size = self.applied_size(which)
                self._applied[which] = size
                sp.props["limits"] = [MIN[which], MAX]
                sp.set_value(size)
                sp.classes(remove="aw-collapsed")
            else:
                self._applied[which] = 0
                sp.props["limits"] = [0, 0]
                sp.set_value(0)
                sp.classes(add="aw-collapsed")
            if over:                                  # drawer: the panel floats over the centre, the divider stays at 0
                sp.style(f"--aw-ov-w:{self.applied_size(which)}px")
            sp.classes(add="aw-pane--overlay" if over else "", remove="" if over else "aw-pane--overlay")
            if which == "bottom":
                sp.classes(add="aw-split--max" if self.bottom_max else "",
                           remove="" if self.bottom_max else "aw-split--max")
            sp.update()

    def _changed(self) -> None:
        self.apply()
        if self.on_change:
            self.on_change()
