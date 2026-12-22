"""Life of the `/work` page: refreshing, events, losing and regaining the connection, cleanup."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from nicegui import background_tasks, helpers, ui

from agenticworkspace import events, launch
from agenticworkspace.chat import session as chats
from agenticworkspace.projects.watcher import ProjectWatcher
from agenticworkspace.ui.components import dialogs

from . import attention, git_actions

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")

TICK_S = 0.5          # how often the screen checks whether a refresh is needed
FALLBACK_S = 5.0      # fallback refresh when there are no events


class Lifecycle:
    """Page life: refreshing on ticks and events, losing and regaining the connection, cleanup."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.unsubscribers: list[Callable[[], None]] = []
        self.watcher: ProjectWatcher | None = None

    def start(self) -> None:
        """The timer, event subscriptions, the file watcher, connection and window handlers (after the first render)."""
        ui.timer(TICK_S, self.tick)
        events.set_loop(asyncio.get_running_loop())
        self.unsubscribers = [events.subscribe("message", self.ws.chrome.log_message),
                              events.subscribe("project.files_changed", self.on_files_changed),
                              events.subscribe("git.changed", self.on_git_changed),
                              events.subscribe("session.state", self.on_session_state),
                              events.subscribe("chat.history", self.on_history),
                              events.subscribe("agent.attention", self.on_attention),
                              events.subscribe(launch.OPEN_REQUEST, self.on_open_request)]
        attention.claim(self.ws.client.id)
        if self.ws.state.view == "history":
            asyncio.ensure_future(self.ws.chrome.history_panel.refresh())
        if not helpers.is_user_simulation():
            self.watcher = ProjectWatcher(self.ws.ctx)
            self.watcher.start()

        self.ws.client.on_disconnect(self.on_disconnect)
        self.ws.client.on_connect(self.on_connect)
        self.ws.client.on_delete(self.teardown)
        ui.on("aw_width", self.ws.chrome.on_width)
        ui.on("aw_search_everywhere", self.ws.keys.search_everywhere)        # Shift twice (assets/windows.js)
        # the window is in front (windows.js)
        ui.on("aw_window_active", lambda e: self.ws.dock.set_window_active(e.args is not False))
        ui.on("aw_notice_click", self.on_notice_click)               # a click on a Windows notification (windows.js)
        ui.keyboard(on_key=self.ws.keys.on_key, ignore=["input", "select", "textarea"])
        ui.run_javascript("window.awLayout && window.awLayout.watchWidth()")

    async def sync(self) -> None:
        if self.ws.state.syncing:
            return
        self.ws.state.syncing = True
        self.ws.state.sync_due = False
        self.ws.state.last_sync = time.monotonic()
        try:
            await self.ws.tree.refresh()
            await self.ws.git_status.refresh_changes()
            for editor in list(self.ws.centre.editors.values()):
                await editor.check_external()
            item = self.ws.conflicts.active_merge()
            if item is not None:
                await item.check_external()
        finally:
            self.ws.state.syncing = False

    async def tick(self) -> None:
        if self.ws.state.offline:      # offline: nowhere to draw; on return `on_connect` starts a sync
            return
        await self.ws.layout.flush_sizes()
        if self.ws.state.sync_due or time.monotonic() - self.ws.state.last_sync >= FALLBACK_S:
            await self.sync()

    def on_files_changed(self, project_id: int, paths=None) -> None:
        if project_id == self.ws.ctx.id:
            self.ws.state.sync_due = True
            self.ws.centre.files_changed(paths)

    def on_git_changed(self, project_id: int, **_kw) -> None:
        if project_id == self.ws.ctx.id:
            self.ws.state.sync_due = True

    def on_history(self, project_id: int, **_kw) -> None:
        """A new entry in the history: an open "Input history" view of this project refreshes."""
        if project_id == self.ws.ctx.id and self.ws.state.view == "history":
            asyncio.ensure_future(self.ws.chrome.history_panel.refresh())

    def on_session_state(self, **_kw) -> None:
        with contextlib.suppress(RuntimeError):     # the client was closed, the subscription is not cancelled yet
            self.ws.chrome.term_dot.set_visibility(bool(self.ws.projects.running(self.ws.ctx.id)))
            self.ws.centre.chats_changed()          # "done" on a visible chat is not shown; the status bar
            counts = {p.id: len(self.ws.projects.running(p.id)) for p in self.ws.state.open_projects}
            if counts != self.ws.state.counts:      # dot/count of running sessions on the project tabs
                self.ws.state.counts = counts
                self.ws.projects.render_ptabs()
            # sessions and badges of the "Projects" view (a running session, "waiting for you")
            projects_view = self.ws.state.view == "projects"
            if projects_view and self.ws.projects.view_sig() != self.ws.state.shown_view:
                asyncio.ensure_future(self.ws.projects.render_projects_view())
            # the "waiting/done" mark: compared with what is drawn (the state may change while the page is being built)
            if self.ws.projects.agent_states() != self.ws.state.shown_agents:
                self.ws.projects.render_ptabs()
            if self.ws.parallel.task_states() != self.ws.state.shown_tasks:
                self.ws.chrome.groups.refresh_parallel()

    def on_attention(self, project_id: int, session_id: str, kind: str, title: str, detail: str = "",
                     **_kw) -> None:
        """An agent is waiting for you: a Windows notification. The server always sends it — only the window knows
        whether it is in front (the `aw_window_active` event does not arrive without our own title bar)."""
        if self.ws.state.offline or self.ws.state.torn or not attention.owns(self.ws.client.id):
            return
        project = next((p.name for p in self.ws.state.open_projects if p.id == project_id), "")
        chat = chats.get().get_chat(session_id) is not None
        payload = attention.notice(kind, title, detail, project, chat=chat, key=f"{project_id}:{session_id}")
        with contextlib.suppress(RuntimeError):     # the client was closed, the subscription is not cancelled yet
            attention.show(self.ws.client, payload)

    def on_open_request(self, project_id: int, **_kw) -> None:
        """A second launch with a folder (launch.py): the page in the window switches to that project — unsaved work is
        asked about first (`switch_project`)."""
        if self.ws.state.offline or self.ws.state.torn or not attention.owns(self.ws.client.id):
            return
        if launch.claim(project_id):
            background_tasks.create(self.ws.projects.switch_project(project_id), name="open-request")

    def on_notice_click(self, e) -> None:
        """A click on the notification: the window is already in front (os_notice.py), the session is shown — also in
        another project."""
        target = attention.parse_key(e.args)
        if target is None:
            return

        async def show() -> None:
            with self.ws.client.layout:             # the notification "The session has ended meanwhile." needs a page
                await self.ws.projects.open_session(*target)

        background_tasks.create(show(), name="aw-notice-click")

    def stash(self) -> None:
        """Unsaved work the browser does not keep: the commit draft (per project) and the result of an open Merge
        (process memory — if the page reloads after a too long disconnect, the Merge window restores it)."""
        current = self.ws.chrome.changes.draft()
        if current != self.ws.draft:       # the commit draft stays with the project (also saved on field blur)
            with contextlib.suppress(Exception):
                git_actions.save_draft_now(self.ws.ctx.id, *current)
        item = self.ws.conflicts.active_merge()
        if item is not None:
            with contextlib.suppress(Exception):
                item.stash_draft()

    def on_disconnect(self) -> None:
        """NiceGUI 3 calls this on EVERY disconnect, also a temporary one (a frozen window, sleep). The client stays
        alive for `reconnect_timeout` and gets the missed messages on return, so the subscriptions STAY — they are not
        duplicated on reconnect. Only the work is saved and refreshing pauses."""
        self.ws.state.offline = True
        self.ws.dock.set_connected(False)  # "done" from this project must stay for the project tab elsewhere
        self.stash()

    def on_connect(self) -> None:
        self.ws.dock.set_connected(True)
        if self.ws.state.offline:
            self.ws.state.offline = False
            self.ws.state.sync_due = True                  # files or Git may have changed during the disconnect

    def teardown(self) -> None:
        """The client was deleted (page closed, another project or a disconnect longer than `reconnect_timeout`).

        No `stash()`: `on_disconnect` already saved the work, and the deletion comes only after `reconnect_timeout` — in
        between a new page may have saved or committed, and this client's stale state would overwrite that."""
        if self.ws.state.torn:
            return
        self.ws.state.torn = True
        dialogs.UNSAVED.pop(self.ws.client.id, None)
        attention.release(self.ws.client.id)
        self.ws.centre.dispose_previews()
        self.ws.dock.dispose()
        self.ws.chrome.git_ops.dispose()
        self.ws.chrome.git_window.dispose()
        for unsub in self.unsubscribers:
            unsub()
        if self.watcher is not None:
            self.watcher.stop()
