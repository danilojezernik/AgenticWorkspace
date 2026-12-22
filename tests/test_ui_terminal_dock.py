"""TerminalDock (ARCHITECTURE §18.5): tab names, rename, move, hide, close, Processes."""
import asyncio

import pytest
from nicegui import Client, ui
from nicegui.testing import User
from sqlmodel import Session as DbSession

from agenticworkspace import db, settings
from agenticworkspace.chat import session as chats
from agenticworkspace.core import env as env_mod
from agenticworkspace.models import SessionRecord
from agenticworkspace.projects import service
from agenticworkspace.terminal import agents, manager
from agenticworkspace.terminal.manager import Launch
from agenticworkspace.ui import workspace
from agenticworkspace.ui.components import terminal_dock, terminal_tab
from agenticworkspace.ui.components.git_oplog import OPS_KEY
from conftest import wait_until
from test_ui_terminal_view import EndedPty


@pytest.fixture
def project(tmp_path):
    settings.set("app.first_run_done", True)
    root = tmp_path / "Moj projekt"
    root.mkdir()
    return service.open_project(str(root))


class CountingFactory:
    """Counts PTY starts (moving a session must not start another)."""

    def __init__(self) -> None:
        self.n = 0
        self.argv: list[str] | None = None
        self.all_runs: list[list[str]] = []      # all starts in order (a terminal PTY starts once xterm has a size)

    def __call__(self, argv, **kw):
        self.n += 1
        self.argv = list(argv)
        self.all_runs.append(list(argv))
        return EndedPty(argv, **kw)


async def _in_context(user: User, coro):
    """The dialog needs the page's slot, as an event handler gets it on a click."""
    with user.client.content:
        return await coro


def _titles(user: User) -> list[str]:
    return [e.text for e in user.find(marker="tab-title").elements]


async def _open(user: User, project):
    factory = CountingFactory()
    manager.get().use_factory(factory)
    await user.open("/work")
    return terminal_dock.ACTIVE[project.id], factory


def _menu(user: User) -> ui.menu:
    return next(iter(user.find(marker="dock-new-menu").elements))


async def test_dock_plus_offers_terminal_and_agents(user: User, project) -> None:
    await _open(user, project)
    items = [c for c in _menu(user).default_slot.children if isinstance(c, ui.menu_item)]
    marks = [m for c in items for m in c._markers if ":" in m or m == "dock-new-terminal"]
    assert marks == ["dock-new-terminal", "dock-agent:claude", "dock-agent-all:claude", "dock-agent:codex"]
    assert [next(iter(c.default_slot.children)).text for c in items] == \
        ["Nov terminal", "Claude Code", "Claude Code – vsa dovoljenja", "Codex"]


async def test_menu_button_tip_yields_to_open_menu(user: User, project) -> None:
    """The tip of a button that opens a menu would cover the first items: the `aw-tip-menu` class hides it while the
    menu is open."""
    await _open(user, project)
    for mark in ("dock-new", "center-new", "hidden-tabs", "theme-toggle"):
        for button in user.find(marker=mark).elements:
            [tip] = [e for e in button.default_slot.children if isinstance(e, ui.tooltip)]
            assert "aw-tip-menu" in tip.classes, mark


async def test_click_on_dock_plus_starts_nothing(user: User, project) -> None:
    await _open(user, project)
    user.find(marker="dock-new").click()
    await asyncio.sleep(0.3)
    assert manager.get().for_project(project.id) == []


async def test_dock_plus_new_terminal_at_bottom(user: User, project) -> None:
    dock, _ = await _open(user, project)
    _menu(user).open()
    user.find(marker="dock-new-terminal").click()
    await wait_until(lambda: len(dock.keys("bottom")) == 1)
    [s] = manager.get().for_project(project.id)
    assert (s.kind, s.place) == ("terminal", "bottom")


async def test_dock_plus_starts_agent_at_bottom_without_task(user: User, project, tmp_path, monkeypatch) -> None:
    """The agent item: an agent session at once in the bottom panel, without a task — even when "New task" opens in the
    centre (setting "Agent terminal opens")."""
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    real = env_mod.shutil.which
    monkeypatch.setattr(env_mod.shutil, "which",
                        lambda name, *a, **k: str(exe) if name == "codex" else real(name, *a, **k))
    settings.set("agent.terminal_on_start", "center")
    dock, factory = await _open(user, project)
    _menu(user).open()
    user.find(marker="dock-agent:codex").click()
    await wait_until(lambda: manager.get().for_project(project.id))
    [s] = manager.get().for_project(project.id)
    assert (s.kind, s.agent_id, s.place, s.title) == ("agent", "codex", "bottom", "Codex")
    await wait_until(lambda: factory.n == 1)
    assert factory.argv == [str(exe), *agents.AGENTS["codex"].status_args]       # no task
    assert dock.keys("bottom") == [f"s:{s.id}"] and dock.bottom_tabs.value == f"s:{s.id}"
    assert dock.centre_items() == {}
    await user.should_see("Codex")


