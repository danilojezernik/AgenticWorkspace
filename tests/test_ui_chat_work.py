"""Chat in the workspace: "New task" opens a Chat (Windows) or a form (WSL), the chat lives through tab switches and
page rebuilds, restore from the database, closing a running chat, state on the project tab, Diff."""
import asyncio
import base64
import sqlite3
from urllib.parse import quote

import pytest
from nicegui import events as ng_events
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.chat import backend
from agenticworkspace.chat import session as chats
from agenticworkspace.core import images
from agenticworkspace.projects import fileops, service
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import terminal_dock
from agenticworkspace.ui.components.chat_tab import tab_key
from agenticworkspace.ui.components.editor_tab import EditorTab
from agenticworkspace.ui.workspace.centre import rel_to_git
from chat_fakes import WAIT, FakeBackend, PermissionAsk, fake_factory, init, result, text, tool
from conftest import git_cmd, wait_until
from test_terminal import FakePty


@pytest.fixture
def project(tmp_path, fake_claude):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    return service.open_project(str(root))


@pytest.fixture
def wsl_project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "WSL projekt"
    root.mkdir()
    return service.open_project(str(root), env_kind="wsl", wsl_distro="Ubuntu")


def _backend(*replies) -> FakeBackend:
    z = FakeBackend(list(replies))
    backend.set_factory(fake_factory(z))
    return z


def _tabs(user: User) -> list[str]:
    return [e.props.get("name") for e in user.client.elements.values() if isinstance(e, ui.tab)]


async def _new_chat(user: User, project) -> chats.ChatSession:
    await user.open("/work")
    user.find(marker="empty-new-task").click()
    await wait_until(lambda: len(chats.get().for_project(project.id)) == 1)
    chat = chats.get().for_project(project.id)[0]
    await wait_until(lambda: tab_key(chat.id) in _tabs(user))
    return chat


async def _send(user: User, text: str) -> None:
    user.find(marker="chat-input").type(text).trigger("keydown.enter")


async def test_new_task_opens_chat(user: User, project) -> None:
    chat = await _new_chat(user, project)
    await user.should_see("Nov pogovor", marker="tab-title")
    await user.should_see(marker="chat-input")
    assert terminal_dock.ACTIVE[project.id].centre_items() == {}
    assert chat.cwd == str(project.root)


async def test_wsl_new_task_stays_form(user: User, wsl_project) -> None:
    await user.open("/work")
    user.find(marker="empty-new-task").click()
    dock = terminal_dock.ACTIVE[wsl_project.id]
    await wait_until(lambda: any(k.startswith("a:") for k in dock.centre_items()))
    assert chats.get().for_project(wsl_project.id) == []
    assert not any(str(k).startswith("c:") for k in _tabs(user))


async def test_plus_menu_agents_in_terminal(user: User, project) -> None:
    await user.open("/work")
    await user.should_see("Claude Code v terminalu", marker="empty-agent:claude")
    await user.should_see("Claude Code v terminalu", marker="center-agent:claude")


async def test_chat_keeps_running_on_tab_switch(user: User, project) -> None:
    release = asyncio.Event()

    async def wait_release(_ask) -> None:
        await release.wait()

    _backend([init(), wait_release, text("Odgovor po preklopu."), result()])
    manager.get().use_factory(FakePty)
    chat = await _new_chat(user, project)
    await _send(user, "Živjo")
    await wait_until(lambda: chat.active)
    dock = terminal_dock.ACTIVE[project.id]
    await dock.new_terminal("center")
    assert dock.centre.active_key() != tab_key(chat.id)
    release.set()
    await wait_until(lambda: not chat.active)
    await user.should_see("Odgovor po preklopu.")


async def test_tab_stays_after_page_rebuild(user: User, project) -> None:
    chat = await _new_chat(user, project)
    await user.open("/work")
    await wait_until(lambda: tab_key(chat.id) in _tabs(user))
    assert _tabs(user).count(tab_key(chat.id)) == 1


