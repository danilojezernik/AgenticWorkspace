import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.core import env as env_mod
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager
from agenticworkspace.ui.components import terminal_dock
from conftest import wait_until
from test_terminal import FakePty


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    return service.open_project(str(root))


async def test_new_task_without_agent_shows_instructions(user: User, project, monkeypatch) -> None:
    monkeypatch.setattr(env_mod.shutil, "which", lambda *a, **k: None)
    await user.open("/work")
    terminal_dock.ACTIVE[project.id].new_task()        # the task form in the terminal (on Windows "New task" = Chat)
    await user.should_see("Zaženi agenta")
    user.find("Zaženi agenta").click()
    await user.should_see("ni najden")
    await user.should_see("Namesti")
    assert manager.get().for_project(project.id) == []


async def test_new_task_with_default_codex(user: User, project) -> None:
    settings.set("agent.default", "codex")
    await user.open("/work")
    terminal_dock.ACTIVE[project.id].new_task()
    await user.should_see("Nova naloga za Codex")


async def test_terminal_tab_shows_project_and_environment(user: User, project) -> None:
    manager.get().use_factory(FakePty)
    await user.open("/work")
    user.find(marker="empty-new-terminal").click()
    await wait_until(lambda: manager.get().for_project(project.id))
    await user.should_see("Terminal 1")
    await user.should_see("Seja teče")
    assert any(isinstance(e, ui.xterm) for e in user.client.elements.values())
    sess = manager.get().for_project(project.id)[0]
    await wait_until(lambda: sess._pty is not None)
    assert sess._pty.written == []                      # no automatic input


async def test_dot_on_terminal_button_only_while_session_runs(user: User, project) -> None:
    """DESIGN §left menu: an --aw-ok dot in the corner of the Terminal button while any project session runs."""
    manager.get().use_factory(FakePty)
    await user.open("/work")
    await user.should_not_see(marker="terminal-dot")
    user.find(marker="empty-new-terminal").click()
    await user.should_see(marker="terminal-dot")
    sess = manager.get().for_project(project.id)[0]
    await wait_until(lambda: sess.pid is not None)
    sess.terminate()
    await wait_until(lambda: not sess.active)
    await user.should_not_see(marker="terminal-dot")


async def test_closing_active_session_asks(user: User, project) -> None:
    manager.get().use_factory(FakePty)
    await user.open("/work")
    user.find(marker="empty-new-terminal").click()
    await user.should_see("Seja teče")
    manager.get().active(project.id)[0].write("dir\r")          # without input, closing does not ask
    user.find(marker="tab-close").click()
    await user.should_see("Zapiranje ga bo končalo")
    user.find("Prekliči").click()
    assert manager.get().active(project.id)
    user.find(marker="tab-close").click()
    user.find("Končaj proces").click()
    await wait_until(lambda: not manager.get().for_project(project.id))
