"""Settings as a modal window (DESIGN §4.8): it opens from the screen header, from the workspace (⚙, the ⋮ menu,
Ctrl+Alt+S) and through the old route `/settings`; search across all areas, Reset on a changed value, settings with
the Project scope only with an open project."""
import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import autostart, events, settings
from agenticworkspace.projects import service
from agenticworkspace.ui import settings as settings_ui
from conftest import wait_until

PROJECT_KEY = "project.excluded_folders"


async def _open_on_start(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    user.find(marker="frame-settings").click()
    await user.should_see(marker="settings-window")


def _window(user: User) -> ui.dialog:
    return next(e for e in user.client.elements.values() if isinstance(e, ui.dialog)
                and any("settings-window" in d._markers for d in e.descendants()))


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "projekt"
    root.mkdir()
    return service.open_project(str(root))


async def test_window_from_start_screen_header(user: User) -> None:
    await _open_on_start(user)
    await user.should_see("Tema")
    await user.should_see(marker="settings-area:terminal")
    assert _window(user).value is True
    card = next(e for e in user.client.elements.values() if "settings-window" in e._markers)
    assert {"aw-dialog", "aw-setdlg"} <= set(card.classes)


async def test_old_route_opens_window_on_start_screen(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/settings")
    await user.should_see(marker="start-recent")
    await user.should_see(marker="settings-window")


async def test_advanced_area_reset(user: User) -> None:
    await _open_on_start(user)
    user.find(marker="settings-area:advanced").click()
    await user.should_see("Ponastavi nastavitve aplikacije")
    await user.should_see(marker="settings-detect")


async def test_reset_all_syncs_autostart(user: User) -> None:
    """After resetting all settings the autostart entry follows the default value (default: off)."""
    settings.set("startup.at_login", True)
    autostart.enable()
    published: list[str] = []
    events.subscribe("settings.changed", lambda key: published.append(key))
    await _open_on_start(user)
    user.find(marker="settings-area:advanced").click()
    user.find(marker="settings-reset-all").click()
    await user.should_see(marker="confirm")
    user.find(marker="confirm").click()
    await wait_until(lambda: not autostart.is_enabled())
    assert settings.get("startup.at_login") is False
    assert {"startup.at_login", "ui.theme", "env.git.path"} <= set(published)


def test_search_across_all_areas() -> None:
    matches = settings_ui.search("pisav")
    keys = {d.key for defs in matches.values() for d in defs}
    assert {"ui.font_size", "terminal.font_size"} <= keys
    assert list(matches) == [a for a in settings_ui.AREA_LABELS if a in matches]     # order of the areas
    assert "github.clone_protocol" in {d.key for d in settings_ui.search("GITHUB").get("github", [])}
    assert settings_ui.search("nič takega ne obstaja") == {}
    assert all(not d.hidden for defs in settings_ui.search("").values() for d in defs)


async def test_search_in_window_shows_matches_and_empty_state(user: User) -> None:
    await _open_on_start(user)
    user.find(marker="settings-search").type("pisav")
    await user.should_see("Velikost pisave terminala")
    await user.should_see("Velikost pisave (koda)")
    await user.should_not_see(marker="settings-area:git")
    user.find(marker="settings-search").clear().type("zzzz")
    await user.should_see("Ni nastavitev, ki bi ustrezale iskanju »zzzz«.")


async def test_reset_restores_default(user: User) -> None:
    settings.set("terminal.scrollback", 8000)
    await _open_on_start(user)
    user.find(marker="settings-area:terminal").click()
    await user.should_see("privzeto: 5000")
    user.find(marker="reset:terminal.scrollback").click()
    await wait_until(lambda: settings.get("terminal.scrollback") == 5000)
    await user.should_see("Ponastavljeno: Zgodovina izpisa (vrstic)")
    await user.should_not_see(marker="reset:terminal.scrollback")


async def test_change_publishes_event_and_saves(user: User) -> None:
    keys: list[str] = []
    unsubscribe = events.subscribe("settings.changed", lambda key: keys.append(key))
    try:
        await _open_on_start(user)
        user.find(marker="settings-area:terminal").click()
        await user.should_see("Velikost pisave terminala")
        field = next(e for e in user.find(kind=ui.number).elements
                     if e.props.get("aria-label") == "Velikost pisave terminala")
        field.set_value(16)
        await wait_until(lambda: settings.get("terminal.font_size") == 16)
        await user.should_see("Shranjeno: Velikost pisave terminala")
    finally:
        unsubscribe()
    assert "terminal.font_size" in keys


async def test_project_setting_locked_without_project(user: User) -> None:
    await _open_on_start(user)
    user.find(marker="settings-area:projects").click()
    await user.should_see("Velja za projekt: odprite projekt in nastavitev spremenite tam.")
    label = settings.SETTINGS[PROJECT_KEY].label
    field = next(e for e in user.find(kind=ui.input).elements if e.props.get("aria-label") == label)
    assert not field.enabled


async def test_project_setting_saved_in_project(user: User, project) -> None:
    await user.open("/work")
    user.find(marker="rail-settings").click()
    await user.should_see(marker="settings-window")
    user.find(marker="settings-area:projects").click()
    label = settings.SETTINGS[PROJECT_KEY].label
    await user.should_see(label)
    field = next(e for e in user.find(kind=ui.input).elements if e.props.get("aria-label") == label)
    assert field.enabled
    field.set_value("node_modules,tmp")
    await wait_until(lambda: settings.get(PROJECT_KEY, project_id=project.id) == "node_modules,tmp")


async def test_ctrl_alt_s_in_workspace_opens_window(user: User, project) -> None:
    await user.open("/work")
    await user.should_not_see(marker="settings-window")
    user.find(kind=ui.keyboard).trigger("key", {"action": "keydown", "repeat": False, "altKey": True,
                                                "ctrlKey": True, "metaKey": False, "shiftKey": False,
                                                "key": "s", "code": "KeyS", "location": 0})
    await user.should_see(marker="settings-window")


async def test_workspace_menu_opens_window(user: User, project) -> None:
    await user.open("/work")
    user.find(marker="menu-settings").click()
    await user.should_see(marker="settings-window")


def test_autostart_uses_fake_registry():
    assert type(autostart.default_registry()).__name__ == "FakeRegistry"
    autostart.enable("cmd")
    assert autostart.is_enabled()
    autostart.disable()
    assert not autostart.is_enabled()
