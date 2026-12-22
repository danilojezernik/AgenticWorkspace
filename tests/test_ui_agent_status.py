"""The "waiting for you / finished" sign on the agent session tab, in the "+" menu, the empty centre and the project
tab."""
import asyncio
from pathlib import Path

import pytest
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager
from agenticworkspace.terminal.manager import Launch
from agenticworkspace.ui.components import terminal_dock
from conftest import wait_until
from test_agent_status import ChunkPty

WAITING_TIP = "Agent čaka na tvoj odgovor"
FINISHED_TIP = "Agent je končal odgovor — še ni pregledan"


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    return service.open_project(str(root))


def _agent(project, place: str = "center"):
    return manager.get().start(project.id, "agent", None, "Windows", str(project.root), Launch(["x"], None, {}),
                               "claude", place=place)


async def _open(user: User, project, n: int = 1):
    """`n` agent sessions in the centre (the last one selected), then the project page that adopts them."""
    manager.get().use_factory(ChunkPty)
    sessions = [_agent(project) for _ in range(n)]
    await user.open("/work")
    return terminal_dock.ACTIVE[project.id], sessions


_counter = iter(range(10_000))


async def _emit_mark(s, mark: str) -> None:
    """The agent prints a mark; returns once the session has read the chunk."""
    token = f"kos{next(_counter)}"
    s._pty.chunks.put(f"\x1b]777;notify;aw;{mark}\x07")
    s._pty.chunks.put(token)
    await wait_until(lambda: token in s.read_from(0)[0])


async def test_waiting_on_tab(user: User, project) -> None:
    dock, [s] = await _open(user, project)
    await _emit_mark(s, "waiting")
    await user.should_see(marker=f"agent-state:{s.id}")
    assert dock.items[f"s:{s.id}"].tip.text.startswith(WAITING_TIP)      # "waiting" also on a visible tab
    s.write("y")
    await user.should_not_see(marker=f"agent-state:{s.id}")
    assert WAITING_TIP not in dock.items[f"s:{s.id}"].tip.text


async def test_finished_on_hidden_tab(user: User, project) -> None:
    dock, [first, second] = await _open(user, project, 2)
    assert dock.centre.active_key() == f"s:{second.id}"
    await _emit_mark(first, "finished")
    await user.should_see(marker=f"agent-state:{first.id}")
    assert dock.items[f"s:{first.id}"].tip.text.startswith(FINISHED_TIP)
    dock.centre.activate(f"s:{first.id}")
    await wait_until(lambda: first.agent_state is None)
    await user.should_not_see(marker=f"agent-state:{first.id}")


async def test_finished_before_page_open_stays_on_hidden_tab(user: User, project) -> None:
    """The agent finishes while the project page is not open (another project, start); building the page does not "see"
    the tabs."""
    manager.get().use_factory(ChunkPty)
    first, second = _agent(project), _agent(project)
    await _emit_mark(first, "finished")
    await user.open("/work")
    dock = terminal_dock.ACTIVE[project.id]
    await wait_until(lambda: dock.centre.active_key() == f"s:{second.id}")
    await user.should_see(marker=f"agent-state:{first.id}")
    assert first.agent_state == "finished"


async def test_finished_on_visible_tab_not_shown(user: User, project) -> None:
    _, [s] = await _open(user, project)
    await _emit_mark(s, "finished")
    await wait_until(lambda: s.agent_state is None)
    await user.should_not_see(marker=f"agent-state:{s.id}")


async def test_finished_with_inactive_window(user: User, project) -> None:
    dock, [s] = await _open(user, project)
    dock.set_window_active(False)
    await _emit_mark(s, "finished")
    await asyncio.sleep(0.1)                                           # the session event handled in the page's loop
    assert s.agent_state == "finished"
    await user.should_see(marker=f"agent-state:{s.id}")
    dock.set_window_active(True)
    assert s.agent_state is None


async def test_finished_on_hidden_bottom_panel(user: User, project) -> None:
    """A session in the bottom panel, which is hidden: the tab is not visible, "finished" stays until the panel is
    shown."""
    manager.get().use_factory(ChunkPty)
    s = _agent(project, "bottom")
    await user.open("/work")
    dock = terminal_dock.ACTIVE[project.id]
    if dock.layout.bottom_shown("terminal"):
        dock.layout.toggle("bottom")
    await _emit_mark(s, "finished")
    await asyncio.sleep(0.1)
    assert s.agent_state == "finished"
    dock.layout.show_bottom("terminal")
    await wait_until(lambda: s.agent_state is None)


