"""Several projects at once: tabs in the top bar, separate sessions and messages, closing a project, theme switch."""
import pytest
from nicegui import ui
from nicegui.testing import User

from agenticworkspace import events, settings
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager
from agenticworkspace.terminal.manager import Launch
from conftest import wait_until
from test_terminal import FakePty


@pytest.fixture
def two_projects(tmp_path):
    settings.set("app.first_run_done", True)
    out = []
    for name in ("Prvi", "Drugi"):
        root = tmp_path / name
        root.mkdir()
        out.append(service.open_project(str(root)))
    return out


def _session(ctx, title: str):
    manager.get().use_factory(FakePty)
    return manager.get().start(ctx.id, "terminal", title, "Windows", str(ctx.root),
                               Launch(["lupina"], str(ctx.root), {}))


async def test_two_project_tabs_and_switch(user: User, two_projects) -> None:
    a, b = two_projects
    await user.open(f"/work?project={a.id}")
    await user.open(f"/work?project={b.id}")
    await user.should_see(marker=f"project-tab:{a.id}")
    tab_a = next(iter(user.find(marker=f"project-tab:{a.id}").elements))
    tab_b = next(iter(user.find(marker=f"project-tab:{b.id}").elements))
    assert tab_b.props["aria-selected"] == "true" and tab_a.props["aria-selected"] == "false"
    assert service.open_ids() == [a.id, b.id]
    user.find(marker=f"project-tab:{a.id}").click()
    await wait_until(lambda: any(e.props.get("aria-selected") == "true"
                              for e in user.find(marker=f"project-tab:{a.id}").elements))
    assert service.last_project_id() == a.id


async def test_project_sessions_and_messages_are_separate(user: User, two_projects) -> None:
    a, b = two_projects
    session_a = _session(a, "Seja prvega")
    try:
        await user.open(f"/work?project={a.id}")
        await user.should_see("Seja prvega")                         # A: the session is in the project's dock
        await user.open(f"/work?project={b.id}")
        await user.should_see(marker=f"project-sessions:{a.id}")          # count of running sessions on project A's tab
        assert next(iter(user.find(marker=f"project-sessions:{a.id}").elements)).text == "1"
        await user.should_not_see("Seja prvega")                     # A's session is not in project B's dock
        events.publish("message", project_id=a.id, level="info", text="samo za prvega")
        events.publish("message", project_id=b.id, level="info", text="za drugega")
        log = next(e for e in user.client.elements.values() if isinstance(e, ui.log))
        await wait_until(lambda: any("za drugega" in c.text for c in log.default_slot.children))
        assert not any("samo za prvega" in c.text for c in log.default_slot.children)
        assert session_a.active                                          # a project switch keeps the session
    finally:
        session_a.terminate()


async def test_closing_project_with_running_session_asks(user: User, two_projects) -> None:
    a, b = two_projects
    session_a = _session(a, "Dolga seja")
    await user.open(f"/work?project={a.id}")
    await user.open(f"/work?project={b.id}")
    await user.should_see(marker=f"project-close:{a.id}")
    user.find(marker=f"project-close:{a.id}").click()
    await user.should_see("Končaj seje in zapri")
    assert "Dolga seja" in " ".join(e.text for e in user.client.elements.values() if isinstance(e, ui.label))
    assert session_a.active and a.id in service.open_ids()             # without a confirmation nothing happens
    user.find(marker="confirm").click()
    await wait_until(lambda: a.id not in service.open_ids())
    await wait_until(lambda: not session_a.active)
    assert manager.get().for_project(a.id) == []                    # forgotten: no dead tabs on reopening
    await user.should_not_see(marker=f"project-tab:{a.id}")