def _claude_exe(tmp_path, monkeypatch) -> str:
    exe = tmp_path / "claude.exe"
    exe.write_bytes(b"")
    real = env_mod.shutil.which
    monkeypatch.setattr(env_mod.shutil, "which",
                        lambda name, *a, **k: str(exe) if name == "claude" else real(name, *a, **k))
    return str(exe)


@pytest.mark.parametrize("marker", ["dock-agent-all:claude", "center-agent-all:claude"])
async def test_plus_starts_claude_with_all_permissions(user: User, project, tmp_path, monkeypatch, marker) -> None:
    exe = _claude_exe(tmp_path, monkeypatch)
    dock, factory = await _open(user, project)
    (_menu(user) if marker.startswith("dock") else next(iter(user.find(marker="center-new-menu").elements))).open()
    user.find(marker=marker).click()
    await wait_until(lambda: factory.n == 1)
    assert factory.argv == [exe, *agents.AGENTS["claude"].status_args, "--dangerously-skip-permissions"]
    [s] = manager.get().for_project(project.id)
    assert (s.title, s.place) == ("Claude Code – vsa dovoljenja", "bottom" if marker.startswith("dock") else "center")
    manager.get().rename(s.id, "moja")                   # own name: the tooltip still says it
    item = dock.items[f"s:{s.id}"]
    item.refresh()
    assert item.tip.text.startswith("Vsa dovoljenja")


@pytest.mark.parametrize("ticked", [True, False])
async def test_task_form_all_permissions(user: User, project, tmp_path, monkeypatch, ticked) -> None:
    exe = _claude_exe(tmp_path, monkeypatch)
    dock, factory = await _open(user, project)
    dock.new_task()
    await user.should_see(marker="agent-form-all")
    [box] = user.find(marker="agent-form-all").elements
    assert box.value is False
    box.set_value(ticked)
    user.find("Zaženi agenta").click()
    await wait_until(lambda: factory.n == 1)
    flag = ["--dangerously-skip-permissions"] if ticked else []
    assert factory.argv == [exe, *agents.AGENTS["claude"].status_args, *flag]
    assert manager.get().for_project(project.id)[0].all_permissions is ticked


async def test_task_form_of_codex_has_no_all_permissions(user: User, project) -> None:
    settings.set("agent.default", "codex")
    dock, _ = await _open(user, project)
    dock.new_task()
    await user.should_see("Nova naloga za Codex")
    await user.should_not_see(marker="agent-form-all")


async def test_dock_plus_missing_agent_warns(user: User, project, monkeypatch) -> None:
    monkeypatch.setattr(env_mod.shutil, "which", lambda *a, **k: None)
    dock, _ = await _open(user, project)
    _menu(user).open()
    user.find(marker="dock-agent:codex").click()
    await wait_until(lambda: any("Codex" in m and "Namesti" in m for m in user.notify.messages))
    assert manager.get().for_project(project.id) == [] and dock.keys("bottom") == []


