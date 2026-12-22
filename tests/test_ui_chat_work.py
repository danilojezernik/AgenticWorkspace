"""Chat in the workspace: "New task" opens a Chat (Windows) or a form (WSL), the chat lives through tab switches and
page rebuilds, restore from the database, closing a running chat, state on the project tab, Diff."""
import asyncio

import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.chat import backend
from agenticworkspace.chat import session as chats
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import terminal_dock
from agenticworkspace.ui.components.chat_tab import tab_key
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