async def test_closing_only_project_with_session_returns_to_start(user: User, two_projects, monkeypatch) -> None:
    # An ended session redraws the project tabs and deletes the × button the closing ran from — the redirect must
    # still happen (before: RuntimeError "parent element … has been deleted", the window stayed on the project).
    a, _b = two_projects
    session_a = _session(a, "Edina seja")
    original = manager.SessionManager.forget

    def forget_and_publish(self, session_id: str) -> None:   # a real PTY end publishes at once, a fake one only later
        original(self, session_id)
        events.publish("session.state", session_id=session_id)

    monkeypatch.setattr(manager.SessionManager, "forget", forget_and_publish)
    try:
        await user.open(f"/work?project={a.id}")
        assert service.open_ids() == [a.id]
        await user.should_see(marker=f"project-sessions:{a.id}")
        user.find(marker=f"project-close:{a.id}").click()
        await user.should_see("Končaj seje in zapri")
        user.find(marker="confirm").click()
        await user.should_see(marker="start-open")              # the start screen
        assert service.open_ids() == []
        await wait_until(lambda: not session_a.active)
    finally:
        session_a.terminate()                                         # failure before confirming: no live session left


async def test_switch_with_unsaved_while_session_redraws_tabs(user: User, two_projects) -> None:
    # The "Unsaved changes" window is open when the session count changes (a background agent starts/ends): the
    # project tabs redraw and the tab the switch ran from disappears — the window and the switch must stay.
    a, b = two_projects
    (b.root / "x.py").write_text("# x\n", encoding="utf-8")
    await user.open(f"/work?project={a.id}")
    await user.open(f"/work?project={b.id}")
    user.find(marker="tree:x.py").click()
    await wait_until(lambda: _cm(user) is not None)
    _cm(user).set_value("spremenjeno\n")
    user.find(marker=f"project-tab:{a.id}").click()
    await user.should_see(marker="unsaved-window")
    session_a = _session(a, "Agent v ozadju")                             # A's session count: 0 → 1, the tabs redraw
    try:
        await user.should_see(marker="unsaved-discard")
    finally:
        session_a.terminate()
    await wait_until(lambda: not session_a.active)                        # 1 → 0, one more draw; the window stays
    user.find(marker="unsaved-discard").click()
    await wait_until(lambda: service.last_project_id() == a.id)       # project A's page opened


def _cm(user: User) -> ui.codemirror | None:
    return next((e for e in user.client.elements.values() if isinstance(e, ui.codemirror)), None)


async def test_theme_switch_is_saved(user: User, two_projects) -> None:
    settings.set("ui.theme", "dark")
    await user.open(f"/work?project={two_projects[0].id}")
    await user.should_see(marker="theme-toggle")
    mode = next(e for e in user.client.elements.values() if isinstance(e, ui.dark_mode))
    assert mode.value is True
    user.find(marker="theme-toggle").click()                # theme menu
    user.find(marker="theme:light").click()
    await wait_until(lambda: settings.get("ui.theme") == "light")
    await wait_until(lambda: mode.value is False)              # saved in a thread, the theme follows
    user.find(marker="theme:dark").click()
    await wait_until(lambda: settings.get("ui.theme") == "dark")
    await wait_until(lambda: mode.value is True)
    user.find(marker="theme:system").click()                 # follows the system (Quasar "auto")
    await wait_until(lambda: settings.get("ui.theme") == "system")
    await wait_until(lambda: mode.value is None)


async def test_return_to_project_selects_bottom_session(user: User, two_projects) -> None:
    """On return to a project its session is selected in the bottom panel, not "Messages" (the terminal is drawn at
    once)."""
    from agenticworkspace.ui.components import terminal_dock
    a, b = two_projects
    session_a = _session(a, "Spodnja seja")
    session_a.place = "bottom"
    try:
        await user.open(f"/work?project={b.id}")
        await user.open(f"/work?project={a.id}")
        await user.should_see("Spodnja seja")
        assert terminal_dock.ACTIVE[a.id].bottom_tabs.value == f"s:{session_a.id}"
    finally:
        session_a.terminate()


async def test_list_of_all_projects_in_top_bar(user: User, two_projects) -> None:
    """▾ after the project tabs lists all open projects (the current one marked); a choice switches the project."""
    a, b = two_projects
    await user.open(f"/work?project={a.id}")
    await user.open(f"/work?project={b.id}")
    await user.should_see(marker="projects-all")
    menu = next(iter(user.find(marker="projects-all-menu").elements))
    items = [c for c in menu.default_slot.children if isinstance(c, ui.menu_item)]
    assert [m for c in items for m in c._markers] == [f"projects-all:{a.id}", f"projects-all:{b.id}"]
    assert items[1].props.get("aria-current") == "true" and "aria-current" not in items[0].props
    # screen reader: ▾ tells whether the list is open (in the real window on 2026-12-17 the attribute was missing)
    button = next(iter(user.find(marker="projects-all").elements))
    assert button.props.get("aria-expanded") == "false"
    menu.open()
    assert button.props.get("aria-expanded") == "true"
    menu.close()
    assert button.props.get("aria-expanded") == "false"
    user.find(marker=f"projects-all:{a.id}").click()
    await wait_until(lambda: service.last_project_id() == a.id)


