"""The "New project" window: name, location, "Create Git repository"; creates an empty folder and opens it as a
project."""
from __future__ import annotations

import logging

from nicegui import run, ui

from agenticworkspace.i18n import t
from agenticworkspace.projects import new_project, service
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import clone_dialog, dialogs

_log = logging.getLogger("agenticworkspace.new_project")


async def _create_and_open(parent: str, name: str) -> ProjectContext:
    """Create the folder and add it to the projects. If the project cannot be opened, delete the folder it created."""
    target, created = await run.io_bound(new_project.create, parent, name)
    try:
        return await run.io_bound(service.open_project, str(target))
    except Exception as exc:
        if not isinstance(exc, ValueError):          # a ValueError is already a message for the user
            _log.exception("cannot open the new project")
        if created:
            await run.io_bound(new_project.discard, target)
        raise new_project.NewProjectError(t("new_project.open_failed", error=exc)) from exc


async def _init_git(ctx: ProjectContext) -> str | None:
    try:
        return await run.io_bound(new_project.init_git, ctx)
    except Exception as exc:
        _log.exception("git init for a new project failed")
        return t("new_project.git_failed", error=exc)


def new_project_dialog() -> None:
    state: dict = {"busy": False, "created": None}      # created: project id when the folder exists but git failed
    dialog, card = dialogs.dialog_card(t("new_project.title"), size="lg")
    with dialog, card:
        ui.label(t("new_project.help")).classes("aw-note")
        name = ui.input(t("new_project.name"), placeholder=t("new_project.name_placeholder")) \
            .props("outlined dense autofocus spellcheck=false hide-bottom-space") \
            .classes("w-full aw-input--mono").mark("new-name")
        with ui.row().classes("aw-field-row"):          # "Browse…" next to the field it fills
            parent = ui.input(t("new_project.location"), value=clone_dialog.default_parent()) \
                .props("outlined dense spellcheck=false hide-bottom-space") \
                .classes("aw-field-grow aw-input--mono").mark("new-location")
            browse_btn = ui.button(t("common.browse"), icon="folder_open", color=None, on_click=lambda: browse()) \
                .classes("aw-btn").props("no-caps").mark("new-browse")
        info = ui.label().classes("aw-note aw-mono aw-prewrap").mark("new-summary")
        git = ui.checkbox(t("new_project.git"), value=True).mark("new-git")
        error = ui.label().classes("aw-error-text").props("role=alert").mark("new-error")
        # a warning after the folder was created (git init failed): a notification would be lost when the project opens,
        # so it stays in the window and the project opens with a button
        warn = ui.label().classes("aw-banner aw-banner--warn w-full").props("role=alert").mark("new-warning")
        warn.set_visibility(False)

        def update_info() -> None:
            """Summary of the target and environment while typing (no disk reads); a name error stays visible in the
            window."""
            error.set_text("")
            if not (name.value or "").strip():
                info.set_text("")
                return
            try:
                target = new_project.target_path(parent.value or "", name.value or "")
            except new_project.NewProjectError as exc:
                info.set_text("")
                error.set_text(str(exc))
                return
            kind, distro = service.suggest_env(str(target))
            env_name = f"WSL ({distro})" if kind == "wsl" else "Windows"
            info.set_text(t("new_project.summary", path=target, env=env_name))

        name.on_value_change(lambda _: update_info())
        parent.on_value_change(lambda _: update_info())

        async def browse() -> None:
            chosen = await dialogs.pick_folder(parent.value)
            if chosen:
                parent.set_value(chosen)

        def open_created(project_id: int) -> None:
            dialog.close()
            ui.navigate.to(dialogs.open_url(project_id))

        async def create() -> None:
            if state["busy"]:
                return
            if state["created"] is not None:
                open_created(state["created"])
                return
            error.set_text("")
            state["busy"] = True
            go.disable()
            try:
                ctx = await _create_and_open(parent.value or "", name.value or "")
                problem = await _init_git(ctx) if git.value else None
            except new_project.NewProjectError as exc:
                error.set_text(str(exc))
                return
            finally:
                state["busy"] = False
                go.enable()
            if problem is None:
                open_created(ctx.id)
                return
            state["created"] = ctx.id
            warn.set_text(problem)
            warn.set_visibility(True)
            for el in (name, parent, browse_btn, git):
                el.disable()
            go.set_text(t("new_project.open"))

        name.on("keydown.enter", create)
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
            go = ui.button(t("new_project.create"), icon="add", color=None, on_click=create) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("new-create")
    dialog.open()
