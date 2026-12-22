"""Parallel task dialogs: "Parallel task…" (a new branch in a separate folder, a tab in the project's centre) and "Close
task" (the task's state and clean-up). Git and the database are in `projects/tasks.py`; `TerminalDock` opens and
closes the task's tabs."""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from nicegui import run, ui

from agenticworkspace import settings
from agenticworkspace.git import branches, oplog
from agenticworkspace.git.errors import GitError
from agenticworkspace.i18n import t, tn
from agenticworkspace.models import ParallelTask
from agenticworkspace.projects import tasks
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.terminal import agents
from agenticworkspace.terminal.manager import Session
from agenticworkspace.ui.components import dialogs, git_dialogs, toast

_log = logging.getLogger("agenticworkspace.tasks")
_MAX_LISTED = 5


def _load(ctx: ProjectContext) -> tuple[list[str], str | None, list[str], bool]:
    """(local branches, current branch, copies from .worktreeinclude, whether the project has a .venv)."""
    local = [b for b in branches.list_branches(ctx) if not b.is_remote]
    current = next((b.name for b in local if b.current), None)
    try:
        include = tasks.include_candidates(ctx)
    except GitError:
        include = []
    venv = any((p / ".venv").is_dir() for p in {ctx.root, ctx.git_root or ctx.root})
    return [b.name for b in local], current, include, venv


def _summary(folder: Path, include: list[str], venv: bool) -> str:
    lines = [t("task.new.folder", folder=folder)]
    if include:
        lines.append(t("task.new.copies", files=_names(include, _MAX_LISTED)))
    else:
        lines.append(t("task.new.no_copies"))
    if venv:
        lines.append(t("task.new.venv_note"))
    return "\n".join(lines)


async def new_task_dialog(ctx: ProjectContext,
                          on_created: Callable[[ParallelTask], Awaitable[object] | object]) -> None:
    """Opens the "Parallel task" dialog. After creating, the dialog closes and `on_created(task)` opens its tab in the
    centre; a failed copy from .worktreeinclude only warns."""
    try:
        names, current, include, venv = await run.io_bound(_load, ctx)
    except GitError as exc:
        names, current, include, venv = [], None, [], False
        _log.warning("Branches for a parallel task: %s", exc)
    state = {"busy": False}
    agent_options = {**{spec.id: spec.name for spec in agents.AGENTS.values()}, "": t("task.new.no_agent")}
    preferred = str(settings.get("agent.default") or "")
    dialog, card = dialogs.dialog_card(t("task.new.title"), size="lg")
    with dialog, card:
        intro = t("task.new.intro_branch", branch=current) if current else t("task.new.intro")
        ui.label(intro).classes("aw-note")
        name = ui.input(t("task.new.name"), placeholder=t("task.new.name_placeholder")) \
            .props("outlined dense autofocus spellcheck=false hide-bottom-space") \
            .classes("w-full aw-input--mono").mark("task-name")
        base = ui.select(names, value=current if current in names else None, label=t("task.new.base")) \
            .props("outlined dense hide-bottom-space").classes("w-full aw-input--mono").mark("task-base")
        ui.label(t("task.new.start")).classes("aw-note")
        agent = ui.radio(agent_options, value=preferred if preferred in agent_options else "") \
            .props("inline dense").mark("task-agent")
        info = ui.label().classes("aw-note aw-mono aw-prewrap").mark("task-summary")
        error = ui.label().classes("aw-error-text").props("role=alert").mark("task-error")
        if not names:
            error.set_text(t("task.new.no_commits"))

        def update_info() -> None:
            if not names:
                return
            error.set_text("")
            branch = (name.value or "").strip()
            if not branch:
                info.set_text("")
                return
            try:
                info.set_text(_summary(tasks.folder_for(ctx, branch), include, venv))
            except tasks.TaskError as exc:
                info.set_text("")
                error.set_text(str(exc))

        name.on_value_change(lambda _: update_info())

        async def create() -> None:
            if state["busy"] or not names:
                return
            branch, start = (name.value or "").strip(), base.value or ""
            if not branch:
                error.set_text(t("task.new.enter_name"))
                return
            if not start:
                error.set_text(t("task.new.choose_base"))
                return
            error.set_text("")
            state["busy"] = True
            go.disable()
            try:
                task, problems = await run.io_bound(
                    oplog.record, ctx.id, oplog.label_for(tasks.create_task), branch, tasks.create_task, ctx,
                    branch, start, agent.value or "")
            except (tasks.TaskError, GitError) as exc:
                error.set_text(str(exc))
                return
            except Exception as exc:
                _log.exception("Could not create the parallel task")
                error.set_text(t("task.new.failed", error=exc))
                return
            finally:
                state["busy"] = False
                go.enable()
            dialog.close()
            if problems:
                toast.notify(t("task.new.created_with_problems", problems="\n".join(problems)), type="warning")
            opened = on_created(task)
            if inspect.isawaitable(opened):
                await opened

        name.on("keydown.enter", create)
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
            go = ui.button(t("task.new.create"), icon="call_split", color=None, on_click=create) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("task-create")
            if not names:
                go.disable()
    dialog.open()


