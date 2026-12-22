"""QA round 1 (run 409): extra behaviour checks from SPEC P4 / ARCHITECTURE §18.5."""
import re
from importlib.resources import files
from pathlib import Path

import pytest
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager
from agenticworkspace.terminal.manager import Launch
from agenticworkspace.ui.components import terminal_dock
from conftest import wait_until
from test_ui_terminal_view import EndedPty


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    return service.open_project(str(root))


async def test_task_form_closed_during_start_keeps_session_tab(user: User, project, tmp_path) -> None:
    """The user closes "New task" while the session is starting: the session must not be left without a tab (P4: name,
    session)."""
    manager.get().use_factory(EndedPty)
    await user.open("/work")
    dock = terminal_dock.ACTIVE[project.id]
    dock.new_task()
    form = next(i for k, i in dock.items.items() if k.startswith("a:"))
    await dock.close(form.key)                                     # the form is closed, the session is still starting
    s = manager.get().start(project.id, "agent", None, "Windows", str(tmp_path),
                            Launch(["x"], str(tmp_path), {}), agent_id="claude", shell_label="Claude Code")
    dock._agent_started(form, s)                                   # must not raise
    await wait_until(lambda: f"s:{s.id}" in dock.items)
    s.terminate()


def test_app_shortcuts_work_after_a_button_click() -> None:
    """P4: Ctrl+J / Ctrl+Tab apply not only in the terminal (textarea). NiceGUI's default `ignore` also contains
    `button`, so the shortcuts would go dead after a click on a button (e.g. "New terminal")."""
    package = Path(str(files("agenticworkspace"))) / "ui" / "workspace"          # main window (package)
    code = "".join(p.read_text(encoding="utf-8") for p in sorted(package.glob("*.py")))
    call = re.search(r"ui\.keyboard\((.*)\)", code).group(1)
    assert "ignore" in call, "ui.keyboard without an explicit ignore uses the default one with 'button'"
    assert "button" not in call and "textarea" in call