def test_windows_js_emits_active() -> None:
    import agenticworkspace
    js = (Path(agenticworkspace.__file__).parent / "assets" / "windows.js").read_text(encoding="utf-8")
    start = js.index("active: function")
    assert 'emitEvent("aw_window_active"' in js[start:js.index("}", js.index("{", start)) + 1]


# --- Step 5: the "+" menu, empty centre, project tab -----------------------------------------------------------------

async def test_task_with_waiting_agent_in_menu_and_empty_centre(user: User, git_project) -> None:
    from agenticworkspace.projects import tasks
    settings.set("app.first_run_done", True)
    new, _ = tasks.create_task(git_project, "prijava", "main")
    manager.get().use_factory(ChunkPty)
    s = manager.get().start(git_project.id, "agent", None, "Windows", str(tasks.folder_for(git_project, "prijava")),
                            Launch(["x"], None, {}), "claude", place="bottom", task_id=new.id)
    await user.open(f"/work?project={git_project.id}")
    await user.should_see(marker=f"empty-task:{new.id}")
    await user.should_not_see(marker=f"task-sign:{new.id}")
    await _emit_mark(s, "waiting")
    await user.should_see(marker=f"task-sign:{new.id}:empty")
    await user.should_see(marker=f"center-task:{new.id}")
    menu = [e for e in user.find(marker=f"task-sign:{new.id}").elements
            if f"task-sign:{new.id}:empty" not in e._markers]
    assert menu and all(e.visible for e in menu)                        # also in every group's "+" menu
    rows = user.find(marker=f"center-task:{new.id}").elements    # the sign is aria-hidden: sentence in aria-label
    assert rows and all(WAITING_TIP in e.props.get("aria-label", "") for e in rows)
    s.write("y")
    await user.should_not_see(marker=f"task-sign:{new.id}")


@pytest.fixture
def two_projects(tmp_path):
    settings.set("app.first_run_done", True)
    out = []
    for name in ("Prvi", "Drugi"):
        root = tmp_path / name
        root.mkdir()
        out.append(service.open_project(str(root)))
    return out


async def test_project_tab_shows_waiting_from_other_project(user: User, two_projects) -> None:
    a, b = two_projects
    manager.get().use_factory(ChunkPty)
    s = _agent(b)
    await user.open(f"/work?project={b.id}")
    await user.open(f"/work?project={a.id}")                       # we are looking at the first project
    await user.should_not_see(marker=f"project-state:{b.id}")
    await _emit_mark(s, "waiting")
    await user.should_see(marker=f"project-state:{b.id}")
    tab = next(iter(user.find(marker=f"project-tab:{b.id}").elements))
    assert any(WAITING_TIP in t.text and s.title in t.text for t in tab.descendants() if hasattr(t, "text"))
    s.write("y")
    await user.should_not_see(marker=f"project-state:{b.id}")


async def test_finished_from_background_project_after_switch(user: User, two_projects) -> None:
    """The old page stays alive for `reconnect_timeout`; once disconnected, "finished" on its visible tab is not seen
    and the project tab shows it."""
    a, b = two_projects
    manager.get().use_factory(ChunkPty)
    s = _agent(b)
    old = await user.open(f"/work?project={b.id}")                # the session tab is visible in the centre

    def names() -> list[str]:
        return [getattr(h, "__qualname__", "") for h in old.disconnect_handlers]

    await wait_until(lambda: any(i.endswith(".on_disconnect") for i in names()))     # building still runs after it
    for h in old.disconnect_handlers:                             # project switch: the page disconnects (the test
        old.safe_invoke(h)                                        # simulates it; nothing else does)
    await user.open(f"/work?project={a.id}")
    await _emit_mark(s, "finished")
    assert s.agent_state == "finished"
    await user.should_see(marker=f"project-state:{b.id}")


async def test_no_state_no_sign(user: User, project) -> None:
    _, [s] = await _open(user, project)
    await _emit_mark(s, "prompt")
    await user.should_see(marker=f"project-tab:{project.id}")
    await user.should_not_see(marker=f"project-state:{project.id}")