async def test_click_on_session_in_projects_view_shows_it(user: User, two_projects, monkeypatch) -> None:
    """A session row under a project: in the same project it shows the session, in another it switches the project and
    shows the session; the terminal gets the keyboard focus (in the real window on 2026-12-17 it stayed on `body` after
    a project switch)."""
    from agenticworkspace.ui.components import terminal_dock, terminal_tab
    focused: list = []
    monkeypatch.setattr(terminal_tab.TerminalView, "focus", lambda self: focused.append(self))
    a, b = two_projects
    first, second = _session(a, "Prva seja"), _session(a, "Druga seja")
    first.place = second.place = "bottom"
    try:
        await user.open(f"/work?project={a.id}")
        dock = terminal_dock.ACTIVE[a.id]
        dock.bottom_tabs.set_value(f"s:{second.id}")
        user.find(marker="view-projects").click()
        await user.should_see(marker=f"project-session:{first.id}")
        row = next(iter(user.find(marker=f"project-session:{first.id}").elements))
        assert row.props["role"] == "button" and row.props["tabindex"] == "0"
        user.find(marker=f"project-session:{first.id}").click()         # the same project: only shows the session
        await wait_until(lambda: dock.bottom_tabs.value == f"s:{first.id}")
        await user.open(f"/work?project={b.id}")
        user.find(marker="view-projects").click()
        await user.should_see(marker=f"project-session:{second.id}")
        user.find(marker=f"project-session:{second.id}").click()        # another project: a switch, then the session
        await wait_until(lambda: service.last_project_id() == a.id)
        await wait_until(lambda: terminal_dock.ACTIVE[a.id] is not dock
                      and terminal_dock.ACTIVE[a.id].bottom_tabs.value == f"s:{second.id}")
        new_dock = terminal_dock.ACTIVE[a.id]
        await wait_until(lambda: new_dock.items[f"s:{second.id}"].view in focused)
    finally:
        first.terminate()
        second.terminate()


async def test_click_on_chat_in_projects_view_shows_it(user: User, two_projects, monkeypatch) -> None:
    """A chat that is answering: the row (also the space bar) opens it in the centre; a maximised bottom panel does not
    cover it; the message input gets the focus (typing without a click) — in another project after the new page
    connects."""
    from agenticworkspace.chat import session as chats
    from agenticworkspace.ui.components import terminal_dock
    from agenticworkspace.ui.components.chat_tab import ChatTab
    seen: list = []
    monkeypatch.setattr(ChatTab, "focus_input", lambda self: seen.append(("focus", self.chat.id)))
    orig_set_connected = terminal_dock.TerminalDock.set_connected
    monkeypatch.setattr(terminal_dock.TerminalDock, "set_connected",
                        lambda self, on: (seen.append(("connected", on)), orig_set_connected(self, on))[1])
    a, b = two_projects
    chat = chats.get().new(a)
    chat._running = True                                        # answering: among the project's running sessions
    try:
        await user.open(f"/work?project={a.id}")
        # a restored chat is a tab of a centre group, not necessarily selected
        tab = next(e for e in user.client.elements.values()
                   if isinstance(e, ui.tab) and e.props.get("name") == f"c:{chat.id}")
        tabs = tab.parent_slot.parent
        tabs.set_value(None)
        layout = terminal_dock.ACTIVE[a.id].layout
        layout.set_bottom_max(True)
        user.find(marker="view-projects").click()
        await user.should_see(marker=f"project-session:{chat.id}")
        user.find(marker=f"project-session:{chat.id}").trigger("keydown.space.prevent")
        await wait_until(lambda: tabs.value == f"c:{chat.id}")
        assert layout.bottom_max is False
        assert ("focus", chat.id) in seen
        await user.open(f"/work?project={b.id}")
        seen.clear()
        user.find(marker="view-projects").click()
        await user.should_see(marker=f"project-session:{chat.id}")
        user.find(marker=f"project-session:{chat.id}").click()           # another project: a switch, then the chat
        await wait_until(lambda: service.last_project_id() == a.id)
        # building the page adds the events at once: the chat focus must come after the last connect (the new page)
        await wait_until(lambda: ("connected", True) in seen
                      and ("focus", chat.id) in seen[len(seen) - seen[::-1].index(("connected", True)):])
    finally:
        chat._running = False


