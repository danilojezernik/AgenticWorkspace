"""TerminalDock (ARCHITECTURE §18.5): session tabs in the centre and in the bottom panel, moving a session between
them, renaming, closing, the "Processes" list.

One session = one `Session` in `SessionManager` and one view (`TerminalView`) at a time. A move replaces the view;
it does not restart the session or change its process; the output is replayed from the session's buffer. Three
separate actions: hide the panel (`layout.toggle`, sessions untouched), close a tab (`close`, ends the process) and
a process that ends on its own (the tab stays, the status strip shows the code)."""
from __future__ import annotations

import contextlib
import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from nicegui import run, ui

from agenticworkspace import events, settings
from agenticworkspace.core import proc
from agenticworkspace.i18n import t
from agenticworkspace.models import ParallelTask
from agenticworkspace.projects import tasks
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.terminal import agents
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.terminal.manager import Session
from agenticworkspace.ui.components import dialogs, task_dialog, theme, toast
from agenticworkspace.ui.components.editor_groups import EditorGroups
from agenticworkspace.ui.components.git_oplog import OPS_KEY
from agenticworkspace.ui.components.layout import PanelLayout
from agenticworkspace.ui.components.terminal_tab import AgentTab, TerminalTab, status_text

Place = Literal["center", "bottom"]
ACTIVE: dict[int, TerminalDock] = {}      # dock of the open workspace by project id (for tests and diagnostics)
MESSAGES_KEY = "messages"
PROCESSES_KEY = "processes"
FIXED_BOTTOM = (MESSAGES_KEY, OPS_KEY, PROCESSES_KEY)     # the dock's fixed tabs, at the end of the row


@dataclass(frozen=True)
class ProcessRow:
    name: str
    kind: str                     # »terminal« | »agent«
    shell: str                    # »PowerShell · Windows« …
    pid: int | None
    state: str
    session_id: str
    size: str                     # "40×120" or "—" until the first measurement
    place: str


def shell_label(shell: str) -> str:
    """Human name of the shell from the `terminal.shell` setting."""
    if shell == "powershell":
        return "PowerShell"
    if shell.startswith("wsl"):
        return "Bash"
    return shell or "Terminal"


def start_agent_session(ctx: ProjectContext, agent_id: str, place: Place = "center", cwd: str | None = None, *,
                        title: str | None = None, task_id: int | None = None, resume: bool = False,
                        all_permissions: bool = False) -> Session:
    """An agent session in the project without an initial task (synchronous, for `run.io_bound`); the dock that adopts
    the session adds the tab (`_started` or `adopt_live` when the project page is built). `cwd`: folder (e.g. the folder
    of parallel task `task_id`); None = by the "terminal.folder" setting; `resume` = continue the last chat in the
    folder; `all_permissions` = the agent never asks. `AgentMissing`, `OSError`, `ValueError` go to the caller."""
    if cwd is None:
        cwd, _home = term_manager.default_cwd(str(ctx.root), ctx.env, ctx.id)
    launch = agents.build_launch(agent_id, ctx.env, cwd, "", proc.get_runner(), resume=resume,
                                 all_permissions=all_permissions)
    spec = agents.AGENTS[agent_id]
    return term_manager.get().start(ctx.id, "agent", title, ctx.env.label, cwd, launch, agent_id,
                                    shell_label=spec.name, place=place, wait_for_size=term_manager.START_WAIT_S,
                                    task_id=task_id, all_permissions=all_permissions)


