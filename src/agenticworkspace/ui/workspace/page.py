"""Building the main window `/work`: the elements, the state and everything that reacts to them."""
from __future__ import annotations

import logging

from nicegui import Client, run, ui

from agenticworkspace.chat import session as chats
from agenticworkspace.i18n import t
from agenticworkspace.projects import service, tasks
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.ui.components import dialogs, theme, toast
from agenticworkspace.ui.components.chat_tab import tab_key as chat_key
from agenticworkspace.ui.components.file_tree import FileTree, TreeHost
from agenticworkspace.ui.components.group_tree import GroupTree
from agenticworkspace.ui.components.layout import PanelLayout
from agenticworkspace.ui.components.search_everywhere import SearchEverywhere
from agenticworkspace.ui.components.terminal_dock import TerminalDock

from . import appearance, memory, projects
from .appearance import Appearance
from .branch_ops import BranchOps
from .centre import CentreTabs
from .chrome import Chrome
from .conflicts import Conflicts
from .git_actions import GitActions
from .git_status import GitStatus
from .keys import Keys
from .lifecycle import Lifecycle
from .parallel import ParallelTasks
from .projects import ProjectTabs
from .state import WorkspaceState

_log = logging.getLogger("agenticworkspace.workspace")


class Workspace:
    """Assembler of a project's main window: state, layout, dock, tree and the controllers, called through `ws`."""

    client: Client
    ctx: service.ProjectContext
    state: WorkspaceState
    layout: PanelLayout
    dark_mode: ui.dark_mode
    draft: tuple[str, str]
    centre_tree: GroupTree | None
    dock: TerminalDock | None
    tree: FileTree
    search: SearchEverywhere
    chrome: Chrome
    appearance: Appearance
    projects: ProjectTabs
    centre: CentreTabs
    parallel: ParallelTasks
    conflicts: Conflicts
    git_status: GitStatus
    actions: GitActions
    branches: BranchOps
    keys: Keys
    life: Lifecycle

    def __init__(self, client: Client, ctx: service.ProjectContext) -> None:
        self.client = client
        self.ctx = ctx
        self.dock = None                                # the session dock is created after the panels are built
        self.chrome = Chrome(self)
        self.appearance = Appearance(self)
        self.projects = ProjectTabs(self)
        self.centre = CentreTabs(self)
        self.parallel = ParallelTasks(self)
        self.conflicts = Conflicts(self)
        self.git_status = GitStatus(self)
        self.actions = GitActions(self)
        self.branches = BranchOps(self)
        self.keys = Keys(self)
        self.life = Lifecycle(self)

    async def build(self) -> None:
        """Build the page in first-render order (ARCHITECTURE §18.4): data, frame, dock, tree, then `await`."""
        self.dark_mode = theme.apply_theme()
        theme.hold_splash()                             # the splash image stays until the screen is fully built
        ui.query("body").classes(add="aw-fixed")
        ui.query(".nicegui-content").classes("aw-win gap-0 p-0")
        dark = await appearance.is_dark(self.client)
        opened, recent, self.draft = await run.io_bound(projects.enter_project, self.ctx.id)
        # the project's parallel tasks
        self.parallel.rows = await run.io_bound(tasks.tasks_of, self.ctx.id) if self.ctx.is_git else []

        branch = await run.io_bound(service.current_branch, self.ctx)
        self.state = WorkspaceState(branch=branch or "", open_projects=list(opened), recent=list(recent), dark=dark,
                                    cm_theme=theme.editor_theme(dark))

        # the project's chats from the database (after an app restart); live ones in memory stay as they are
        await run.io_bound(chats.get().restore, self.ctx.id)
        # centre layout from the last visit: files that still exist, live sessions in the centre and chats stay;
        # diffs and "New task" forms are not restored, a group without tabs is not created
        restore_files = await run.io_bound(memory.existing_files, self.ctx,
                                           list(memory.OPEN_FILES.get(self.ctx.id, ())))
        keep = set(restore_files) | {f"s:{s.id}" for s in term_manager.get().for_project(self.ctx.id)
                                     if s.place != "bottom"}
        keep |= {chat_key(c.id) for c in chats.get().for_project(self.ctx.id)}
        saved_layout = memory.LAYOUT.get(self.ctx.id)
        self.centre_tree = (GroupTree.from_snapshot(saved_layout, keep.__contains__) if saved_layout is not None
                            else None)

        # closing the app (× on the window) also asks about this window's unsaved files
        dialogs.UNSAVED[self.client.id] = lambda: [e.rel for e in self.centre.editors.values() if e.dirty]
        self.conflicts.seen = memory.CONFLICT_SEEN.setdefault(self.ctx.id, {"notified": None, "done": False})
        self.layout = PanelLayout(on_change=lambda: self.chrome.update_chrome())

        self.chrome.build()

        # --- terminals and the agent (TerminalDock) ---
        self.dock = TerminalDock(self.ctx, self.layout, self.chrome.groups, (self.chrome.btabs, self.chrome.bpanels),
                                 dark, self.centre.update_status,
                                 centre_keys=lambda: list(self.centre.tabs_all()),
                                 on_tasks=lambda: self.parallel.tasks_changed(),
                                 on_finish=lambda task_id: self.actions.branch_action("finish_task", str(task_id)))
        with self.chrome.dock_actions:
            self.dock.build_actions()
        self.dock.adopt_live()
        self.centre.adopt_chats()

        with self.chrome.views["project"]:
            self.tree = FileTree(self.ctx, self.centre.open_file, on_terminal=self.centre.terminal_here,
                                 host=TreeHost(self.centre.tree_moved, self.centre.tree_deleted,
                                               self.centre.tree_dirty, self.centre.tree_reload,
                                               self.git_status.refresh_changes, self.centre.open_preview))
        self.search = SearchEverywhere(self.ctx, self.centre.open_found)
        # The final layout BEFORE the first `await` after building the elements: a live session's timer (TerminalView)
        # or the "system" theme (`appearance.is_dark`) calls `client.connected()`, and NiceGUI then sends the page with
        # the elements as they are — otherwise the window briefly shows all left-panel views, both bottom views and
        # unfolded panels, then jumps.
        for k, el in self.chrome.views.items():
            el.set_visibility(k == self.state.view)
        self.layout.attach(left=self.chrome.outer, right=self.chrome.inner, bottom=self.chrome.vsplit)
        self.state.counts = {p.id: len(self.projects.running(p.id)) for p in self.state.open_projects}
        self.projects.render_ptabs()
        self.appearance.update_theme_button()
        self.chrome.update_chrome()
        self.centre.update_status()
        await self.tree.load()

        self.life.start()
        # sessions may have changed during the build (before the subscription): counters, agent and task marks
        self.life.on_session_state()
        # files open at the last visit of the project; if the restore is interrupted (page closed mid-loop), the whole
        # previous list stays saved, not just the part opened so far
        self.state.restoring = True
        for rel in restore_files:                       # ones deleted meanwhile are skipped (as in the layout)
            await self.centre.open_file(rel)
        self.state.restoring = False
        memory.OPEN_FILES[self.ctx.id] = list(self.centre.editors)
        focus = memory.FOCUS_SESSION.pop(self.ctx.id, None)
        # a click on this project's session in the "Projects" view elsewhere
        shown = focus is not None and self.show_session(focus)
        if focus is not None and not shown:
            toast.notify(t("workspace.projects.session_gone"))
        if not self.state.offline:
            self.dock.set_connected(True)       # the layout is final: "done" only on tabs that are actually visible
            if focus is not None and shown:     # the terminal gets the focus only on a connected page (`_focus_key`)
                self.focus_session(focus)

    def show_session(self, session_id: str) -> bool:
        """Show a project session: a chat in the centre or a terminal/agent tab; False = no such session (ended
        meanwhile)."""
        chat = next((c for c in chats.get().for_project(self.ctx.id) if c.id == session_id), None)
        if chat is not None:
            if self.layout.bottom_max:                  # a maximised bottom panel would cover the chat in the centre
                self.layout.set_bottom_max(False)
            self.centre.open_chat(chat).focus_input()
            return True
        return self.dock.show_session(session_id)

    def focus_session(self, session_id: str) -> None:
        """Keyboard focus into the shown session: the chat input or the terminal."""
        tab = self.centre.chats.get(chat_key(session_id))
        if tab is not None:
            tab.focus_input()
        else:
            self.dock.focus_session(session_id)

    def request_sync(self) -> None:
        """Refresh the tree, Git and editors on the next tick (Merge Tool after a saved result)."""
        self.state.sync_due = True
