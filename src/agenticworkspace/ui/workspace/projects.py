"""Open projects in the main window: tabs in the top bar, the "Projects" view, switching, leaving and closing."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from nicegui import run, ui

from agenticworkspace import settings
from agenticworkspace.chat import session as chats
from agenticworkspace.i18n import t
from agenticworkspace.projects import service
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.ui.components import dialogs, git_dialogs, theme, toast
from agenticworkspace.ui.components.agent_sign import agent_sign, state_text
from agenticworkspace.ui.components.agent_sign import summary as agent_summary
from agenticworkspace.ui.components.new_project_dialog import new_project_dialog

from . import memory

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")

def _session_icon(s) -> str:
    if isinstance(s, chats.ChatSession):
        return "forum"
    return "smart_toy" if s.kind == "agent" else "terminal"


def _session_label(s) -> str:
    """Mark of a running session in the "Projects" view and when closing a project."""
    return t("workspace.projects.chat_running") if isinstance(s, chats.ChatSession) else s.label


def _session_tag(s) -> tuple[str, str]:
    """Session badge in the "Projects" view (text, class): "waiting for you" when an agent waits for a decision or the
    chat is the user's turn, otherwise the running mark."""
    waiting = s.waiting_user if isinstance(s, chats.ChatSession) else s.agent_state == "waiting"
    return (t("workspace.projects.waiting_you"), "aw-tag--wait") if waiting else (_session_label(s), "aw-tag--done")


def enter_project(project_id: int) -> tuple[list, list, tuple[str, str]]:
    """On opening `/work`: the project joins the open ones (tabs), is remembered as the last; returns the open ones, the
    recent ones and the commit draft."""
    service.add_open(project_id)
    service.remember_last(project_id)
    draft = (str(settings.get("git.commit_title", project_id=project_id) or ""),
             str(settings.get("git.commit_body", project_id=project_id) or ""))
    return service.open_projects(), service.recent(), draft


def projects_overview(ids: list[int]) -> dict[int, str]:
    """The current branch of each open project (for the "Projects" view); an error → empty."""
    out: dict[int, str] = {}
    for pid in ids:
        try:
            out[pid] = service.current_branch(service.context(pid)) or ""
        except Exception:               # noqa: BLE001 — the projects overview draws even if one project fails
            out[pid] = ""
    return out