async def test_dock_plus_start_error_not_silent(user: User, project, monkeypatch) -> None:
    """An error other than "agent missing" (e.g. a WSL path that cannot be mapped) must not leave the click without a
    response."""
    from agenticworkspace.terminal import agents

    def fail(*_a, **_k):
        raise ValueError("Pot ni v distribuciji.")

    monkeypatch.setattr(agents, "build_launch", fail)
    dock, _ = await _open(user, project)
    _menu(user).open()
    user.find(marker="dock-agent:codex").click()
    await wait_until(lambda: any("Codex" in m and "Pot ni v distribuciji." in m for m in user.notify.messages))
    assert manager.get().for_project(project.id) == [] and dock.keys("bottom") == []


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("kind", ["terminal", "agent"])
async def test_page_closed_during_start_session_adopted_by_new(user: User, project, tmp_path, monkeypatch, kind,
                                                           deleted) -> None:
    """A window refresh during the start: the session must not stay in the old dock (invisible) — the new page's dock
    reveals it. The old dock still lives after the refresh (the client is deleted only after `reconnect_timeout`)."""
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    real = env_mod.shutil.which
    monkeypatch.setattr(env_mod.shutil, "which",
                        lambda name, *a, **k: str(exe) if name == "codex" else real(name, *a, **k))
    old, _ = await _open(user, project)
    old_page = user.client
    await user.open("/work")
    new_ones = terminal_dock.ACTIVE[project.id]
    assert new_ones is not old
    if new_ones.layout.visible["bottom"]:
        new_ones.layout.toggle("bottom")
    if deleted:
        old.dispose()
    with old_page.content:
        s = await (old.new_terminal("bottom") if kind == "terminal" else old.new_agent("codex"))
    assert s is not None and s.active
    assert old.items == {} and new_ones.keys("bottom") == [f"s:{s.id}"]
    assert new_ones.layout.bottom_shown("terminal") and new_ones.bottom_tabs.value == f"s:{s.id}"


async def test_captions_without_id_and_sequential_names(user: User, project) -> None:
    dock, _ = await _open(user, project)
    await dock.new_terminal("bottom")
    await dock.new_terminal("bottom")
    await wait_until(lambda: sorted(_titles(user)) == ["Terminal 1", "Terminal 2"])
    for s in manager.get().for_project(project.id):
        assert all(s.id not in n for n in _titles(user))
    dock.new_task()                                     # the task form in the terminal (on Windows "New task" = Chat)
    assert any("Nova naloga" in n for n in _titles(user))


async def test_rename_changes_caption_and_record(user: User, project) -> None:
    dock, _ = await _open(user, project)
    s = await dock.new_terminal("bottom")
    task = asyncio.ensure_future(_in_context(user, dock.rename(s.id)))
    await user.should_see("Preimenuj zavihek")
    next(iter(user.find(marker="tab-name").elements)).set_value("gradnja")
    user.find(marker="rename-confirm").click()
    await task
    assert "gradnja" in _titles(user)
    with DbSession(db.init()) as dbs:
        assert dbs.get(SessionRecord, s.id).title == "gradnja"


async def test_move_keeps_session(user: User, project) -> None:
    dock, factory = await _open(user, project)
    s = await dock.new_terminal("bottom")
    await wait_until(lambda: factory.n == 1)               # deferred start: PTY after the measurement or 1.5 s
    pid, sid = s.pid, s.id
    with user.client.content:
        dock.move(sid, "center")
    assert s.place == "center" and f"s:{sid}" in dock.centre_items()
    with user.client.content:
        dock.move(sid, "bottom")
    assert s.place == "bottom" and f"s:{sid}" not in dock.centre_items()
    assert (s.id, s.pid) == (sid, pid) and manager.get().for_project(project.id) == [s]
    assert factory.n == 1
    assert sum(isinstance(e, ui.xterm) for e in user.client.elements.values()) == 1


async def test_hiding_panel_does_not_end_sessions(user: User, project) -> None:
    dock, _ = await _open(user, project)
    dock.layout.show_bottom()
    s = await dock.new_terminal("bottom")
    dock.layout.toggle("bottom")
    assert not dock.layout.visible["bottom"] and s.active
    dock.layout.toggle("bottom")
    assert dock.layout.visible["bottom"] and s.active and f"s:{s.id}" in dock.items


async def test_closing_cancel_or_end(user: User, project) -> None:
    dock, factory = await _open(user, project)
    s = await dock.new_terminal("center")
    await wait_until(lambda: factory.n == 1)
    s.write("\x1b[24;1R")                                  # the terminal's reply to a shell query is not user input
    assert not s.touched
    s.write("dir\r")
    assert s.touched
    task = asyncio.ensure_future(_in_context(user, dock.close(f"s:{s.id}")))
    await user.should_see("Zapiranje ga bo končalo")
    user.find("Prekliči").click()
    assert await asyncio.wait_for(task, 5) is False and s.active and f"s:{s.id}" in dock.items
    task = asyncio.ensure_future(_in_context(user, dock.close(f"s:{s.id}")))
    await user.should_see("Zapiranje ga bo končalo")
    user.find(marker="end-process").click()
    assert await asyncio.wait_for(task, 5) is True
    await wait_until(lambda: manager.get().for_project(project.id) == [])
    assert f"s:{s.id}" not in dock.items


