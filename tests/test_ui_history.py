"""The "Prompt history" view in the left panel and ↑/↓ in the Chat input (DESIGN: left panel; SPEC: Chat)."""
import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.chat import backend, history
from agenticworkspace.chat import session as chats
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import terminal_dock
from agenticworkspace.ui.components.chat_tab import tab_key
from chat_fakes import FakeBackend, fake_factory, init, result, text
from conftest import wait_until
from test_terminal import FakePty


@pytest.fixture
def project(tmp_path, fake_claude):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    return service.open_project(str(root))


def _backend(*replies) -> FakeBackend:
    z = FakeBackend(list(replies))
    backend.set_factory(fake_factory(z))
    return z


def _tabs(user: User) -> list[str]:
    return [e.props.get("name") for e in user.client.elements.values() if isinstance(e, ui.tab)]


async def _new_chat(user: User, project) -> chats.ChatSession:
    user.find(marker="empty-new-task").click()
    await wait_until(lambda: len(chats.get().for_project(project.id)) >= 1)
    chat = chats.get().for_project(project.id)[-1]
    await wait_until(lambda: tab_key(chat.id) in _tabs(user))
    return chat


def _inputs(user: User) -> list[ui.textarea]:
    return [e for e in user.find(marker="chat-input").elements if isinstance(e, ui.textarea)]


def _value(user: User) -> str:
    inputs = _inputs(user)
    assert len(inputs) == 1
    return inputs[0].value or ""


async def _open_history(user: User) -> None:
    user.find(marker="view-history").click()
    await user.should_see(marker="history-view")


async def _click_row(user: User, rid: int) -> None:
    await user.should_see(marker=f"history-row:{rid}")     # the list renders after the database is read
    user.find(marker=f"history-row:{rid}").click()


async def test_empty_history(user: User, project) -> None:
    await user.open("/work")
    await _open_history(user)
    await user.should_see("Še ni poslanih sporočil")
    await user.should_see("Zgodovina vnosov")


async def test_sent_message_appears_in_open_view(user: User, project) -> None:
    _backend([init(), text("ok"), result()])
    await user.open("/work")
    chat = await _new_chat(user, project)
    await _open_history(user)
    user.find(marker="chat-input").type("Popravi drevo").trigger("keydown.enter")
    await wait_until(lambda: not chat.active and history.count(project.id) == 1)
    entry = history.recent(project.id)[0]
    await user.should_see("Popravi drevo", marker=f"history-row:{entry.id}")
    await user.should_see("Danes")


async def test_search(user: User, project) -> None:
    history.add(project.id, "Popravi ČRKE")
    history.add(project.id, "Dodaj gumb")
    await user.open("/work")
    await _open_history(user)
    user.find(marker="history-search").type("črke")
    await user.should_see("Popravi ČRKE")
    await user.should_not_see("Dodaj gumb")
    user.find(marker="history-search").clear().type("nič takega")
    await user.should_see("Ni zadetkov za »nič takega«")


async def test_click_inserts_into_input_without_image_tags(user: User, project) -> None:
    await user.open("/work")
    await _new_chat(user, project)
    rid = history.add(project.id, "Poglej [Slika 1] in popravi", images=1)
    await _open_history(user)
    await _click_row(user, rid)
    await wait_until(lambda: _value(user) == "Poglej in popravi")


async def test_click_appends_below_typed_text(user: User, project) -> None:
    await user.open("/work")
    await _new_chat(user, project)
    user.find(marker="chat-input").type("Najprej to")
    rid = history.add(project.id, "Potem ono")
    await _open_history(user)
    await _click_row(user, rid)
    await wait_until(lambda: _value(user) == "Najprej to\n\nPotem ono")


async def test_click_without_chat_opens_new(user: User, project) -> None:
    rid = history.add(project.id, "Nadaljuj")
    await user.open("/work")
    await _open_history(user)
    await _click_row(user, rid)
    await wait_until(lambda: len(chats.get().for_project(project.id)) == 1)
    await wait_until(lambda: _value(user) == "Nadaljuj")


