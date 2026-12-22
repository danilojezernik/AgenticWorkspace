"""Task 7/8: the start screen, settings and dialogs in the shared component system."""
from nicegui import ui
from nicegui.testing import User
from tests.conftest import wait_until

from agenticworkspace import settings


async def test_start_without_recent_shows_empty_state(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    await user.should_see("Še ni nedavnih projektov.")
    await user.should_see(marker="empty-action")


async def test_settings_terminal_scrollback(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    user.find(marker="frame-settings").click()
    user.find(marker="settings-area:terminal").click()
    await user.should_see("Zgodovina izpisa")
    await user.should_see("privzeto: 5000")
    field = None
    for el in user.find(kind=ui.number).elements:
        if el.value == 5000:
            field = el
    assert field is not None
    field.set_value(8000)
    await wait_until(lambda: settings.get("terminal.scrollback") == 8000)