async def test_closing_terminal_without_input_does_not_ask(user: User, project) -> None:
    dock, factory = await _open(user, project)
    s = await dock.new_terminal("center")
    await wait_until(lambda: factory.n == 1)
    assert await asyncio.wait_for(_in_context(user, dock.close(f"s:{s.id}")), 5) is True
    await wait_until(lambda: manager.get().for_project(project.id) == [])
    assert f"s:{s.id}" not in dock.items


@pytest.mark.parametrize(("typed", "counts"), [
    ("", False),
    ("\x1b", False),                                       # a lone ESC
    ("\x1b[A", False),                                     # a bare arrow key
    ("\x1b[24;1R", False),                                 # reply to a cursor position query
    ("\x1b[I", False), ("\x1b[O", False),                  # focus
    ("\x1b[<0;10;5M", False),                              # mouse
    ("\x1b[200~git status\x1b[201~", True),                # pasted text
    ("a", True), ("\r", True), ("\x03", True),             # character, Enter, Ctrl+C
])
def test_user_input_separates_input_from_terminal_replies(typed: str, counts: bool) -> None:
    assert manager._user_input(typed) is counts


async def test_closing_agent_session_asks_even_without_input(user: User, project) -> None:
    dock, factory = await _open(user, project)
    s = await dock.new_terminal("center")
    await wait_until(lambda: factory.n == 1)
    s.kind = "agent"                                       # the agent works alone: asking does not need input
    assert not s.touched
    task = asyncio.ensure_future(_in_context(user, dock.close(f"s:{s.id}")))
    await user.should_see("Zapiranje ga bo končalo")
    user.find("Prekliči").click()
    assert await asyncio.wait_for(task, 5) is False and s.active


async def test_self_ended_session_stays_with_code(user: User, project) -> None:
    dock, _ = await _open(user, project)
    s = await dock.new_terminal("bottom")
    await wait_until(lambda: s.pid is not None)
    s.terminate()
    await wait_until(lambda: not s.active)
    await user.should_see("Seja je končana (koda 0)")
    assert f"s:{s.id}" in dock.items


async def test_processes_show_name_state_pid_id(user: User, project) -> None:
    dock, factory = await _open(user, project)
    s = await dock.new_terminal("bottom")
    await wait_until(lambda: factory.n == 1)
    rows = dock.process_rows()
    assert [(r.name, r.state, r.pid, r.session_id) for r in rows] == [("Terminal 1", "Seja teče", s.pid, s.id)]
    dock.bottom_tabs.set_value(terminal_dock.PROCESSES_KEY)
    await user.should_see(s.id)
    await user.should_see("Terminal 1")


async def test_centre_plus_adds_terminal_and_task_also_with_open_ones(user: User, project) -> None:
    """The empty state (with buttons) disappears with the first tab; the "+" in the centre's tab row stays always
    reachable."""
    dock, _ = await _open(user, project)
    menu = next(iter(user.find(marker="center-new-menu").elements))
    for n in (1, 2):
        menu.open()
        user.find(marker="center-new-terminal").click()
        await wait_until(lambda n=n: len(dock.centre_items()) == n)
    assert all(item.place == "center" for item in dock.centre_items().values())
    menu.open()
    user.find(marker="center-new-task").click()                # on Windows: Chat (a centre tab, not the dock's)
    await wait_until(lambda: len(chats.get().for_project(project.id)) == 1)
    assert len(dock.centre_items()) == 2


async def test_bottom_sessions_before_fixed_tabs(user: User, project) -> None:
    """DESIGN §5.1: session tabs on the left, the fixed "Messages", "Git operations" and "Processes" at the end of the
    row."""
    dock, _ = await _open(user, project)
    await dock.new_terminal("bottom")
    await dock.new_terminal("bottom")
    names = [t.props.get("name") for t in dock.bottom_tabs.default_slot.children]
    assert names[-3:] == [terminal_dock.MESSAGES_KEY, OPS_KEY, terminal_dock.PROCESSES_KEY]
    assert names[:2] == list(dock.keys("bottom"))