async def test_open_entry_chat(user: User, project) -> None:
    _backend([init(), text("ok"), result()])
    await user.open("/work")
    first = await _new_chat(user, project)
    await first.send("Iz prvega")
    await wait_until(lambda: not first.active and history.count(project.id) == 1)
    manager.get().use_factory(FakePty)
    dock = terminal_dock.ACTIVE[project.id]
    await dock.new_terminal("center")
    assert dock.centre.active_key() != tab_key(first.id)
    entry = history.recent(project.id)[0]
    closed = history.add(project.id, "Iz zaprtega", chat_record_id=999)
    await _open_history(user)
    await user.should_see(marker=f"history-row:{closed}")
    await user.should_not_see(marker=f"history-open:{closed}")
    user.find(marker=f"history-open:{entry.id}").click()
    await wait_until(lambda: dock.centre.active_key() == tab_key(first.id))


async def test_click_inserts_into_last_used_chat(user: User, project) -> None:
    await user.open("/work")
    await _new_chat(user, project)
    manager.get().use_factory(FakePty)
    dock = terminal_dock.ACTIVE[project.id]
    await dock.new_terminal("center")
    rid = history.add(project.id, "Nazaj v pogovor")
    await _open_history(user)
    await _click_row(user, rid)
    await wait_until(lambda: _value(user) == "Nazaj v pogovor")
    assert len(chats.get().for_project(project.id)) == 1


async def test_clear_with_confirmation(user: User, project, tmp_path) -> None:
    history.add(project.id, "Prvo")
    history.add(project.id, "Drugo")
    other_dir = tmp_path / "Drugi"
    other_dir.mkdir()
    foreign = service.open_project(str(other_dir))
    history.add(foreign.id, "Tuje")
    service.open_project(str(project.root))         # the workspace page opens the last opened project
    await user.open("/work")
    await _open_history(user)
    await user.should_see("Drugo")
    user.find(marker="history-clear").click()
    await user.should_see("Pogovori ostanejo.")
    user.find(marker="history-clear-confirm").click()
    await wait_until(lambda: history.count(project.id) == 0)
    await user.should_see("Še ni poslanih sporočil")
    assert history.count(foreign.id) == 1


async def test_arrows_recall_previous_entries(user: User, project) -> None:
    for t in ["prvo", "drugo"]:
        history.add(project.id, t)
    await user.open("/work")
    await _new_chat(user, project)
    entry = user.find(marker="chat-input")
    entry.trigger("keydown.up")
    await wait_until(lambda: _value(user) == "drugo")
    entry.trigger("keydown.up")
    await wait_until(lambda: _value(user) == "prvo")
    entry.trigger("keydown.up")                  # the oldest: stays
    entry.trigger("keydown.down")
    await wait_until(lambda: _value(user) == "drugo")
    entry.trigger("keydown.down")
    await wait_until(lambda: _value(user) == "")


async def test_arrow_does_not_overwrite_typed_text(user: User, project) -> None:
    history.add(project.id, "staro")
    await user.open("/work")
    await _new_chat(user, project)
    entry = user.find(marker="chat-input")
    entry.type("pišem")
    entry.trigger("keydown.up")
    await user.should_see(marker="chat-input")
    assert _value(user) == "pišem"


async def test_arrow_recalls_without_image_tags(user: User, project) -> None:
    history.add(project.id, "Poglej [Slika 1] tole")
    history.add(project.id, "[Slika 1]", images=1)          # image only: ↑ skips it
    await user.open("/work")
    await _new_chat(user, project)
    user.find(marker="chat-input").trigger("keydown.up")
    await wait_until(lambda: _value(user) == "Poglej tole")


async def test_click_on_images_only_entry_notifies(user: User, project) -> None:
    rid = history.add(project.id, "[Slika 1]", images=1)
    await user.open("/work")
    await _open_history(user)
    await _click_row(user, rid)
    await user.should_see("Vnos je imel le slike")
    assert chats.get().for_project(project.id) == []


async def test_click_after_rebuild_goes_to_existing_chat(user: User, project) -> None:
    chats.get().new(project)                            # a restored chat that has not been active yet
    rid = history.add(project.id, "V obstoječega")
    await user.open("/work")
    await _open_history(user)
    await _click_row(user, rid)
    await wait_until(lambda: _value(user) == "V obstoječega")
    assert len(chats.get().for_project(project.id)) == 1


async def test_read_error_shows_try_again(user: User, project, monkeypatch) -> None:
    real = history.find

    def failing(*a, **kw):
        raise OSError("baza zaklenjena")

    monkeypatch.setattr(history, "find", failing)
    await user.open("/work")
    await _open_history(user)
    await user.should_see("Zgodovine vnosov ni bilo mogoče prebrati.")
    history.add(project.id, "Po popravku")
    monkeypatch.setattr(history, "find", real)
    user.find("Poskusi znova").click()
    await user.should_see("Po popravku")
