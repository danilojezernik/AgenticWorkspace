from nicegui.testing import User

from agenticworkspace import settings


async def test_start_clone_and_github_buttons(user: User) -> None:
    settings.set("app.first_run_done", True)
    await user.open("/")
    await user.should_see("Kloniraj repozitorij")
    await user.should_see("Poveži GitHub")
    user.find(marker="start-clone").click()
    await user.should_see("Izvor (URL)")
