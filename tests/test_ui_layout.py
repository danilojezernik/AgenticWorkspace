"""PanelLayout (ARCHITECTURE §18.4): maximising, window thresholds, centre ≥ 360 px, saving the visibility."""
from agenticworkspace import settings
from agenticworkspace.ui.components.layout import CENTRE_MIN, RAIL, PanelLayout


class FakeSplitter:
    def __init__(self) -> None:
        self.props: dict = {}
        self.value = None
        self.cls: set[str] = set()
        self.styles: list[str] = []

    def set_value(self, v) -> None:
        self.value = v

    def classes(self, add: str = "", remove: str = "") -> "FakeSplitter":
        self.cls -= set(remove.split())
        self.cls |= set(add.split())
        return self

    def style(self, s: str) -> "FakeSplitter":
        self.styles.append(s)
        return self

    def update(self) -> None:
        pass


def _layout(width: int = 1280) -> tuple[PanelLayout, dict[str, FakeSplitter]]:
    lay = PanelLayout()
    sp = {k: FakeSplitter() for k in ("left", "right", "bottom")}
    lay.width = width
    lay.attach(left=sp["left"], right=sp["right"], bottom=sp["bottom"])
    return lay, sp


def test_maximise_shows_bottom_panel_and_is_not_saved() -> None:
    assert settings.get("ui.panel.bottom.visible") is False
    lay, sp = _layout()
    assert "aw-collapsed" in sp["bottom"].cls and sp["bottom"].value == 0
    lay.set_bottom_max(True)
    assert "aw-split--max" in sp["bottom"].cls
    assert "aw-collapsed" not in sp["bottom"].cls and sp["bottom"].value == 240
    lay.set_bottom_max(False)
    assert "aw-split--max" not in sp["bottom"].cls
    assert sp["bottom"].value == 240                       # the previous height
    assert lay.bottom_max is False


def test_maximise_does_not_store_a_setting() -> None:
    lay, _ = _layout()
    lay.set_bottom_max(True)
    lay.set_bottom_max(False)
    assert settings.get("ui.panel.bottom.height") == 240


def test_window_thresholds_hide_side_panels_without_changing_settings() -> None:
    lay, sp = _layout()
    lay.on_width(1000)
    assert lay.mode == "mid"
    assert sp["right"].value == 0 and "aw-collapsed" in sp["right"].cls
    assert sp["left"].value > 0
    lay.on_width(850)
    assert lay.mode == "narrow"
    assert sp["left"].value == 0 and "aw-collapsed" in sp["left"].cls
    assert settings.get("ui.panel.left.visible") is True
    assert settings.get("ui.panel.right.visible") is True
    lay.on_width(1400)
    assert sp["left"].value == 248 and sp["right"].value == 264


def test_drawer_in_narrow_window() -> None:
    lay, sp = _layout(850)
    lay.toggle("left")
    assert lay.overlay == "left" and "aw-pane--overlay" in sp["left"].cls
    assert settings.get("ui.panel.left.visible") is True
    lay.close_overlay()
    assert lay.overlay is None and "aw-pane--overlay" not in sp["left"].cls


def test_centre_keeps_at_least_360_px() -> None:
    settings.set("ui.panel.left.width", 600)
    lay, sp = _layout(1000)
    assert sp["left"].value == 1000 - RAIL - CENTRE_MIN
    assert 1000 - RAIL - sp["left"].value >= CENTRE_MIN
    lay.on_width(1100)
    assert 1100 - RAIL - sp["left"].value - sp["right"].value >= CENTRE_MIN


def test_programmatic_apply_is_not_a_user_choice() -> None:
    settings.set("ui.panel.left.width", 600)
    lay, sp = _layout(1000)
    lay.remember("left", sp["left"].value)               # echo of a programmatic set_value
    assert lay.sizes["left"] == 600
    lay.remember("left", 300)                            # a real drag
    assert lay.sizes["left"] == 300


def test_toggle_bottom_saves_visibility() -> None:
    lay, sp = _layout()
    lay.toggle("bottom")
    assert settings.get("ui.panel.bottom.visible") is True and sp["bottom"].value == 240
    lay.set_bottom_max(True)
    lay.toggle("bottom")
    assert settings.get("ui.panel.bottom.visible") is False
    assert lay.bottom_max is False and "aw-split--max" not in sp["bottom"].cls


def test_bottom_view_defaults_to_terminal_and_switches() -> None:
    lay, sp = _layout()
    assert lay.bottom_view == "terminal" and not lay.bottom_shown("terminal")
    lay.toggle_view("git")
    assert lay.bottom_shown("git") and not lay.bottom_shown("terminal")
    assert settings.get("ui.panel.bottom.view") == "git" and settings.get("ui.panel.bottom.visible") is True
    lay.toggle_view("terminal")                 # another window: a switch, the panel stays open
    assert lay.bottom_shown("terminal") and sp["bottom"].value == 240
    lay.toggle_view("terminal")                 # the same window: hide
    assert lay.visible["bottom"] is False and lay.bottom_view == "terminal"


def test_show_bottom_switches_to_terminal_by_default() -> None:
    """A new session at the bottom (`TerminalDock._show`) while Git is open must not stay invisible."""
    lay, _ = _layout()
    lay.toggle_view("git")
    lay.show_bottom()
    assert lay.bottom_shown("terminal") and settings.get("ui.panel.bottom.view") == "terminal"


def test_settings_window_applies_visibility_and_width_without_reload() -> None:
    """The Settings window saves a value; `reload_from_settings` takes it and applies it to the dividers."""
    lay, sp = _layout()
    assert "aw-collapsed" in sp["bottom"].cls
    settings.set("ui.panel.bottom.visible", True)
    settings.set("ui.panel.left.width", 320)
    lay.reload_from_settings()
    assert lay.visible["bottom"] is True and "aw-collapsed" not in sp["bottom"].cls
    assert lay.sizes["left"] == 320 and sp["left"].value == 320


def test_settings_window_keeps_unsaved_drag() -> None:
    """Dragging a handle is saved with a delay (`flush_sizes`); a change in the window meanwhile must not erase it."""
    lay, _sp = _layout()
    lay.sizes["right"] = lay.sizes["right"] + 37         # dragged, not saved yet
    dragged = lay.sizes["right"]
    settings.set("ui.panel.bottom.visible", True)
    lay.reload_from_settings()
    assert lay.sizes["right"] == dragged