async def test_restore_after_restart(user: User, project) -> None:
    _backend([init("seja-1"), text("Shranjen odgovor."), result("seja-1")])
    chat = await _new_chat(user, project)
    await _send(user, "Zapomni si")
    await wait_until(lambda: chat.session_id == "seja-1" and not chat.active and chat.record_id is not None)
    chats.get().reset()                         # like a new process: no chats in memory, the record stays
    await user.open("/work")
    await wait_until(lambda: len(chats.get().for_project(project.id)) == 1)
    restored = chats.get().for_project(project.id)[0]
    assert restored.session_id == "seja-1" and restored.record_id == chat.record_id
    await wait_until(lambda: tab_key(restored.id) in _tabs(user))
    await user.should_see("Shranjen odgovor.")
    await user.should_see("Zapomni si", marker="tab-title")


async def test_closing_running_session_asks(user: User, project) -> None:
    _backend([init(), WAIT])
    chat = await _new_chat(user, project)
    await _send(user, "dolgo delo")
    await wait_until(lambda: chat.active)
    user.find(marker="tab-close").click()
    await user.should_see("Seja je še aktivna")
    user.find("Prekliči").click()
    await wait_until(lambda: tab_key(chat.id) in _tabs(user))
    assert chats.get().get_chat(chat.id) is chat
    user.find(marker="tab-close").click()
    await user.should_see(marker="end-process")
    user.find(marker="end-process").click()
    await wait_until(lambda: chats.get().get_chat(chat.id) is None)
    await wait_until(lambda: tab_key(chat.id) not in _tabs(user))
    assert not chat.active


async def test_waiting_state_on_project_tab(user: User, project) -> None:
    d = PermissionAsk("Bash", {"command": "pip install x"})
    _backend([init(), d, result()])
    chat = await _new_chat(user, project)
    await _send(user, "namesti")
    await wait_until(lambda: chat.agent_state == "waiting")
    await user.should_see(marker=f"project-state:{project.id}")
    await user.should_see(marker=f"chat-state:{chat.id}")
    await user.should_see("Pogovor: čaka na dovoljenje")             # status line of the active tab
    await user.should_see(marker=f"project-sessions:{project.id}")       # a running chat counts as a project session
    await chat.stop()


def test_rel_to_git_windows_paths():
    assert rel_to_git(r"C:\Proj\Src\x.py", "c:/proj") == "Src/x.py"
    assert rel_to_git(r"D:\drugje\x.py", "c:/proj") is None
    assert rel_to_git(r"C:\Proj", "c:/proj") is None
    assert rel_to_git("x.py", "c:/proj") is None


async def test_diff_opens_existing_diff(user: User, git_project, fake_claude) -> None:
    (git_project.root / "a.txt").write_text("spremenjeno\n")
    path = str(git_project.root / "a.txt")
    _backend([init(), tool("e1", "Edit", {"file_path": path, "old_string": "main", "new_string": "spremenjeno"}),
              _tool_result("e1"), result()])
    chat = await _new_chat(user, git_project)
    await _send(user, "uredi")
    await wait_until(lambda: not chat.active)
    await user.should_see(marker="chat-diff:e1")
    user.find(marker="chat-diff:e1").click()
    await wait_until(lambda: "diff:unstaged:a.txt" in _tabs(user))


async def test_diff_without_change_notice(user: User, git_project, fake_claude) -> None:
    git_cmd(git_project.root, "status")
    path = str(git_project.root / "a.txt")
    _backend([init(), tool("e1", "Edit", {"file_path": path, "old_string": "a", "new_string": "a"}),
              _tool_result("e1"), result()])
    chat = await _new_chat(user, git_project)
    await _send(user, "uredi")
    await wait_until(lambda: not chat.active)
    await user.should_see(marker="chat-diff:e1")
    user.find(marker="chat-diff:e1").click()
    await user.should_see("Za to datoteko Git ne kaže sprememb.")


def _tool_result(tool_id: str):
    from claude_agent_sdk import ToolResultBlock, UserMessage

    return UserMessage(content=[ToolResultBlock(tool_id, "ok")])


# --- links in a reply ------------------------------------------------------------------------------------------------
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg"
                       "==")


def _address(candidate: str) -> str:
    return "#awp:" + quote(candidate, safe="")


def _linked(user: User, candidate: str) -> bool:
    return any(isinstance(e, ui.html) and _address(candidate) in e.content for e in user.client.elements.values())


