from nicegui import ui
from nicegui.testing import User

from agenticworkspace.ui.components import folder_browser
from conftest import wait_until


async def test_picker_shows_subfolders_and_returns_choice(user: User, tmp_path) -> None:
    (tmp_path / "projekt-a").mkdir()
    chosen: list = []

    @ui.page("/picker-test")
    def page():
        async def open_picker() -> None:
            chosen.append(await folder_browser.pick(str(tmp_path)))
        ui.button("Odpri izbirnik", on_click=open_picker)

    await user.open("/picker-test")
    user.find("Odpri izbirnik").click()
    await user.should_see("projekt-a", retries=100)
    await user.should_see("Domača mapa", retries=100)
    user.find("Izberi to mapo").click()
    await wait_until(lambda: chosen == [str(tmp_path)])


def _page(path: str, chosen: list) -> None:
    @ui.page(path)
    def page():
        async def open_picker() -> None:
            chosen.append(await folder_browser.pick(chosen.pop()))
        ui.button("Odpri izbirnik", on_click=open_picker)


async def test_picker_cancel_returns_none(user: User, tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    chosen: list = [str(root)]
    _page("/picker-cancel", chosen)
    await user.open("/picker-cancel")
    user.find("Odpri izbirnik").click()
    await user.should_see("Mapa nima podmap.", retries=100)
    user.find("Prekliči").click()
    await wait_until(lambda: chosen == [None])


async def test_picker_up_and_path_entry(user: User, tmp_path) -> None:
    root = tmp_path / "root"
    (root / "projekt-a" / "notranja").mkdir(parents=True)
    chosen: list = [str(root / "projekt-a" / "notranja")]
    _page("/picker-navigation", chosen)
    await user.open("/picker-navigation")
    user.find("Odpri izbirnik").click()
    await user.should_see("Mapa nima podmap.", retries=100)
    user.find(marker="picker-up").click()
    await user.should_see("notranja", retries=100)
    user.find(marker="picker-path").clear().type(str(root)).trigger("keydown.enter")
    await user.should_see("projekt-a", retries=100)
    user.find("Izberi to mapo").click()
    await wait_until(lambda: chosen == [str(root)])


async def test_picker_typed_unopened_path_opens_first(user: User, tmp_path) -> None:
    root = tmp_path / "root"
    (root / "projekt-a").mkdir(parents=True)
    chosen: list = [str(root)]
    _page("/picker-typed", chosen)
    await user.open("/picker-typed")
    user.find("Odpri izbirnik").click()
    await user.should_see("projekt-a", retries=100)
    user.find(marker="picker-path").clear().type(str(root / "ni-je"))
    user.find("Izberi to mapo").click()          # does not return the old folder: shows the typed path's error
    await user.should_see("Mapa ne obstaja", retries=100)
    assert chosen == []
    user.find(marker="picker-path").clear().type(str(root / "projekt-a"))
    user.find("Izberi to mapo").click()
    await user.should_see("Mapa nima podmap.", retries=100)
    user.find("Izberi to mapo").click()
    await wait_until(lambda: chosen == [str(root / "projekt-a")])


async def test_picker_space_opens_folder_and_note_without_wsl(user: User, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(folder_browser.browse, "places",
                        lambda runner: [folder_browser.browse.Place("Domača mapa", str(tmp_path), "home")])
    root = tmp_path / "root"
    (root / "projekt-a" / "notranja").mkdir(parents=True)
    chosen: list = [str(root)]
    _page("/picker-keys", chosen)
    await user.open("/picker-keys")
    user.find("Odpri izbirnik").click()
    await user.should_see("projekt-a", retries=100)
    await user.should_see("WSL ni dosegljiv", retries=100)
    user.find(marker="picker-row").trigger("keydown.space.prevent")
    await user.should_see("notranja", retries=100)
    user.find("Izberi to mapo").click()
    await wait_until(lambda: chosen == [str(root / "projekt-a")])