def _names(paths: Sequence[str], limit: int = 3) -> str:
    shown = ", ".join(paths[:limit])
    return t("task.names_more", names=shown, n=len(paths) - limit) if len(paths) > limit else shown


def _state_row(ok: bool, text: str) -> None:
    with ui.row().classes("items-center gap-2 no-wrap"):
        ui.icon("check_circle" if ok else "error_outline").classes("aw-ok-ic" if ok else "aw-warn-ic")
        ui.label(text)


async def close_task_dialog(task: ParallelTask, st: tasks.TaskState, running: Sequence[str] = (),
                            tabs: int = 1) -> str | None:
    """The dialog on closing a task's last tab. Returns "clean_up" (merged and clean), "delete" (otherwise; a
    confirmation listing the loss follows), "close" (folder and branch stay) or None (cancel). `running`: names of the
    running sessions that closing ends; `tabs`: the number of task tabs the dialog closes ("Finish task"; 0 = none, so
    there is no "Close tab only" button)."""
    branch, base = task.branch, task.base
    only_close = t("task.close.only_tabs") if tabs > 1 else t("task.close.only_tab")
    note = t("task.close.note_tabs") if tabs > 1 else t("task.close.note_tab") if tabs else t("task.close.note_cancel")
    # changed copies (.worktreeinclude) do NOT disable "Clean up" — they are local settings (the originals are in the
    # main folder); a warning row says they get deleted. Losing commits or uncommitted work requires "Delete…".
    clean = st.merged and not st.dirty and not st.detached
    dialog, card = dialogs.dialog_card(t("task.close.title", branch=branch))
    with dialog, card:
        with ui.column().classes("gap-1").mark("task-state"):
            if st.missing:
                _state_row(False, t("task.close.missing"))
            if st.merged:
                _state_row(True, t("task.close.merged", branch=branch, base=base))
            else:
                _state_row(False, t("task.close.not_merged", branch=branch, base=base, n=st.lost))
            if not st.missing:
                _state_row(not st.dirty, t("task.close.clean") if not st.dirty
                           else t("task.close.dirty", n=len(st.dirty)))
            if st.detached:
                _state_row(False, t("task.close.detached", n=st.detached))
            if st.changed_copies:
                _state_row(False, t("task.close.changed_copies", files=_names(st.changed_copies)))
        if running:
            names = ", ".join(t("common.quoted", value=name) for name in running)
            ui.label(tn("task.close.running", len(running), names=names)).classes("aw-note").mark("task-running")
        ui.label(note).classes("aw-note")
        with ui.row().classes("aw-dialog-actions"):
            if tabs:
                ui.button(only_close, color=None, on_click=lambda: dialog.submit("close")) \
                    .classes("aw-btn aw-btn--sm").props("flat no-caps").mark("task-close")
            ui.element("div").classes("flex-1")
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(None)) \
                .classes("aw-btn aw-btn--sm").props("flat no-caps").mark("task-cancel")
            if clean:
                ui.button(t("task.close.clean_up"), color=None, on_click=lambda: dialog.submit("clean_up")) \
                    .classes("aw-btn aw-btn--pri aw-btn--sm").props("no-caps").mark("task-clean-up")
            else:
                ui.button(t("task.close.delete"), color=None, on_click=lambda: dialog.submit("delete")) \
                    .classes("aw-btn aw-btn--danger aw-btn--sm").props("no-caps").mark("task-delete")
    return await dialog


