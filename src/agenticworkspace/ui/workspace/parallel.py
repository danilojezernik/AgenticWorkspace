"""Parallel tasks of the project in the main window."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from nicegui import run

from agenticworkspace.i18n import t
from agenticworkspace.projects import tasks
from agenticworkspace.terminal import agents
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.ui.components import task_dialog, toast
from agenticworkspace.ui.components.agent_sign import AGENT_STATE_TEXT, state_text
from agenticworkspace.ui.components.agent_sign import summary as agent_summary
from agenticworkspace.ui.components.editor_groups import TaskItem

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")


class ParallelTasks:
    """Parallel tasks: list, states, creating and renaming the task branch."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.rows: list[tasks.ParallelTask] = []

    def task_items(self) -> list[TaskItem]:
        """Tasks for the "+" menu and the empty centre state; a click selects the task's open tab or resumes its agent's
        last conversation."""
        out = []
        for task in self.rows:
            spec = agents.AGENTS.get(task.agent_id)
            click = t("parallel.click_resume", agent=spec.name) if spec else t("parallel.click_terminal")
            state = self.task_state(task.id)
            lead = f"{state_text(state)} · " if state in AGENT_STATE_TEXT else ""
            tip = t("parallel.tip", name=task.branch, branch=task.branch, base=task.base, folder=task.folder,
                    click=click)
            caption = t("parallel.caption", base=task.base, agent=spec.name if spec else t("parallel.terminal"))
            out.append(TaskItem(task.id, task.branch, f"{lead}{tip}", caption, state))
        self.ws.state.shown_tasks = tuple((i.id, i.state) for i in out)      # rendered (compared on a session event)
        return out

    def task_states(self) -> tuple:
        return tuple((t.id, self.task_state(t.id)) for t in self.rows)

    def task_state(self, task_id: int) -> str | None:
        return agent_summary(s for s in term_manager.get().for_project(self.ws.ctx.id) if s.task_id == task_id)

    def task_branches(self) -> tuple[tuple[str, int, str], ...]:
        """Tasks for the branch menu and the Git panel: (branch, task id, task name)."""
        return tuple((t.branch, t.id, t.branch) for t in self.rows)

    # --- parallel tasks: tabs in the centre (sessions in the task folder), list in the centre's "+" menu ---
    async def tasks_changed(self) -> None:
        rows = await run.io_bound(tasks.tasks_of, self.ws.ctx.id)
        if rows is None:                                # the app is closing: `run.io_bound` returns None
            return
        self.rows = rows
        self.ws.chrome.groups.refresh_parallel()
        # Git panel: a new/cleaned-up task branch and the reasons in the row menus
        await self.ws.git_status.refresh_changes()

    async def open_task_dialog(self, gid: str) -> None:
        """The "Parallel task…" dialog in the page root (the "+" menu would delete it on close); the new task opens
        in the group the "+" came from."""
        async def created(task) -> None:
            try:
                await self.tasks_changed()
            except Exception:           # noqa: BLE001 — the task exists: its tab opens even without a list refresh
                _log.exception("Could not refresh the task list after creating '%s'", task.branch)
            groups = {g.id for g in self.ws.chrome.groups.tree.groups()}
            await self.ws.dock.open_task(task.id, gid if gid in groups else None)

        with self.ws.client.layout:
            await task_dialog.new_task_dialog(self.ws.ctx, created)

    async def rename_in_tasks(self, old: str, new: str) -> None:
        """A renamed task or base branch: the task record follows ("Open task", the state on close, the description)."""
        try:
            changed = await run.io_bound(tasks.rename_branch, self.ws.ctx.id, old, new)
            if changed and self.ws.dock is not None:
                self.ws.dock.reload_tasks()
        except Exception as exc:        # noqa: BLE001 — the branch is renamed; the task stays in the list under the old name
            _log.exception("Could not update the task record after renaming branch '%s'", old)
            toast.notify(t("parallel.rename_failed", error=exc), type="warning")
            return
        if changed:
            await self.tasks_changed()
