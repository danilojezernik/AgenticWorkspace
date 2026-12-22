"""Repository clone: source, target, progress and error. Does not overwrite existing files (a non-empty target is
refused)."""
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from nicegui import run, ui

from agenticworkspace import settings
from agenticworkspace.core import proc
from agenticworkspace.git import clone as gitclone
from agenticworkspace.git.errors import GitError
from agenticworkspace.i18n import t
from agenticworkspace.projects import service
from agenticworkspace.ui.components import dialogs, toast


def default_parent() -> str:
    raw = str(settings.get("projects.clone_folder") or "~\\Projects")
    return str(Path(os.path.expandvars(raw)).expanduser())


def clone_dialog(url: str = "", on_done: Callable[[str], Awaitable[None]] | None = None) -> None:
    """`on_done(path)` is called after a successful clone; by default it opens the cloned project."""
    lines: list[str] = []
    state = {"busy": False}
    dialog, card = dialogs.dialog_card(t("git.clone.title"), size="lg")
    with dialog, card:
        ui.label(t("git.clone.intro")).classes("aw-note")
        src = ui.input(t("git.clone.source"), value=url, placeholder=t("git.clone.url_placeholder")) \
            .props("outlined dense autofocus spellcheck=false").classes("w-full aw-input--mono").mark("clone-url")
        with ui.row().classes("aw-field-row"):          # "Browse…" next to the field it fills in
            parent = ui.input(t("git.clone.target"), value=default_parent()) \
                .props("outlined dense spellcheck=false hide-bottom-space") \
                .classes("aw-field-grow aw-input--mono").mark("clone-target")
            ui.button(t("common.browse"), icon="folder_open", color=None, on_click=lambda: browse()) \
                .classes("aw-btn").props("no-caps").mark("clone-browse")
        info = ui.label().classes("aw-note aw-mono aw-prewrap").mark("clone-summary")
        progress = ui.label().classes("aw-note aw-mono").props("role=status").mark("clone-progress")
        error = ui.label().classes("aw-banner aw-banner--warn w-full").props("role=alert").mark("clone-error")
        error.set_visibility(False)

        def update_info() -> None:
            try:
                p = gitclone.plan(src.value or "", parent.value or "")
                info.set_text(t("git.clone.summary", source=p.source, target=p.target))
            except GitError:
                info.set_text("")

        src.on_value_change(lambda _: update_info())
        parent.on_value_change(lambda _: update_info())
        update_info()
        timer = ui.timer(0.3, lambda: progress.set_text(lines[-1] if lines else ""))

        async def browse() -> None:
            chosen = await dialogs.pick_folder(parent.value)
            if chosen:
                parent.set_value(chosen)

        async def start() -> None:
            if state["busy"]:
                return
            error.set_visibility(False)
            try:
                gitclone.plan(src.value or "", parent.value or "")
            except GitError as exc:
                error.set_text(str(exc))
                error.set_visibility(True)
                return
            state["busy"] = True
            go.disable()
            lines.clear()
            lines.append(t("git.clone.running"))
            try:
                target = await run.io_bound(
                    lambda: gitclone.clone(src.value, parent.value, runner=proc.get_runner(), on_line=lines.append))
            except GitError as exc:
                error.set_text(str(exc))
                error.set_visibility(True)
                progress.set_text("")
                state["busy"] = False
                go.enable()
                return
            timer.cancel()
            state["busy"] = False
            dialog.close()
            toast.notify(t("git.clone.done", target=target), type="positive")
            if on_done is not None:
                await on_done(str(target))
            else:
                await open_cloned(str(target))

        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
            go = ui.button(t("git.clone.go"), icon="download", color=None, on_click=start) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("clone-start")
    dialog.on("hide", timer.cancel)
    dialog.open()


async def open_cloned(path: str) -> None:
    try:
        ctx = await run.io_bound(service.open_project, path)
    except ValueError as exc:
        toast.notify(str(exc), type="warning")
        return
    ui.navigate.to(dialogs.open_url(ctx.id))
