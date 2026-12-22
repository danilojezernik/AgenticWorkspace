""""Browse…": the Windows system dialog in the real window, otherwise (browser, tests, error) the app's picker."""
import asyncio

import pytest
import webview
from nicegui import app

from agenticworkspace.projects import browse
from agenticworkspace.ui.components import dialogs, folder_browser


class _Window:
    """A stand-in for `app.native.main_window`: records the window's folder dialog calls."""

    def __init__(self, returns=None, error: Exception | None = None) -> None:
        self.returns, self.error, self.calls = returns, error, []

    async def create_file_dialog(self, dialog_type, directory="", **kw):
        self.calls.append((dialog_type, directory))
        if self.error:
            raise self.error
        return self.returns


class _Picker:
    def __init__(self) -> None:
        self.calls: list = []

    async def __call__(self, start=None, title="Izberi mapo"):
        self.calls.append(start)
        return "IZBIRNIK"


@pytest.fixture
def picker(monkeypatch) -> _Picker:
    stand_in = _Picker()
    monkeypatch.setattr(folder_browser, "pick", stand_in)
    return stand_in


def _window(monkeypatch, window) -> None:
    monkeypatch.setattr(app.native, "main_window", window)


async def test_pick_folder_returns_first_path_from_windows_dialog(monkeypatch, tmp_path, picker) -> None:
    window = _Window(returns=(str(tmp_path / "a"), str(tmp_path / "b")))
    _window(monkeypatch, window)
    assert await dialogs.pick_folder(str(tmp_path)) == str(tmp_path / "a")
    assert window.calls == [(webview.FileDialog.FOLDER, str(tmp_path))]
    assert picker.calls == []


async def test_pick_folder_cancel_returns_none(monkeypatch, tmp_path, picker) -> None:
    _window(monkeypatch, _Window(returns=None))
    assert await dialogs.pick_folder(str(tmp_path)) is None
    assert picker.calls == []


async def test_pick_folder_empty_choice_is_cancel(monkeypatch, tmp_path, picker) -> None:
    _window(monkeypatch, _Window(returns=()))
    assert await dialogs.pick_folder(str(tmp_path)) is None


async def test_pick_folder_missing_path_opens_parent(monkeypatch, tmp_path, picker) -> None:
    window = _Window(returns=None)
    _window(monkeypatch, window)
    await dialogs.pick_folder(str(tmp_path / "izbrisan" / "projekt"))
    assert window.calls[0][1] == str(tmp_path)


async def test_pick_folder_empty_field_opens_home(monkeypatch, picker) -> None:
    window = _Window(returns=None)
    _window(monkeypatch, window)
    await dialogs.pick_folder("")
    assert window.calls[0][1] == browse.start_dir(None)


async def test_pick_folder_without_window_opens_app_picker(monkeypatch, tmp_path, picker) -> None:
    _window(monkeypatch, None)
    assert await dialogs.pick_folder(str(tmp_path)) == "IZBIRNIK"
    assert picker.calls == [str(tmp_path)]


async def test_pick_folder_second_click_while_open_is_ignored(monkeypatch, tmp_path, picker) -> None:
    """The dialog is one per process (NiceGUI has one answer queue): a second click while opening does not open another
    one."""
    release = asyncio.Event()

    class _Slow(_Window):
        async def create_file_dialog(self, dialog_type, directory="", **kw):
            self.calls.append((dialog_type, directory))
            await release.wait()
            return (str(tmp_path),)

    window = _Slow()
    _window(monkeypatch, window)
    first = asyncio.create_task(dialogs.pick_folder(str(tmp_path)))
    for _ in range(200):
        if window.calls:
            break
        await asyncio.sleep(0.01)
    try:
        second = await asyncio.wait_for(dialogs.pick_folder(str(tmp_path)), timeout=2)
    finally:
        release.set()  # unguarded, the 2nd call waits on the same dialog; fails, no hang
    assert second is None
    assert len(window.calls) == 1
    assert await first == str(tmp_path)
    assert await dialogs.pick_folder(str(tmp_path)) == str(tmp_path)  # the button works again after closing
    assert len(window.calls) == 2


async def test_pick_folder_window_error_opens_app_picker(monkeypatch, tmp_path, picker) -> None:
    _window(monkeypatch, _Window(error=RuntimeError("okna ni mogoče odpreti")))
    assert await dialogs.pick_folder(str(tmp_path)) == "IZBIRNIK"
    assert picker.calls == [str(tmp_path)]