class TerminalDock:
    def __init__(self, ctx: ProjectContext, layout: PanelLayout, centre: EditorGroups,
                 bottom: tuple[ui.tabs, ui.tab_panels], dark: bool, on_change: Callable[[], None], *,
                 centre_keys: Callable[[], list[str]] | None = None,
                 on_tasks: Callable[[], Awaitable[None] | None] | None = None,
                 on_finish: Callable[[int], Awaitable[None]] | None = None) -> None:
        self.ctx = ctx
        ACTIVE[ctx.id] = self
        self.layout = layout
        self.centre = centre                # split centre: tab groups (EditorGroups)
        self.bottom_tabs, self.bottom_panels = bottom
        self.dark = dark
        self.on_change = on_change
        self.centre_keys = centre_keys or (lambda: self.keys("center"))
        self.on_tasks = on_tasks or (lambda: None)      # the list of parallel tasks changed (the centre's "+" menu)
        self.on_finish = on_finish                      # "Finish task…" in a task tab's menu (task id)
        self._tasks: dict[int, ParallelTask | None] = {}    # task records of sessions (tab icon and description)
        # tabs being closed and tasks being opened: while the state is read (Git in a thread) a second ✕ or click does
        # not open a second "Close task" dialog nor start a second session in the same folder
        self._closing: set[str] = set()
        self._opening: set[int] = set()
        self.items: dict[str, TerminalTab | AgentTab] = {}
        self._agent_n = 0
        self._disposed = False
        self._chrome: tuple[bool, bool] | None = None
        self._max_btn: ui.button | None = None
        self._max_tip: ui.tooltip | None = None
        self._window_active = True          # foreground window (windows.js → aw_window_active); browser, tests: always
        # page built and connected (set_connected); while building, when each new tab is briefly selected, and after
        # disconnecting (another project, sleep) nothing is marked as seen
        self._connected = False
        self._centre_key: str | None = None  # the centre's active tab at the last change (focus only on a switch)
        with self.bottom_tabs:
            ui.tab(PROCESSES_KEY, label=t("terminal.dock.processes")).props("no-caps")
        with self.bottom_panels:
            with ui.tab_panel(PROCESSES_KEY).classes("aw-termpanel"):
                with ui.column().classes("aw-pbody aw-procs").mark("processes"):
                    self._processes_view()
        self.bottom_tabs.on_value_change(lambda e: (self._fit_key(e.value), self.mark_seen(), self._focus_key(e.value)))
        self._unsubscribers = [events.subscribe("session.state", self._on_state),
                               events.subscribe("settings.changed", self._on_setting)]

    # --- building ---------------------------------------------------------------------------------------------------
    def build_actions(self) -> None:
        """Bottom panel header buttons (called inside the header container): "+" (New terminal menu · agents from
        `AGENTS`) · Maximize/Restore · Hide."""
        with (theme.attrs(ui.button(icon="add", color=None).classes("aw-btn aw-btn--icon")
                          .props("flat aria-haspopup=menu"), {"aria-label": t("terminal.dock.new")}).mark("dock-new")):
            theme.menu_tip(t("terminal.dock.new"))
            with ui.menu().mark("dock-new-menu"):
                ui.menu_item(t("terminal.dock.new_terminal"), on_click=lambda: self.new_terminal("bottom")) \
                    .mark("dock-new-terminal")
                ui.separator()
                for spec in agents.AGENTS.values():
                    ui.menu_item(spec.name, on_click=lambda agent_id=spec.id: self.new_agent(agent_id)) \
                        .mark(f"dock-agent dock-agent:{spec.id}")
                    if spec.all_permissions:
                        ui.menu_item(t("agent.all_permissions_title", name=spec.name),
                                     on_click=lambda agent_id=spec.id: self.new_agent(agent_id, all_permissions=True)) \
                            .mark(f"dock-agent-all:{spec.id}")
        self._max_btn = (theme.attrs(ui.button(icon="open_in_full", color=None, on_click=self._toggle_max)
                                     .classes("aw-btn aw-btn--icon").props("flat"),
                                     {"aria-label": t("window.maximize")}).mark("dock-maximize"))
        with self._max_btn:
            self._max_tip = ui.tooltip(t("window.maximize"))
        (theme.attrs(ui.button(icon="expand_more", color=None, on_click=lambda: self.layout.toggle("bottom"))
                     .classes("aw-btn aw-btn--icon").props("flat"), {"aria-label": t("chrome.hide_panel_aria")})
         .mark("dock-hide").tooltip(t("terminal.dock.hide_tip")))

    def _toggle_max(self) -> None:
        self.layout.set_bottom_max(not self.layout.bottom_max)
        self.sync()
        self._fit_all()

    def sync(self) -> None:
        """The Maximize/Restore button by the layout's actual state; re-measures when visibility or maximizing
        changes."""
        maxed = self.layout.bottom_max
        if self._max_btn is not None and self._max_tip is not None:
            label = t("window.restore") if maxed else t("window.maximize")
            theme.attrs(self._max_btn, {"aria-label": label})
            self._max_btn.props(f"icon={'close_fullscreen' if maxed else 'open_in_full'}")      # sends the update
            self._max_tip.set_text(label)
        # also a Git → Terminal switch: a hidden xterm had zero size and must be measured again
        state = (maxed, self.layout.bottom_shown("terminal"))
        if state != self._chrome:
            self._chrome = state
            self._fit_all()
            self.mark_seen()

    # --- tabs -------------------------------------------------------------------------------------------------------
    def _host(self, place: str, group: str | None = None) -> tuple[ui.tabs, ui.tab_panels]:
        return (self.bottom_tabs, self.bottom_panels) if place == "bottom" else self.centre.host(group)

    def keys(self, place: Place) -> list[str]:
        return [k for k, item in self.items.items() if item.place == place]

    def centre_items(self) -> dict[str, TerminalTab | AgentTab]:
        return {k: item for k, item in self.items.items() if item.place == "center"}

    def _show(self, place: str, key: str, *, reveal: bool = True) -> None:
        if place == "bottom":
            if reveal:
                self.layout.show_bottom("terminal")
            self.bottom_tabs.set_value(key)
        else:
            if reveal and self.layout.bottom_max:
                self.layout.set_bottom_max(False)
            self.centre.activate(key)
        self._focus_key(key)

    def show_session(self, session_id: str) -> bool:
        """Shows a session's tab (bottom or in the centre); False = the session is not in this dock."""
        key = f"s:{session_id}"
        item = self.items.get(key)
        if item is None:
            return False
        self._show(item.place, key)
        return True

    def focus_session(self, session_id: str) -> None:
        """The session tab's terminal gets focus (only on a connected page, `_focus_key`)."""
        self._focus_key(f"s:{session_id}")

    def _add_session(self, session: Session, place: str, *, activate: bool = True, reveal: bool = True,
                     group: str | None = None) -> TerminalTab:
        tabs, panels = self._host(place, group)
        item = TerminalTab(session, self.ctx.name, tabs, panels, self._close_item, self.dark,
                           on_rename=self._rename_item, on_move=self._move_item, place=place,
                           task=self._task_row(session.task_id))
        item.set_place(place)
        session.place = place
        self.items[item.key] = item
        if place == "bottom":              # fixed "Messages", "Git operations", "Processes" stay last
            fixed = len(FIXED_BOTTOM)
            item.tab.move(tabs, target_index=max(len(tabs.default_slot.children) - 1 - fixed, 0))
        else:
            self.centre.register(item.key, group)
        if activate:
            self._show(place, item.key, reveal=reveal)
        self.on_change()
        self._refresh_processes()
        return item

    def _started(self, session: Session, place: str, group: str | None = None) -> None:
        """The tab of a just-started session in the project's **active** dock: after a window refresh during the start
        this is the new page's dock (the old one lives until `reconnect_timeout`). Without it the next page build shows
        it (`adopt_live`)."""
        dock = ACTIVE.get(self.ctx.id)
        if dock is None:
            return
        key = f"s:{session.id}"
        if key in dock.items:               # the new page already adopted it while building
            dock._show(dock.items[key].place, key)
            return
        dock._add_session(session, place, group=group if dock is self else None)

    def _remove(self, item: TerminalTab | AgentTab) -> None:
        """Removes the tab and the panel; does NOT end the session."""
        self.items.pop(item.key, None)
        if isinstance(item, TerminalTab):
            item.view.dispose()
        if item.place == "bottom":
            self.bottom_tabs.remove(item.tab)
            self.bottom_panels.remove(item.panel)
            if self.bottom_tabs.value == item.key:
                rest = self.keys("bottom")
                self.bottom_tabs.set_value(rest[-1] if rest else MESSAGES_KEY)
        else:
            self.centre.discard(item.key, item.tab, item.panel)

    def adopt_live(self) -> None:
        """On page build: the project's live sessions in the place they were (one view per session)."""
        sessions = [s for s in term_manager.get().for_project(self.ctx.id) if f"s:{s.id}" not in self.items]
        last_centre = next((s for s in reversed(sessions) if s.place != "bottom"), None)
        # bottom also the last session (not "Messages"): back in the project the terminal is visible and drawn at once
        last_bottom = next((s for s in reversed(sessions) if s.place == "bottom"), None)
        for s in sessions:
            place = s.place if s.place in ("center", "bottom") else "center"
            # restored centre layout: the session goes to its group; active tabs and group stay as restored
            home = self.centre.tree.group_of(f"s:{s.id}") if place == "center" else None
            self._add_session(s, place, reveal=False, group=home.id if home is not None else None,
                              activate=home is None and s is (last_centre if place == "center" else last_bottom))

    # --- new sessions -----------------------------------------------------------------------------------------------
    async def new_terminal(self, place: Place | None = None, cwd: str | None = None,
                           group: str | None = None, *, title: str | None = None,
                           task_id: int | None = None) -> Session | None:
        """New terminal. `cwd` (absolute path of a folder in the project or of task `task_id`'s folder) takes precedence
        over the "terminal.folder" setting; `group`: centre group ("+" in the group), otherwise the active one; `title`
        None = "Terminal N"."""
        place = place or ("bottom" if self.layout.bottom_shown("terminal") else "center")
        ctx = self.ctx
        try:
            if cwd is None:
                cwd, home = await run.io_bound(term_manager.default_cwd, str(ctx.root), ctx.env, ctx.id)
            else:
                home = False
            shell = str(settings.get("terminal.shell", project_id=ctx.id))
            launch = await run.io_bound(lambda: term_manager.shell_launch(ctx.env, cwd, shell=shell, home=home))
        except term_manager.ShellMissing as exc:
            toast.notify(str(exc), type="warning")
            return None
        session = await run.io_bound(lambda: term_manager.get().start(
            ctx.id, "terminal", title, ctx.env.label, cwd, launch, shell_label=shell_label(shell), place=place,
            wait_for_size=term_manager.START_WAIT_S, task_id=task_id))
        self._started(session, place, self._live_group(group))
        return session

    def _live_group(self, group: str | None) -> str | None:
        """The centre group after the session starts: None if it disappeared during the start (the session goes to the
        active one)."""
        return group if group in {g.id for g in self.centre.tree.groups()} else None

    async def new_agent(self, agent_id: str, place: Place = "bottom", group: str | None = None, *,
                        cwd: str | None = None, title: str | None = None,
                        task_id: int | None = None, resume: bool = False,
                        all_permissions: bool = False) -> Session | None:
        """An agent from the "+" menu (dock: bottom; centre groups: `place="center"`, `group`): an interactive session
        at once, without an initial task (like "Run agent" with an empty instruction). The user picks the place by the
        "+" they click — the "Agent terminal opens" setting applies only to "New task". `group` applies only in the
        centre; after a window refresh during the start the session goes to the new page's active group. None = no agent
        (a warning with install instructions). `cwd`/`title`/`task_id`/`resume`: a parallel task's session
        (`open_task`). `all_permissions`: the menu item "all permissions" (the agent never asks)."""
        spec = agents.AGENTS[agent_id]
        try:
            session = await run.io_bound(lambda: start_agent_session(self.ctx, agent_id, place, cwd, title=title,
                                                                     task_id=task_id, resume=resume,
                                                                     all_permissions=all_permissions))
        except agents.AgentMissing as exc:
            toast.notify(str(exc), type="warning")
            return None
        except (OSError, ValueError) as exc:     # e.g. a project folder the environment cannot map: not silently
            toast.notify(t("terminal.agent_start_failed", name=spec.name, error=exc), type="negative")
            return None
        self._started(session, place, self._live_group(group))
        return session

    # --- parallel tasks ---------------------------------------------------------------------------------------------
    def _task_row(self, task_id: int | None) -> ParallelTask | None:
        if task_id is None:
            return None
        if task_id not in self._tasks:
            self._tasks[task_id] = tasks.get_task(task_id)
        return self._tasks[task_id]

    def reload_tasks(self) -> None:
        """Task records changed (branch renamed): task tab descriptions again from the database."""
        self._tasks.clear()
        for it in self.items.values():
            if isinstance(it, TerminalTab) and it.session.task_id is not None:
                it.task = self._task_row(it.session.task_id)
                it.refresh()

    async def _tasks_changed(self) -> None:
        result = self.on_tasks()
        if inspect.isawaitable(result):
            await result

    def _task_items(self, task_id: int) -> list[TerminalTab]:
        return [it for it in self.items.values() if isinstance(it, TerminalTab) and it.session.task_id == task_id]

    async def open_task(self, task_id: int, group: str | None = None, *, resume: bool = False) -> Session | None:
        """A parallel task's tab: an open one is selected, otherwise the task's agent starts in the task folder (missing
        → a warning and a terminal) or a terminal. `resume`: the agent continues the last chat in the folder (opening an
        existing task; not right after creating it). The folder is gone → a "Forget task" offer."""
        open_items = self._task_items(task_id)
        if open_items:
            self._show(open_items[0].place, open_items[0].key)
            return open_items[0].session
        if task_id in self._opening:
            return None
        self._opening.add(task_id)
        try:
            return await self._open_task(task_id, group, resume)
        finally:
            self._opening.discard(task_id)

    async def _open_task(self, task_id: int, group: str | None, resume: bool) -> Session | None:
        task = await run.io_bound(tasks.get_task, task_id)
        if task is None:
            toast.notify(t("task.gone"), type="warning")
            await self._tasks_changed()
            return None
        self._tasks[task_id] = task
        root = Path(task.folder)
        if not await run.io_bound(root.is_dir):
            if await task_dialog.forget_missing(task, root):
                self._tasks.pop(task_id, None)
                await self._tasks_changed()
            return None
        cwd = tasks.task_cwd(self.ctx, task)
        if cwd != root and not await run.io_bound(cwd.is_dir):
            # the project is a repository subfolder that the task folder lacks (deleted or the base does not have it)
            toast.notify(t("terminal.task.no_subfolder", folder=cwd.relative_to(root)), type="warning")
            cwd = root
        session = None
        if task.agent_id in agents.AGENTS:
            session = await self.new_agent(task.agent_id, "center", group, cwd=str(cwd), title=task.branch,
                                           task_id=task.id, resume=resume)
        if session is None:
            session = await self.new_terminal("center", str(cwd), group, title=task.branch, task_id=task.id)
        return session

    async def close_task(self, task_id: int) -> bool:
        """The "Close task" dialog for ALL of a task's tabs (centre and bottom; "Finish task"): "Clean up" must end
        every session in the task folder. True = tabs closed; False = cancel, the task or its state cannot be read, or
        one of the tabs is already closing."""
        items = self._task_items(task_id)
        keys = {it.key for it in items}
        if keys & self._closing:
            toast.notify(t("terminal.task.close_open"), type="info")
            return False
        self._closing |= keys
        try:
            # unreadable state: no dialog, tabs stay (the plain close applies only to ✕ on a tab)
            return await self._close_task_items(task_id, items, failed="task.state_failed_tabs") is True
        finally:
            self._closing -= keys

    async def _close_task_item(self, item: TerminalTab) -> bool | None:
        """✕ on a task's last tab: the "Close task" dialog (instead of the running-session confirmation)."""
        return await self._close_task_items(item.session.task_id, [item])

    async def _close_task_items(self, task_id: int, items: list[TerminalTab], *,
                                failed: str = "task.state_failed_tab") -> bool | None:
        """The "Close task" dialog for the task's tabs `items`. None = close like any tab (the task is gone or its state
        cannot be read); False = cancel; True = closed (and, by choice, the task cleaned up). "Clean up"/"Delete" also
        close the task's tabs opened during the dialog (Windows does not delete a live process's current folder); "Close
        tab only" only the tabs the dialog listed."""
        running = [it.session.title for it in items if it.session.active]
        choice, task = await task_dialog.ask_close(task_id, running, failed=failed, tabs=len(items))
        alive = [it for it in items if self.items.get(it.key) is it]
        if self._disposed or (items and not alive):
            return True                                     # closed otherwise during the dialog (e.g. project closed)
        if choice == "plain":
            return None
        if choice is None or task is None:
            return False
        removing = choice in ("clean_up", "delete")
        targets = alive + [it for it in self._task_items(task_id) if it not in alive] if removing else alive
        for it in targets:
            self._remove(it)
            term_manager.get().forget(it.session.id)       # ends the process
        self.on_change()
        self._refresh_processes()
        ended = [it.session for it in items] + [it.session for it in targets if it not in items]
        if removing and await task_dialog.remove_after_close(task, ended, force=choice == "delete"):
            self._tasks.pop(task.id, None)
            await self._tasks_changed()
        return True

    def open_launch(self, launch: term_manager.Launch, title: str) -> Session:
        """A terminal for an action the user started (e.g. signing in to GitHub); runs in the bottom panel."""
        cwd, _home = term_manager.default_cwd(str(self.ctx.root), self.ctx.env, self.ctx.id)
        session = term_manager.get().start(self.ctx.id, "terminal", title, self.ctx.env.label, cwd, launch,
                                           shell_label="Terminal", place="bottom",
                                           wait_for_size=term_manager.START_WAIT_S)
        self._add_session(session, "bottom")
        return session

    def new_task(self, group: str | None = None) -> None:
        self._agent_n += 1
        tabs, panels = self.centre.host(group)
        item = AgentTab(self.ctx, self._agent_n, tabs, panels, self._close_item, self.dark, self._agent_started)
        item.set_place("center")
        self.items[item.key] = item
        self.centre.register(item.key, group)
        self._show("center", item.key)
        self.on_change()

    def _agent_started(self, form: AgentTab, session: Session) -> None:
        """The "New task" form replaces the session's tab (takes its name from the session); the session stays alive."""
        place = "bottom" if settings.get("agent.terminal_on_start") == "bottom" else "center"
        home = self.centre.tree.group_of(form.key) if form.key in self.items else None
        session.place = place
        if place == "center" and home is not None:
            # first the session into the form's group, then the form out: a group where the form was alone stays
            self._add_session(session, place, group=home.id)
            self._remove(form)
            self.on_change()
            return
        if form.key in self.items:
            self._remove(form)
        self._add_session(session, place)

    # --- move, rename, close ----------------------------------------------------------------------------------------
    def move(self, session_id: str, to: Place) -> None:
        """Same session, same process: the view is replaced, the output is replayed from the buffer."""
        item = self.items.get(f"s:{session_id}")
        if not isinstance(item, TerminalTab) or item.place == to:
            return
        session = item.session
        self._remove(item)
        self._add_session(session, to)

    def menu_extra(self, key: str) -> bool:
        """Session items in a centre tab's menu (like the tab menu in the bottom panel)."""
        item = self.items.get(key)
        if not isinstance(item, TerminalTab):
            return False
        ui.menu_item(t("common.rename"), on_click=lambda: self._rename_item(item)).mark(f"tab-rename:{key}")
        ui.menu_item(t("terminal.tab.move_bottom"), on_click=lambda: self._move_item(item)) \
            .mark(f"tab-to-bottom:{key}")
        if item.session.task_id is not None:
            ui.menu_item(t("terminal.tab.task_terminal"),
                         on_click=lambda: self.new_terminal(cwd=item.session.cwd, task_id=item.session.task_id)) \
                .mark(f"tab-task-terminal:{key}")
            if self.on_finish is not None:
                finish, task_id = self.on_finish, item.session.task_id
                ui.menu_item(t("terminal.tab.finish_task"), on_click=lambda: finish(task_id)) \
                    .mark(f"tab-finish-task:{key}")
        return True

    def _move_item(self, item: TerminalTab) -> None:
        self.move(item.session.id, "center" if item.place == "bottom" else "bottom")

    async def rename(self, session_id: str) -> None:
        session = term_manager.get().get_session(session_id)
        item = self.items.get(f"s:{session_id}")
        if session is None or not isinstance(item, TerminalTab):
            return
        new = await dialogs.rename_session(session.title)
        if new is None:
            return
        term_manager.get().rename(session_id, new)
        item.refresh()
        self._refresh_processes()

    async def _rename_item(self, item: TerminalTab) -> None:
        await self.rename(item.session.id)

    async def close(self, key: str) -> bool:
        """Closes a tab. An active session that is an agent's or that the user typed into: a confirmation (setting
        `terminal.on_close`); an ended one or an untouched terminal: no question.
        False = the user cancelled."""
        item = self.items.get(key)
        if item is None:
            return True
        if key in self._closing:
            return False                                    # closing the same tab is already in progress (dialog open)
        self._closing.add(key)
        try:
            return await self._close(item)
        finally:
            self._closing.discard(key)

    async def _close(self, item: TerminalTab | AgentTab) -> bool:
        if isinstance(item, TerminalTab) and item.session.task_id is not None \
                and self._task_items(item.session.task_id) == [item]:
            closed = await self._close_task_item(item)
            if closed is not None:
                return closed
        session = item.active_session
        # a terminal the user has not typed anything into has no work that closing would interrupt — no question
        used = session is not None and (session.kind == "agent" or session.touched)
        ask = used and settings.get("terminal.on_close") == "ask"
        if ask and not await dialogs.confirm_close_session(session.title, session.env_label):
            return False
        self._remove(item)
        if isinstance(item, TerminalTab):
            term_manager.get().forget(item.session.id)          # ends the process if it still runs
        self.on_change()
        self._refresh_processes()
        return True

    async def _close_item(self, item: TerminalTab | AgentTab) -> None:
        await self.close(item.key)

    def cycle(self, step: int = 1) -> None:
        """Ctrl+Tab: the next tab in the bottom panel (if visible and it has sessions), otherwise in the centre's active
        group."""
        bottom = self.keys("bottom")
        if not (self.layout.bottom_shown("terminal") and bottom):
            self.centre.cycle(step, self.centre_keys())
            return
        keys = [*bottom, *FIXED_BOTTOM]
        current = self.bottom_tabs.value
        index = keys.index(current) if current in keys else -step
        self.bottom_tabs.set_value(keys[(index + step) % len(keys)])

    # --- font size and measuring ------------------------------------------------------------------------------------
    def set_font_size(self, px: int) -> None:
        for item in self.items.values():
            if isinstance(item, TerminalTab):
                item.view.set_font_size(px)

    def _on_setting(self, key: str = "", **_: object) -> None:
        if self._disposed:
            return
        if key == "terminal.font_size":
            self.set_font_size(int(settings.get(key)))

    def _fit_key(self, key: str | None) -> None:
        item = self.items.get(key or "")
        if isinstance(item, TerminalTab):
            item.view.fit()

    def _focus_key(self, key: str | None) -> None:
        """The terminal of the opened or selected session tab gets keyboard focus (typing without a click). Not while
        the page is building or disconnected: focus stays where the user left it."""
        if self._disposed or not self._connected:
            return
        item = self.items.get(key or "")
        if isinstance(item, TerminalTab):
            item.view.focus()

    def centre_changed(self) -> None:
        """A change in the centre (CentreTabs.groups_changed): focus only when another tab is active — not on a splitter
        ratio or refresh, when the user may be typing elsewhere."""
        key = self.centre.active_key()
        if key != self._centre_key:
            self._centre_key = key
            self._focus_key(key)

    def fit_centre(self) -> None:
        """The centre's visible terminals (each group's active tab) after a layout change or a switch."""
        for g in self.centre.tree.groups():
            self._fit_key(g.active)

    def remount(self, key: str) -> None:
        """The tab's elements moved to another group (the browser draws them anew): the terminal gets a new view that
        replays the session's output. Same session, same process, one `ui.xterm`."""
        item = self.items.get(key)
        if isinstance(item, TerminalTab):
            item.remount(self.dark)

    def _fit_all(self) -> None:
        for item in self.items.values():
            if isinstance(item, TerminalTab):
                item.view.fit()

    # --- state and processes ----------------------------------------------------------------------------------------
    def process_rows(self) -> list[ProcessRow]:
        rows = []
        for s in term_manager.get().for_project(self.ctx.id):
            shell_text = f"{s.shell_label} · {s.env_label}" if s.shell_label else s.env_label
            place = t("terminal.place.center") if s.place == "center" else t("terminal.place.bottom")
            rows.append(ProcessRow(s.title, s.kind, shell_text, s.pid, status_text(s), s.id,
                                   f"{s.size[0]}×{s.size[1]}" if s.size else "—", place))
        return rows

    def _on_state(self, session_id: str = "", **_: object) -> None:
        if self._disposed:
            return
        item = self.items.get(f"s:{session_id}")
        with contextlib.suppress(RuntimeError, KeyError):       # the page was closed
            if isinstance(item, TerminalTab):
                if item.session.agent_state == "finished":
                    self.mark_seen()                            # the user sees the tab: "finished" is not shown
                item.refresh()
            self._refresh_processes()

    # --- "finished" mark: seen when the tab is visible in the foreground window ---------------------------------------
    def visible_keys(self) -> set[str]:
        """Tabs the user sees: the active one in each centre group (if the bottom panel is not maximized) and the
        selected one at the bottom, when the terminal panel is shown."""
        keys: set[str] = set()
        if not self.layout.bottom_max:
            keys.update(g.active for g in self.centre.tree.groups() if g.active)
        if self.layout.bottom_shown("terminal") and isinstance(self.bottom_tabs.value, str):
            keys.add(self.bottom_tabs.value)
        return keys

    def set_window_active(self, active: bool) -> None:
        self._window_active = active
        self.mark_seen()

    def set_connected(self, connected: bool) -> None:
        """A disconnected page is not in front of the user: its "visible" tabs must not clear "finished"."""
        self._connected = connected
        self.mark_seen()

    def seen_keys(self) -> set[str]:
        """Visible tabs when the user really sees them (page connected, window in the foreground); otherwise empty."""
        if self._disposed or not self._connected or not self._window_active:
            return set()
        return self.visible_keys()

    def mark_seen(self) -> None:
        """"Finished" on visible tabs becomes seen (only when the page is connected and the window is in the
        foreground)."""
        for key in self.seen_keys():
            item = self.items.get(key)
            if isinstance(item, TerminalTab):
                item.session.mark_seen()

    def _refresh_processes(self) -> None:
        with contextlib.suppress(RuntimeError, KeyError):
            self._processes_view.refresh()

    @ui.refreshable_method
    def _processes_view(self) -> None:
        rows = self.process_rows()
        if not rows:
            ui.label(t("terminal.dock.no_sessions")).classes("aw-note")
            return
        with ui.row().classes("aw-row w-full no-wrap gap-3 font-semibold"):
            for key, width in (("name", "w-40"), ("state", "w-56"), ("pid", "w-20"), ("shell", "w-44"),
                               ("size", "w-20"), ("place", "w-20"), ("id", "")):
                ui.label(t(f"terminal.dock.col.{key}")).classes(f"aw-note {width}")
        for r in rows:
            with ui.row().classes("aw-row w-full no-wrap gap-3 items-center"):
                ui.label(r.name).classes("aw-name w-40")
                ui.label(r.state).classes("aw-name w-56")
                ui.label(str(r.pid) if r.pid is not None else "—").classes("aw-mono w-20")
                ui.label(r.shell).classes("aw-name w-44")
                ui.label(r.size).classes("aw-mono w-20")
                ui.label(r.place).classes("w-20")
                ui.label(r.session_id).classes("aw-mono aw-name")

    def set_dark(self, dark: bool) -> None:
        """Theme switch: open terminals get the theme's new palette and font at once (xterm in the browser), new views
        when built."""
        self.dark = dark
        for item in self.items.values():
            if isinstance(item, AgentTab):
                item.dark = dark
        palette = json.dumps(theme.terminal_theme(dark))
        font = json.dumps(theme.code_font())
        with contextlib.suppress(Exception):        # the client is already removed
            ui.run_javascript(f"window.awTerm && (window.awTerm.setThemeAll({palette}), "
                              f"window.awTerm.setFontAll({font}))")

    def dispose(self) -> None:
        self._disposed = True
        if ACTIVE.get(self.ctx.id) is self:
            del ACTIVE[self.ctx.id]
        for unsub in self._unsubscribers:
            unsub()

