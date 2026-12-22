"""Dialogs of Git actions: commit, new branch, rename, switch to a tag/commit, merge preview, confirmations (switch,
merge, delete). The dialog frame (`dialog_card`, `dialog_buttons` …) is in `dialogs`."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from nicegui import ui

from agenticworkspace.git.preview import MergePreview
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components.dialogs import dialog_buttons, dialog_card, file_list, name_submit


async def confirm(title: str, text: str, ok_label: str, *, detail: str = "") -> bool:
    dialog, card = dialog_card(title)
    with dialog, card:
        ui.label(text).classes("aw-note aw-prewrap")
        if detail:
            ui.label(detail).classes("aw-note aw-mono")
        ok = dialog_buttons(dialog, ok_label, "confirm", cancel_value=False)
        ok.on_click(lambda: dialog.submit(True))
    return bool(await dialog)


async def files_notice(title: str, text: str, files: Sequence[str]) -> None:
    """A notice with a list of files (at most 10 + "… and M more") and one "OK" button; changes nothing."""
    dialog, card = dialog_card(title)
    with dialog, card:
        ui.label(text).classes("aw-note aw-prewrap")
        file_list(list(files), limit=10).classes("aw-filelist--all").mark("dialog-files")
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("git.dialog.ok"), color=None, on_click=lambda: dialog.submit(None)) \
                .classes("aw-btn aw-btn--pri aw-btn--sm").props("no-caps").mark("dialog-ok")
    await dialog


async def new_branch_dialog(start: str, create: Callable[[str, bool], Awaitable[str | None]], *,
                            detached: bool = False, operation: str | None = None) -> str | None:
    """`create(name, switch)` returns the error text or `None`; the window returns the name only on success. `detached`:
    `start` is the short id of the current commit (detached HEAD). `operation`: the title of the operation in progress
    (e.g. "Merge") — the branch is then created without switching."""
    dialog, card = dialog_card(t("git.dialog.new_branch.title"))
    with dialog, card:
        key = "git.dialog.new_branch.start_detached" if detached else "git.dialog.new_branch.start"
        ui.label(t(key, start=start)).classes("aw-note")
        name = ui.input(t("git.dialog.new_branch.name")).props("outlined dense autofocus").classes("w-full") \
            .mark("new-branch-name")
        switch = ui.checkbox(t("git.dialog.new_branch.switch"), value=operation is None).mark("new-branch-switch")
        if operation is not None:
            switch.set_enabled(False)
            ui.label(t("git.dialog.new_branch.during_op", operation=operation)).classes("aw-note") \
                .mark("new-branch-operation")
        err = ui.label().classes("aw-error-text").mark("new-branch-error")
        ok = dialog_buttons(dialog, t("git.dialog.new_branch.create"), "new-branch-confirm")
        submit = name_submit(dialog, name, err, ok, lambda n: create(n, bool(switch.value)))
        ok.on_click(submit)
        name.on("keydown.enter", submit)
    return await dialog


async def rename_dialog(old: str, rename: Callable[[str], Awaitable[str | None]]) -> str | None:
    """`rename(new)` returns the error text or `None`; the window returns the new name only on success."""
    dialog, card = dialog_card(t("git.dialog.rename.title", name=old))
    with dialog, card:
        ui.label(t("git.dialog.rename.note")).classes("aw-note")
        name = ui.input(t("git.dialog.rename.name"), value=old).props("outlined dense autofocus").classes("w-full") \
            .mark("rename-branch-name")
        err = ui.label().classes("aw-error-text").mark("rename-branch-error")
        ok = dialog_buttons(dialog, t("common.rename"), "rename-branch-confirm")
        submit = name_submit(dialog, name, err, ok, rename, unchanged=old)
        ok.on_click(submit)
        name.on("keydown.enter", submit)
    return await dialog


async def revision_dialog(tags: list[str]) -> str | None:
    """A tag or commit id for a detached switch; suggestions from tags."""
    dialog, card = dialog_card(t("git.dialog.revision.title"))
    with dialog, card:
        ui.label(t("git.dialog.revision.note")).classes("aw-note")
        field = ui.input(t("git.dialog.revision.field"), autocomplete=tags).props("outlined dense autofocus") \
            .classes("w-full aw-mono").mark("revision-box")
        err = ui.label().classes("aw-error-text")

        def submit() -> None:
            value = (field.value or "").strip()
            if not value:
                err.set_text(t("git.dialog.revision.empty"))
                return
            dialog.submit(value)

        ok = dialog_buttons(dialog, t("git.dialog.revision.go"), "revision-confirm")
        ok.on_click(submit)
        field.on("keydown.enter", submit)
    return await dialog


def _preview_text(p: MergePreview) -> str:
    if p.kind == "up_to_date":
        return t("git.dialog.preview.up_to_date", ref=p.ref, into=p.into)
    if p.kind == "fast_forward":
        return t("git.dialog.preview.fast_forward", n=p.commits)
    if p.kind == "clean":
        return t("git.dialog.preview.clean", n=p.commits)
    if p.kind == "conflicts":
        return t("git.dialog.preview.conflicts", n=len(p.conflicts))
    return t("git.dialog.preview.unavailable", reason=p.reason)


async def preview_dialog(p: MergePreview, *, merge: bool) -> bool:
    """Merge preview (nothing changes). With `merge` it offers "Merge"; returns `True` only on that click."""
    dialog, card = dialog_card(t("git.dialog.preview.title_merge", ref=p.ref, into=p.into) if merge
                               else t("git.dialog.preview.title"))
    with dialog, card:
        if not merge:
            ui.label(t("git.dialog.preview.note", ref=p.ref, into=p.into)).classes("aw-note")
        ui.label(_preview_text(p)).classes("font-semibold").mark("preview-outcome")
        if p.kind == "conflicts":
            file_list(p.conflicts).mark("preview-files")
            if merge:
                ui.label(t("git.dialog.preview.conflict_note")).classes("aw-note")
        elif p.kind == "unavailable" and merge:
            ui.label(t("git.dialog.preview.still_possible")).classes("aw-note")
        if p.blocked:
            ui.label(t("git.dialog.preview.blocked")).classes("aw-warn-text").mark("preview-warning")
            file_list(p.blocked)
        can_merge = merge and p.kind != "up_to_date"
        ok = dialog_buttons(dialog, t("git.dialog.preview.merge") if can_merge else None, "preview-merge",
                            cancel=t("common.cancel" if merge else "common.close"), cancel_value=False)
        if ok is not None:
            ok.on_click(lambda: dialog.submit(True))
    return bool(await dialog)


async def continue_dialog(op, included: list[str], message: str) -> str | None:
    """Continuing the operation after resolution. Returns the message (merge) or "" (other operations); `None` =
    cancel."""
    dialog, card = dialog_card(op.continue_label)
    with dialog, card:
        if op.kind == "merge":
            ui.label(tn("git.dialog.continue.merge", len(included))).classes("aw-note")
        else:
            ui.label(t("git.dialog.continue.other", kind=op.kind, n=len(included))).classes("aw-note")
        file_list(included)
        msg = ui.textarea(t("git.dialog.continue.message"), value=message).props("outlined dense rows=4") \
            .classes("w-full") \
            .mark("continue-message")
        msg.set_visibility(op.kind == "merge")
        err = ui.label().classes("aw-error-text")

        def submit() -> None:
            if op.kind == "merge" and not (msg.value or "").strip():
                err.set_text(t("git.dialog.continue.empty"))
                return
            dialog.submit(msg.value if op.kind == "merge" else "")

        ok = dialog_buttons(dialog, op.continue_label, "continue-confirm")
        ok.on_click(submit)
    return await dialog