async def test_group_plus_adds_terminal_to_that_group(user: User, project) -> None:
    """Split centre: "+" → New terminal in the second group adds the session to that group."""
    dock, _ = await _open(user, project)
    with user.client.content:
        await dock.new_terminal("center")
        s2 = await dock.new_terminal("center")
    groups = dock.centre
    groups.tree.split(f"s:{s2.id}", "right")
    groups.refresh_layout()
    menu = next(iter(user.find(marker="center-new-menu:g2").elements))
    menu.open()
    user.find(marker="center-new-terminal:g2").click()
    await wait_until(lambda: len(dock.centre_items()) == 3)
    [new_ones] = [k for k in dock.centre_items() if k not in groups.tree.group("g1").keys and k != f"s:{s2.id}"]
    assert groups.tree.group_of(new_ones).id == "g2" and groups.active_key() == new_ones


async def test_group_plus_starts_agent_in_that_group_without_task(user: User, project, tmp_path,
                                                                     monkeypatch) -> None:
    """"+" in a centre group → agent: a session at once in that group, without a task — even when "New task" opens at
    the bottom (the "Agent terminal opens" setting applies only to the form)."""
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    real = env_mod.shutil.which
    monkeypatch.setattr(env_mod.shutil, "which",
                        lambda name, *a, **k: str(exe) if name == "codex" else real(name, *a, **k))
    settings.set("agent.terminal_on_start", "bottom")
    dock, factory = await _open(user, project)
    with user.client.content:
        await dock.new_terminal("center")
        s2 = await dock.new_terminal("center")
    groups = dock.centre
    groups.tree.split(f"s:{s2.id}", "right")
    groups.refresh_layout()
    menu = next(iter(user.find(marker="center-new-menu:g2").elements))
    menu.open()
    user.find(marker="center-agent:codex:g2").click()
    await wait_until(lambda: len(dock.centre_items()) == 3)
    [s] = [x for x in manager.get().for_project(project.id) if x.kind == "agent"]
    assert (s.agent_id, s.place, s.title) == ("codex", "center", "Codex")
    assert groups.tree.group_of(f"s:{s.id}").id == "g2" and groups.active_key() == f"s:{s.id}"
    await wait_until(lambda: factory.n == 3)
    # no task
    assert [a for a in factory.all_runs if a[0] == str(exe)] == [[str(exe), *agents.AGENTS["codex"].status_args]]
    assert dock.keys("bottom") == []


@pytest.mark.parametrize("kind", ["terminal", "agent"])
async def test_group_plus_vanishing_during_start_goes_to_active(user: User, project, tmp_path, monkeypatch,
                                                              kind) -> None:
    """The "+" group disappeared during the start (its last tab closed): the session goes to the active group, not to an
    error."""
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"")
    real = env_mod.shutil.which
    monkeypatch.setattr(env_mod.shutil, "which",
                        lambda name, *a, **k: str(exe) if name == "codex" else real(name, *a, **k))
    dock, _ = await _open(user, project)
    with user.client.content:
        s = await (dock.new_terminal("center", group="g9") if kind == "terminal"
                   else dock.new_agent("codex", "center", group="g9"))
    assert s is not None and s.place == "center"
    assert dock.centre.tree.group_of(f"s:{s.id}") is dock.centre.tree.active_group()


async def test_ctrl_tab_cycles_in_active_group(user: User, project) -> None:
    dock, _ = await _open(user, project)
    with user.client.content:
        t1 = await dock.new_terminal("center")
        t2 = await dock.new_terminal("center")
        t3 = await dock.new_terminal("center")
    groups = dock.centre
    groups.tree.split(f"s:{t3.id}", "right")
    groups.refresh_layout()
    groups.activate(f"s:{t1.id}")
    dock.cycle(1)
    assert groups.active_key() == f"s:{t2.id}"
    dock.cycle(1)
    assert groups.active_key() == f"s:{t1.id}" and groups.tree.active_id == "g1"


async def test_task_form_in_group_replaced_by_session_in_same_group(user: User, project, tmp_path) -> None:
    """"New task" in the second group: the session the form starts stays in that group (the form was the only tab)."""
    settings.set("agent.terminal_on_start", "center")
    dock, _ = await _open(user, project)
    with user.client.content:
        await dock.new_terminal("center")
        s2 = await dock.new_terminal("center")
    groups = dock.centre
    groups.tree.split(f"s:{s2.id}", "right")
    groups.refresh_layout()
    with user.client.content:
        dock.new_task("g2")
        [form] = [i for i in dock.centre_items().values() if i.key.startswith("a:")]
        groups.relocate(f"s:{s2.id}", "g1")
        assert groups.tree.group("g2").keys == [form.key]
        s = manager.get().start(project.id, "agent", None, "Windows", str(tmp_path),
                                Launch(["x"], str(tmp_path), {}), agent_id="claude", shell_label="Claude Code")
        dock._agent_started(form, s)
    assert groups.tree.group_of(f"s:{s.id}").id == "g2" and form.key not in dock.items
    assert [g.id for g in groups.tree.groups()] == ["g1", "g2"]
    s.terminate()