async def read_state(task_id: int, *, failed: str = "task.state_failed",
                     missing: str = "") -> tuple[ParallelTask, tasks.TaskState] | None:
    """The task and its state (Git in a thread). None = the task is gone (a notice with key `missing`, if not empty) or
    the state cannot be read (a notice with key `failed`: fields `branch`, `error`)."""
    # any read error (Git, database, path, file system) is just None — the caller decides what it means
    try:
        task = await run.io_bound(tasks.get_task, task_id)
    except Exception as exc:
        _log.exception("Could not read task %s", task_id)
        if missing:                     # a caller that says the task is gone must also say it cannot be read
            toast.notify(t("task.read_failed", error=exc), type="warning")
        return None
    if task is None:
        if missing:
            toast.notify(t(missing), type="warning")
        return None
    try:
        st = await run.io_bound(tasks.task_state, task_id)
    except Exception as exc:
        if not isinstance(exc, (GitError, tasks.TaskError)):
            _log.exception("Could not read the state of task %s", task_id)
        toast.notify(t(failed, branch=task.branch, error=exc), type="warning")
        return None
    if st is None:                      # `run.io_bound` while the app shuts down
        return None
    return task, st


async def ask_close(task_id: int, running: Sequence[str], *, failed: str = "task.state_failed_tab",
                    tabs: int = 1) -> tuple[str | None, ParallelTask | None]:
    """Closing a task's last tab: the "Close task" dialog and, for "Delete", a confirmation of the loss. Returns
    (choice, task); choice None = cancel. The task is gone or its state cannot be read → ("plain", None): the tab closes
    like any other (with the usual running-session confirmation) — otherwise a task tab could never be closed. `failed`:
    the notice key for an unreadable state (says what happens instead of the dialog); `tabs`: number of tabs."""
    got = await read_state(task_id, failed=failed)
    if got is None:
        return "plain", None
    task, st = got
    choice = await close_task_dialog(task, st, running, tabs)
    if choice == "delete":
        text, detail = loss_text(task.branch, st)
        if not await git_dialogs.confirm(t("task.delete_title", branch=task.branch), text, t("common.delete"),
                                         detail=detail):
            return None, task
    return choice, task


async def wait_ended(sessions: list[Session], timeout: float = 5.0) -> None:
    """Wait until ended processes really exit (Windows does not delete a folder that is a live process's current
    folder)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while any(s.active for s in sessions) and loop.time() < end:
        await asyncio.sleep(0.05)


async def remove_after_close(task: ParallelTask, ended: list[Session], *, force: bool) -> bool:
    """After the tab closes: wait for the processes to end, then the task's folder and branch. Failure → a notice, the
    task stays (in the list in the "+" menu)."""
    await wait_ended(ended)
    try:
        await run.io_bound(oplog.record, task.parent_id, oplog.label_for(tasks.remove_task), task.branch,
                           tasks.remove_task, task.id, force=force)
    except Exception as exc:             # the tab is already closed: the error stays in a notice, the task listed
        if not isinstance(exc, (GitError, tasks.TaskError)):
            _log.exception("Could not clean up task %s", task.id)
        toast.notify(t("task.clean_up_failed", branch=task.branch, error=exc), type="negative")
        return False
    return True


async def forget_missing(task: ParallelTask, folder: Path) -> bool:
    """A task whose folder is gone: confirm "Forget task" (the branch stays). True = forgotten."""
    if not await git_dialogs.confirm(
            t("task.forget.title", branch=task.branch), t("task.forget.text", folder=folder, branch=task.branch),
            t("task.forget.button")):
        return False
    try:
        await run.io_bound(oplog.record, task.parent_id, oplog.label_for(tasks.forget_task), task.branch,
                           tasks.forget_task, task.id)
    except Exception as exc:
        if not isinstance(exc, (GitError, tasks.TaskError)):
            _log.exception("Could not forget task %s", task.id)
        toast.notify(str(exc), type="warning")
        return False
    return True


def loss_text(branch: str, st: tasks.TaskState) -> tuple[str, str]:
    """(text, details) for the "Delete task" confirmation: what is irreversibly lost."""
    parts = [t("task.loss.text")]
    if st.lost:
        parts.append(t("task.loss.lost", n=st.lost, branch=branch))
    if st.detached:
        parts.append(t("task.loss.detached", n=st.detached))
    if st.dirty:
        parts.append(t("task.loss.dirty", n=len(st.dirty)))
    if st.changed_copies:
        parts.append(t("task.loss.copies", n=len(st.changed_copies)))
    text = " ".join(parts)
    files = (*st.dirty, *st.changed_copies)
    shown = list(files[:10])
    if len(files) > 10:
        shown.append(t("task.loss.more", n=len(files) - 10))
    return text, "\n".join(shown)