class ProjectTabs:
    """Project tabs and the Projects view: switching, leaving the workspace and closing a project."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    # --- projects (tabs in the top bar and the "Projects" view) ---
    def running(self, pid: int) -> list:
        """Running sessions of the project: terminals and agents in the terminal, and chats that are answering."""
        return [*term_manager.get().active(pid), *(c for c in chats.get().for_project(pid) if c.active)]

    def listed(self, pid: int) -> list:
        """Sessions under the project in the "Projects" view: running ones and chats waiting for you (your turn, or a
        background agent's decision is waiting)."""
        return [*self.running(pid), *(c for c in chats.get().for_project(pid) if not c.active and c.waiting_user)]

    def view_sig(self) -> tuple:
        """Sessions and badges of the "Projects" view (for comparison on a session event)."""
        return tuple((p.id, tuple((s.id, _session_tag(s)[0]) for s in self.listed(p.id)))
                     for p in self.ws.state.open_projects)

    @staticmethod
    def sessions(pid: int) -> list:
        """All the project's sessions with an agent mark (terminal sessions and chats)."""
        return [*term_manager.get().for_project(pid), *chats.get().for_project(pid)]

    def agent_lines(self, pid: int) -> str:
        """Project tab tooltip: names of the agent's sessions with their state ("waiting for you: …", "done: …")."""
        sessions = self.sessions(pid)
        out = ""
        for state, word in (("waiting", "workspace.projects.waiting_you"), ("finished", "workspace.projects.finished")):
            names = [s.title for s in sessions if s.agent_state == state]
            if names:
                out += f" · {state_text(state)} ({t(word)}): {', '.join(names)}"
        return out

    def agent_states(self) -> dict[int, tuple]:
        """Agent states per open project (for comparison on a session event)."""
        return {p.id: tuple((s.id, s.agent_state) for s in self.sessions(p.id) if s.agent_state)
                for p in self.ws.state.open_projects}

    def render_ptabs(self) -> None:
        self.ws.state.shown_agents = self.agent_states()
        self.ws.chrome.ptabs.clear()
        with self.ws.chrome.ptabs:
            for p in self.ws.state.open_projects:
                on = p.id == self.ws.ctx.id
                n = len(self.running(p.id))
                with ui.element("div").classes("aw-ptab" + (" aw-ptab--on" if on else "")) \
                        .props(f"role=tab tabindex=0 aria-selected={'true' if on else 'false'}") \
                        .mark(f"project-tab:{p.id}") as tab:
                    tab.on("click", lambda _e, pid=p.id: self.switch_project(pid))
                    tab.on("keydown.enter", lambda _e, pid=p.id: self.switch_project(pid))
                    ui.icon("folder_open" if on else "folder")
                    ui.label(p.name).classes("aw-name")
                    if n:
                        lbl = ui.label(str(n)).classes("aw-ptab-run").mark(f"project-sessions:{p.id}")
                        theme.attrs(lbl, {"aria-label": t("workspace.projects.running_aria", n=n)})
                    state = agent_summary(self.sessions(p.id))
                    if state is not None:            # an agent here waits for you or is done (also another one)
                        sign = agent_sign(f"project-state:{p.id}", state)
                        sign.props(remove="aria-hidden")
                        sign.props["role"] = "img"
                        sign.props["aria-label"] = state_text(state)
                    x = ui.button(icon="close", color=None, on_click=lambda _e, pid=p.id: self.close_project(pid)) \
                        .classes("aw-ptab-x").props("flat dense round size=xs") \
                        .on("click.stop", lambda: None).mark(f"project-close:{p.id}")
                    theme.attrs(x, {"aria-label": t("workspace.projects.close_aria", name=p.name)})
                    runs = f" · {t('workspace.projects.running_tip', n=n)}" if n else ""
                    ui.tooltip(f"{p.name} — {p.path}{runs}{self.agent_lines(p.id)}")
        self.ws.chrome.ptabs_menu.clear()
        with self.ws.chrome.ptabs_menu:
            for p in self.ws.state.open_projects:
                on = p.id == self.ws.ctx.id
                n = len(self.running(p.id))
                with ui.menu_item(on_click=lambda _e=None, pid=p.id: self.switch_project(pid)) \
                        .mark(f"projects-all:{p.id}") as item:
                    if on:
                        item.props("aria-current=true")
                    with ui.row().classes("aw-row gap-2 no-wrap"):
                        ui.icon("folder_open" if on else "folder")
                        ui.label(p.name).classes("aw-name")
                        if n:
                            lbl = ui.label(str(n)).classes("aw-ptab-run")
                            theme.attrs(lbl, {"aria-label": t("workspace.projects.running_aria", n=n)})
        self.ws.chrome.add_menu.clear()
        open_ids = {p.id for p in self.ws.state.open_projects}
        with self.ws.chrome.add_menu:
            rest = [p for p in self.ws.state.recent if p.id not in open_ids]
            for p in rest[:10]:
                ui.menu_item(p.name, on_click=lambda p=p: self.leave_then(lambda: dialogs.open_recent(p)))
            if rest:
                ui.separator()
            ui.menu_item(t("workspace.projects.new"), on_click=lambda: self.leave_then(new_project_dialog)) \
                .mark("project-new")
            ui.menu_item(t("workspace.projects.open_folder"),
                         on_click=lambda: self.leave_then(dialogs.open_project_dialog))
            ui.menu_item(t("chrome.start_screen"), on_click=lambda: self.leave_then(lambda: ui.navigate.to("/")))

    async def render_projects_view(self) -> None:
        self.ws.state.shown_view = self.view_sig()      # before awaiting: an event mid-read does not redraw
        branches = await run.io_bound(projects_overview, [p.id for p in self.ws.state.open_projects]) or {}
        self.ws.chrome.projects_view.clear()
        with self.ws.chrome.projects_view:
            with ui.row().classes("aw-ghead"):
                ui.label(t("workspace.projects.heading"))
                ui.label(str(len(self.ws.state.open_projects))).classes("aw-count")
            for p in self.ws.state.open_projects:
                on = p.id == self.ws.ctx.id
                with ui.element("div").classes("aw-row aw-prow" + (" aw-row--on" if on else "")) \
                        .props("tabindex=0 role=button" + (" aria-current=true" if on else "")) \
                        .mark(f"project-row:{p.id}") as row:
                    theme.attrs(row, {"aria-label": t("workspace.projects.row_aria", name=p.name)})
                    row.on("click", lambda _e, pid=p.id: self.switch_project(pid))
                    row.on("keydown.enter", lambda _e, pid=p.id: self.switch_project(pid))
                    row.on("keydown.space.prevent", lambda _e, pid=p.id: self.switch_project(pid))
                    ui.icon("folder_open" if on else "folder")
                    ui.label(p.name).classes("aw-name")
                    if branches.get(p.id):
                        ui.label(branches[p.id]).classes("aw-note aw-mono aw-name aw-dim")
                    ui.element("div").classes("flex-1")
                    x = ui.button(icon="close", color=None, on_click=lambda _e, pid=p.id: self.close_project(pid)) \
                        .classes("aw-btn aw-btn--ghost aw-btn--sm aw-chg-act") \
                        .props("flat dense").on("click.stop", lambda: None) \
                        .tooltip(t("workspace.projects.close"))
                    theme.attrs(x, {"aria-label": t("workspace.projects.close_aria", name=p.name)})
                    row.tooltip(str(p.path))
                for s in self.listed(p.id):
                    with ui.element("div").classes("aw-row aw-prow-sess").props("role=button tabindex=0") \
                            .mark(f"project-session:{s.id}") as srow:
                        theme.attrs(srow, {"aria-label": t("workspace.projects.show_session_aria", title=s.title,
                                                           project=p.name)})
                        srow.on("click", lambda _e, pid=p.id, sid=s.id: self.open_session(pid, sid))
                        srow.on("keydown.enter", lambda _e, pid=p.id, sid=s.id: self.open_session(pid, sid))
                        srow.on("keydown.space.prevent", lambda _e, pid=p.id, sid=s.id: self.open_session(pid, sid))
                        ui.icon(_session_icon(s))
                        ui.label(s.title).classes("aw-name")
                        ui.element("div").classes("flex-1")
                        text, tone = _session_tag(s)
                        ui.label(text).classes(f"aw-tag {tone}")
            if not self.ws.state.open_projects:
                theme.empty("folder_off", t("workspace.projects.empty"))

    # Switching, leaving and closing a project run in the page root (`client.layout`), not in the trigger's slot: the
    # project tab or the "+" menu item may be deleted while waiting (the "Unsaved changes" window, the session
    # confirmation) by `render_ptabs` when the session count changes — the window would vanish with it and
    # `ui.navigate.to` would raise RuntimeError.
    async def switch_project(self, pid: int) -> bool:
        """Switch to another project; False = no switch (the same project or leaving cancelled)."""
        if pid == self.ws.ctx.id:
            return False
        with self.ws.client.layout:
            if not await self.confirm_leave():
                return False
            ui.navigate.to(dialogs.open_url(pid))
            return True

    async def open_session(self, pid: int, session_id: str) -> None:
        """A click on a session in the "Projects" view: in this project it shows it, otherwise it switches the project
        and shows it there."""
        if pid == self.ws.ctx.id:
            if not self.ws.show_session(session_id):
                toast.notify(t("workspace.projects.session_gone"))
            return
        memory.FOCUS_SESSION[pid] = session_id
        # leaving cancelled (unsaved): the request does not stay — unless a newer one (a click on another session
        # meanwhile)
        if not await self.switch_project(pid) and memory.FOCUS_SESSION.get(pid) == session_id:
            memory.FOCUS_SESSION.pop(pid, None)

    async def leave_then(self, go) -> None:
        """Leaving the workspace through the menu (another project, folder, start screen …): unsaved work first."""
        with self.ws.client.layout:
            if await self.confirm_leave():
                result = go()
                if asyncio.iscoroutine(result):
                    await result

    async def confirm_leave(self) -> bool:
        """Before switching/closing a project: unsaved editors and the Merge Tool result. False = stay."""
        dirty = [e for e in self.ws.centre.editors.values() if e.dirty]
        item = self.ws.conflicts.active_merge()
        if item is not None and item.pending and not await item.request_close():
            return False
        if not dirty:
            return True
        names = ", ".join(e.name for e in dirty[:5]) + (" …" if len(dirty) > 5 else "")
        choice = await dialogs.confirm_unsaved(names, t("workspace.projects.unsaved", names=names))
        if choice == "cancel":
            return False
        if choice == "save":
            for e in dirty:
                if not await e.save():
                    return False
        return True                 # "Discard": the page is replaced, files load from disk on return

    async def close_project(self, pid: int) -> None:
        with self.ws.client.layout:         # ✕ vanishes when the session end redraws the tabs (see switch_project)
            await self._close_project(pid)

    async def _close_project(self, pid: int) -> None:
        p = next((x for x in self.ws.state.open_projects if x.id == pid), None)
        if p is None:
            return
        live = self.running(pid)
        if live and not await git_dialogs.confirm(
                t("workspace.projects.close_title", name=p.name),
                t("workspace.projects.close_running") + "\n"
                + "\n".join(f"• {s.title} ({_session_label(s)})" for s in live),
                t("workspace.projects.close_confirm")):
            return
        if pid == self.ws.ctx.id and not await self.confirm_leave():
            return
        # end and forget all the project's sessions (also finished ones): on reopening they do not come back as dead
        # tabs
        for s in term_manager.get().for_project(pid):
            term_manager.get().forget(s.id)
        await chats.get().close_project(pid)        # chat records stay (restored on reopening)
        ids = await run.io_bound(service.remove_open, pid) or []
        memory.forget(pid)
        self.ws.state.open_projects = [x for x in self.ws.state.open_projects if x.id != pid]
        if pid == self.ws.ctx.id:
            ui.navigate.to(dialogs.open_url(ids[-1]) if ids else "/")
            return
        self.render_ptabs()
        if self.ws.state.view == "projects":
            await self.render_projects_view()