async def _click_link(user: User, candidate: str) -> None:
    """A click on a path link in a reply: the `aw_link` event that `assets/chat.js` sends."""
    chat_list = next(e for e in user.client.elements.values() if "aw-chat-list" in e.classes)
    args = ng_events.GenericEventArguments(sender=chat_list, client=user.client, args={"uri": _address(candidate)})
    for listener in list(chat_list._event_listeners.values()):
        if listener.type == "aw_link":
            with chat_list:                 # NiceGUI runs an element's handler in its slot
                await listener.handler(args)


def _explorer(monkeypatch) -> list[str]:
    """Explorer is not started: the paths it would show are recorded."""
    shown: list[str] = []
    monkeypatch.setattr(fileops, "reveal_path", lambda path: shown.append(str(path)))
    return shown


async def _reply(user: User, project, reply: str) -> None:
    _backend([init(), text(reply), result()])
    chat = await _new_chat(user, project)
    await _send(user, "kje")
    await wait_until(lambda: not chat.active)


async def test_reply_link_to_project_file_opens_the_editor_on_its_line(user: User, project, monkeypatch) -> None:
    (project.root / "src").mkdir()
    (project.root / "src" / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    shown = _explorer(monkeypatch)
    went: list[tuple[str, int | None]] = []
    monkeypatch.setattr(EditorTab, "goto", lambda self, line, column=1: went.append((self.rel, line)))
    await _reply(user, project, "Glej `src/a.py:2`.")
    await wait_until(lambda: _linked(user, "src/a.py:2"))
    await _click_link(user, "src/a.py:2")
    assert "src/a.py" in _tabs(user) and went == [("src/a.py", 2)] and shown == []
    await user.should_see(marker="tree:src/a.py")               # shown in the tree (its folder expanded)


async def test_reply_link_the_editor_cannot_show_goes_to_explorer(user: User, project, monkeypatch, tmp_path) -> None:
    """A binary file of the project and a file outside the project are shown in Explorer, never opened."""
    (project.root / "setup.exe").write_bytes(b"MZ\x00\x00")
    outside = tmp_path / "zunaj.txt"
    outside.write_text("x", encoding="utf-8")
    shown = _explorer(monkeypatch)
    await _reply(user, project, f"Namestitev: `setup.exe`, zapiski: `{outside}`.")
    await wait_until(lambda: _linked(user, "setup.exe") and _linked(user, str(outside)))
    before = _tabs(user)
    await _click_link(user, "setup.exe")
    await _click_link(user, str(outside))
    assert shown == [str(project.root / "setup.exe"), str(outside)] and _tabs(user) == before


@pytest.mark.parametrize("name", ["slika.png", "baza.db"])
async def test_reply_link_to_image_or_database_opens_its_tab(user: User, project, monkeypatch, name: str) -> None:
    """Not text, yet the editor shows them (an image preview, the table view)."""
    file = project.root / name
    if name.endswith(".db"):
        con = sqlite3.connect(file)
        con.execute("create table t (x)")
        con.commit()
        con.close()
    else:
        file.write_bytes(PNG)
    shown = _explorer(monkeypatch)
    await _reply(user, project, f"Glej `{name}`.")
    await wait_until(lambda: _linked(user, name))
    await _click_link(user, name)
    assert name in _tabs(user) and shown == []


async def test_reply_link_in_another_letter_case_opens_the_file_under_its_name_on_disk(user: User, project,
                                                                                         monkeypatch) -> None:
    """Windows finds `SRC/A.py` too. The tab is the one the tree would open (`src/a.py`), not a second editor of the
    same file."""
    (project.root / "src").mkdir()
    (project.root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    _explorer(monkeypatch)
    await _reply(user, project, "Glej `SRC/A.py`.")
    await wait_until(lambda: _linked(user, "SRC/A.py"))
    await _click_link(user, "SRC/A.py")
    assert "src/a.py" in _tabs(user) and "SRC/A.py" not in _tabs(user)


async def test_reply_link_to_an_image_too_large_for_the_preview_goes_to_explorer(user: User, project,
                                                                                    monkeypatch) -> None:
    """The editor would only offer such an image to another program."""
    (project.root / "velika.png").write_bytes(PNG)
    monkeypatch.setattr(images, "MAX_BYTES", len(PNG) - 1)
    shown = _explorer(monkeypatch)
    await _reply(user, project, "Glej `velika.png`.")
    await wait_until(lambda: _linked(user, "velika.png"))
    await _click_link(user, "velika.png")
    assert shown == [str(project.root / "velika.png")] and "velika.png" not in _tabs(user)
