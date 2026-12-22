"""Closing the window (× on the window): the application asks, not a system dialog (`close_guard.py`, `dialogs.py`)."""
import threading
import time
from types import SimpleNamespace

import pytest
from nicegui import background_tasks, ui
from nicegui.testing import User

from agenticworkspace import close_guard, settings
from agenticworkspace.ui.components import dialogs
from conftest import wait_until, wait_until_sync


class _Event:
    def __init__(self) -> None:
        self.handlers = []

    def __iadd__(self, f):
        self.handlers.append(f)
        return self


class FakeWindow:
    """A pywebview window: `evaluate_js` "receives" the page and (if `answers`) confirms receipt."""

    def __init__(self, answers: bool) -> None:
        self.answers = answers
        self.events = SimpleNamespace(closing=_Event())
        self.api: dict = {}
        self.js: list[str] = []
        self.destroyed = threading.Event()

    def expose(self, *functions) -> None:
        self.api.update({f.__name__: f for f in functions})

    def evaluate_js(self, js: str) -> None:
        self.js.append(js)
        if self.answers:
            self.api["aw_close_ack"]()

    def destroy(self) -> None:
        self.destroyed.set()


def _guard(answers: bool) -> tuple[close_guard.CloseGuard, FakeWindow]:
    window = FakeWindow(answers)
    guard = close_guard.CloseGuard(window, ack_s=0.05)
    guard.install()
    return guard, window


def test_closing_is_canceled_and_page_asked() -> None:
    guard, window = _guard(answers=True)
    assert window.events.closing.handlers == [guard.on_closing]
    assert guard.on_closing() is False                       # the window stays, the page decides
    wait_until_sync(lambda: window.js == [close_guard.REQUEST_JS])
    time.sleep(0.15)                                         # longer than the deadline for confirming receipt
    assert not window.destroyed.is_set()


def test_page_does_not_answer_window_closes() -> None:
    guard, window = _guard(answers=False)
    assert guard.on_closing() is False
    assert window.destroyed.wait(2)
    assert guard.on_closing() is True                        # `destroy()` triggers closing again — now let it through


def test_page_confirmation_closes_window() -> None:
    guard, window = _guard(answers=True)
    window.api["aw_close_confirm"]()
    assert window.destroyed.is_set() and guard.allowed


def test_evaluate_js_error_does_not_keep_window_open() -> None:
    guard, window = _guard(answers=False)
    window.evaluate_js = lambda js: (_ for _ in ()).throw(RuntimeError("stran ni naložena"))
    guard.on_closing()
    assert window.destroyed.wait(2)


def test_double_click_asks_once() -> None:
    guard, window = _guard(answers=False)
    guard.ack_s = 0.3
    guard.on_closing()
    guard.on_closing()
    assert window.destroyed.wait(2)
    assert len(window.js) == 1


def test_running_sessions_by_tab_rule(monkeypatch) -> None:
    sessions = [SimpleNamespace(title="Claude 1", kind="agent", touched=False),
            SimpleNamespace(title="nedotaknjen", kind="terminal", touched=False),
            SimpleNamespace(title="pwsh 2", kind="terminal", touched=True)]
    monkeypatch.setattr(dialogs.term_manager, "get", lambda: SimpleNamespace(active=lambda: sessions))
    assert dialogs.running_sessions() == ["Claude 1", "pwsh 2"]
    settings.set("terminal.on_close", "end")          # "don't ask" also applies to closing the application
    assert dialogs.running_sessions() == []


def test_running_sessions_include_running_chats(monkeypatch) -> None:
    """A chat that is answering is a session like an agent in a terminal: closing the application lists it (an idle
    one not)."""
    monkeypatch.setattr(dialogs.term_manager, "get", lambda: SimpleNamespace(active=lambda: []))
    chats = [SimpleNamespace(title="Uredi README", active=True), SimpleNamespace(title="miruje", active=False)]
    monkeypatch.setattr(dialogs.chats, "get", lambda: SimpleNamespace(all=lambda: chats))
    assert dialogs.running_sessions() == ["Uredi README"]
    settings.set("terminal.on_close", "end")
    assert dialogs.running_sessions() == []


@pytest.fixture
def closes(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(dialogs, "close_window", lambda: calls.append("zapri"))
    return calls


async def _click(user: User) -> None:
    with user.client:
        await dialogs.request_quit()


async def test_without_sessions_or_changes_closes_without_asking(user: User, closes) -> None:
    await user.open("/")
    with user.client:
        await dialogs.request_quit()
    assert closes == ["zapri"]
    await user.should_not_see(marker="quit-window")


async def test_with_session_asks_and_cancel_keeps_open(user: User, closes, monkeypatch) -> None:
    monkeypatch.setattr(dialogs, "running_sessions", lambda: ["Claude 1"])
    try:
        await user.open("/")
        dialogs.UNSAVED[user.client.id] = lambda: ["zapiski.md"]     # only connected clients count
        dialogs.UNSAVED["zapuscen"] = lambda: ["stara-stran.md"]     # the client is gone: does not count
        background_tasks.create(_click(user))
        background_tasks.create(_click(user))                         # the second click on × opens no second dialog
        await user.should_see("Zapreti aplikacijo?")
        await user.should_see("Claude 1")
        await user.should_see("zapiski.md")
        await user.should_not_see("stara-stran.md")
        windows = [e for e in user.client.elements.values() if isinstance(e, ui.dialog) and e.value]
        assert len(windows) == 1
        user.find(marker="quit-cancel").click()
        await user.should_not_see("Zapreti aplikacijo?")
        assert closes == []
        background_tasks.create(_click(user))                         # after a cancel it can ask again
        await user.should_see("Zapreti aplikacijo?")
        user.find(marker="quit-confirm").click()
        await wait_until(lambda: closes == ["zapri"])
    finally:
        dialogs.UNSAVED.pop(user.client.id, None)
        dialogs.UNSAVED.pop("zapuscen", None)


async def test_workspace_reports_unsaved_files(user: User, tmp_path) -> None:
    from agenticworkspace.projects import service
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.txt").write_text("ena\n")
    service.open_project(str(tmp_path / "p"))
    await user.open("/work")
    user.find(marker="tree:a.txt").click()
    await wait_until(lambda: any(isinstance(e, ui.codemirror) for e in user.client.elements.values()))
    assert dialogs.unsaved_files() == []
    next(e for e in user.client.elements.values() if isinstance(e, ui.codemirror)).set_value("dve\n")
    assert dialogs.unsaved_files() == ["a.txt"]


def test_deadline_runs_from_click_even_if_page_not_ready() -> None:
    """`evaluate_js` waits for a ready page (pywebview up to 20 s) — the window must still close after the deadline."""
    guard, window = _guard(answers=False)
    release = threading.Event()
    window.evaluate_js = lambda js: release.wait(5)
    try:
        assert guard.on_closing() is False
        assert window.destroyed.wait(1.0)
    finally:
        release.set()


def test_entries_of_deleted_clients_are_cleaned_up() -> None:
    from agenticworkspace.ui.components import dialogs
    dialogs._asking.add("ni-ga")
    dialogs.UNSAVED["ni-ga"] = lambda: ["a.txt"]
    dialogs._forget_deleted_clients()
    assert "ni-ga" not in dialogs._asking and "ni-ga" not in dialogs.UNSAVED