# --- focus: an opened or selected session tab accepts typing without a click -----------------------------------------
def _fokusi(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(terminal_tab.TerminalView, "focus", lambda self: calls.append(self.session.id))
    return calls


async def test_new_terminal_or_agent_gets_focus(user: User, project, monkeypatch) -> None:
    dock, _ = await _open(user, project)
    fokusi = _fokusi(monkeypatch)
    with user.client.content:
        bottom = await dock.new_terminal("bottom")
        centre = await dock.new_terminal("center")
    assert bottom.id in fokusi and fokusi[-1] == centre.id


async def test_session_tab_switch_moves_focus_to_terminal(user: User, project, monkeypatch) -> None:
    dock, _ = await _open(user, project)
    with user.client.content:
        t1 = await dock.new_terminal("center")
        await dock.new_terminal("center")
        s1 = await dock.new_terminal("bottom")
        await dock.new_terminal("bottom")
    fokusi = _fokusi(monkeypatch)
    dock.centre.activate(f"s:{t1.id}")                 # a click on a tab in the centre
    assert fokusi == [t1.id]
    dock.bottom_tabs.set_value(f"s:{s1.id}")           # a click on a tab at the bottom
    assert fokusi == [t1.id, s1.id]


async def test_focus_does_not_jump_without_tab_change_or_while_building(user: User, project, monkeypatch) -> None:
    dock, _ = await _open(user, project)
    with user.client.content:
        await dock.new_terminal("center")
    fokusi = _fokusi(monkeypatch)
    dock.centre._on_change()                           # e.g. a splitter ratio: the active tab is the same
    dock.bottom_tabs.set_value(terminal_dock.MESSAGES_KEY)
    assert fokusi == []
    dock.set_connected(False)                          # page build or another project: focus stays where it is
    with user.client.content:
        await dock.new_terminal("center")
    assert fokusi == []


def _layout(client: Client) -> dict:
    """The layout as the client sees it at the first draw: the bottom splitter, the left panel's views, the bottom
    windows."""
    els = list(client.elements.values())

    def marked(marker: str):
        return next(e for e in els if marker in e._markers)

    lower = next(e for e in els if isinstance(e, ui.splitter) and e.props.get("horizontal"))
    pane = marked("projects-view").parent_slot.parent.parent_slot.parent      # the "Projects" view → the left panel
    views = [e for e in pane.default_slot.children if "aw-pbody" in e.classes]
    return {"spodnji_zlozen": "aw-collapsed" in lower.classes, "vidni_pogledi": sum(p.visible for p in views),
            "terminal": marked("terminal-pane").visible, "git": marked("git-window").visible,
            "zavihki_projektov": any(m.startswith("project-tab:") for e in els for m in e._markers)}


async def test_page_with_live_session_first_draws_in_final_layout(user: User, project, monkeypatch) -> None:
    """The live session's timer (TerminalView) calls `client.connected()` during the page build, so NiceGUI sends the
    page with the elements built so far. The layout must already be final: the bottom panel collapsed (hidden in
    settings), one left panel view visible, of the bottom windows only Terminal, project tabs — otherwise the window
    jumps on a project switch."""
    dock, _ = await _open(user, project)
    with user.client.content:
        assert await dock.new_terminal("center") is not None
    snapshots: list[dict] = []
    building = {"koncana": False}
    real_reply, real_build = Client.build_response, workspace._build

    def reply(self, request, status_code=200):
        if self.page.path == "/work":
            snapshots.append({**_layout(self), "gradnja_koncana": building["koncana"]})
        return real_reply(self, request, status_code)

    async def build(client, ctx):
        await real_build(client, ctx)
        building["koncana"] = True

    monkeypatch.setattr(Client, "build_response", reply)
    monkeypatch.setattr(workspace, "_build", build)
    await user.open("/work")
    # test premise: the reply left during the build (the live session's timer triggers it)
    assert snapshots == [{"spodnji_zlozen": True, "vidni_pogledi": 1, "terminal": True, "git": False,
                         "zavihki_projektov": True, "gradnja_koncana": False}]