async def test_projects_view_shows_who_waits_for_you(user: User, two_projects) -> None:
    """A chat waiting for the user (the end of an answer or a decision) has the "waiting for you" badge in the Projects
    view."""
    from agenticworkspace.chat import session as chats
    a, _b = two_projects
    running, turn_chat, decision = chats.get().new(a), chats.get().new(a), chats.get().new(a)
    running._running = True
    turn_chat.your_turn = True                                   # the answer is done, the user has not replied yet
    decision.agent_state = "waiting"                              # idle, a background agent's decision is waiting
    try:
        await user.open(f"/work?project={a.id}")
        user.find(marker="view-projects").click()
        await user.should_see(marker=f"project-session:{turn_chat.id}")
        await user.should_see(marker=f"project-session:{decision.id}")

        def tag(chat):
            row = next(iter(user.find(marker=f"project-session:{chat.id}").elements))
            return next(e for e in row.descendants() if "aw-tag" in e.classes)
        assert tag(running).text == "pogovor teče" and "aw-tag--done" in tag(running).classes
        assert tag(turn_chat).text == "čaka nate" and "aw-tag--wait" in tag(turn_chat).classes
        running._set_agent("waiting")                                 # a decision during an answer
        await wait_until(lambda: tag(running).text == "čaka nate")
    finally:
        running._running = False


async def test_cancelled_switch_leaves_no_session_request(user: User, two_projects, monkeypatch) -> None:
    from agenticworkspace.ui.workspace import memory
    from agenticworkspace.ui.workspace.projects import ProjectTabs
    a, b = two_projects
    session = _session(a, "Seja prvega")
    try:
        await user.open(f"/work?project={a.id}")
        await user.open(f"/work?project={b.id}")

        async def ne(_self) -> bool:
            return False
        monkeypatch.setattr(ProjectTabs, "confirm_leave", ne)
        user.find(marker="view-projects").click()
        await user.should_see(marker=f"project-session:{session.id}")
        user.find(marker=f"project-session:{session.id}").click()
        await wait_until(lambda: a.id not in memory.FOCUS_SESSION)
        assert service.last_project_id() == b.id
    finally:
        session.terminate()


async def test_other_project_session_ended_meanwhile(user: User, two_projects) -> None:
    """The requested session is gone when the project opens: a notice as in the same project; a closed project forgets
    the request."""
    from agenticworkspace.ui.workspace import memory
    a, b = two_projects
    memory.FOCUS_SESSION[a.id] = "ni-je-vec"
    await user.open(f"/work?project={a.id}")
    await user.should_see("Seja je medtem končana.")
    assert a.id not in memory.FOCUS_SESSION
    memory.FOCUS_SESSION[b.id] = "ni-je-vec"
    memory.forget(b.id)
    assert b.id not in memory.FOCUS_SESSION


async def test_return_to_project_does_not_reopen_conflicts_window(user: User, tmp_path, real_git) -> None:
    """The "Conflicts" window opens by itself on a new conflict, not on every switch back to the project."""
    from test_ui_conflicts import _repo
    settings.set("app.first_run_done", True)
    ctx = service.open_project(str(_repo(tmp_path)))
    (tmp_path / "drugi").mkdir()
    other = service.open_project(str(tmp_path / "drugi"))
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflicts-window-blocks:a.txt")
    assert next(iter(user.find(marker="conflicts-window").elements)).parent_slot.parent.value is True
    await user.open(f"/work?project={other.id}")
    await user.open(f"/work?project={ctx.id}")
    await user.should_see(marker="conflict-open")             # the state is read (conflict strip)
    await user.should_see(marker="conflicts-window-blocks:a.txt")
    assert next(iter(user.find(marker="conflicts-window").elements)).parent_slot.parent.value is False
