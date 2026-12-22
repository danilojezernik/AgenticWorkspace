"""Dialogs for file operations in the tree: a name (New, Rename, Paste on conflict) and the delete confirmation text.
Style and behaviour as the Git dialogs (`git_dialogs`): an error stays in the dialog, the dialog does not close during
the action."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

from nicegui import background_tasks, run, ui

from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import fileops
from agenticworkspace.projects.references import Found, Ref, preview_parts
from agenticworkspace.ui.components import dialogs

T = TypeVar("T")
_MANY = 10_000
UNSAVED = "tree.refactor.unsaved"


async def name_dialog(title: str, *, ok_label: str, marker: str, submit: Callable[[str], Awaitable[str | None]],
                      value: str = "", label: str | None = None, note: str = "", select: tuple[int, int] | None = None,
                      unchanged: str | None = None) -> str | None:
    """`submit(name)` returns an error text or `None`; the dialog returns the name only on success. `select`: the part
    of the name selected on opening (e.g. the name without the extension, as in JetBrains)."""
    dialog, card = dialogs.dialog_card(title)
    with dialog, card:
        if note:
            ui.label(note).classes("aw-note").mark(f"{marker}-note")
        field = ui.input(label if label is not None else t("tree.dialog.name"), value=value) \
            .props("outlined dense autofocus").classes("w-full") \
            .mark(f"{marker}-name")
        err = ui.label().classes("aw-error-text").mark(f"{marker}-error")
        ok = dialogs.dialog_buttons(dialog, ok_label, f"{marker}-confirm")
        assert ok is not None
        handler = dialogs.name_submit(dialog, field, err, ok, submit, unchanged=unchanged,
                                      empty=t("fileops.empty_name"))
        ok.on_click(handler)
        field.on("keydown.enter", handler)
        if select is not None:
            # Quasar gives the field id (c<id>) to the <input> itself — the selection target, not its descendant.
            start, end = int(select[0]), int(select[1])
            dialog.on("show", js_handler=f"() => {{ const i = getHtmlElement({field.id}); "
                                         f"i.focus(); i.setSelectionRange({start}, {end}); }}")
    return await dialog


def stem_selection(name: str, is_dir: bool) -> tuple[int, int]:
    """Selection on rename: the name without the extension; for a folder the whole name."""
    return (0, len(name)) if is_dir else (0, len(fileops.split_name(name, False)[0]))


async def search_progress(title: str, work: Callable[[dict], T]) -> T | None:
    """A progress dialog while `work(state)` runs in the background (`state`: `total`, `done`; the dialog sets
    `cancel`). Cancel or Esc → `None` (the work stops at the next file); otherwise the work's result."""
    state: dict = {}
    dialog, card = dialogs.dialog_card(title)
    with dialog, card:
        label = ui.label(t("tree.refactor.searching")).classes("aw-note").mark("refactor-progress")

        def tick() -> None:
            if state.get("total") is not None:
                label.set_text(t("tree.refactor.searching_progress", done=state.get("done", 0), total=state["total"]))

        timer = ui.timer(0.2, tick)
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(None)) \
                .classes("aw-btn aw-btn--sm").props("flat no-caps").mark("refactor-cancel")

    async def job() -> None:
        try:
            outcome: tuple[str, object] = ("ok", await run.io_bound(work, state))
        except Exception as exc:        # noqa: BLE001 — the caller throws the error, the dialog must not hang
            outcome = ("error", exc)
        if not dialog.is_deleted and not state.get("cancel"):
            dialog.submit(outcome)

    background_tasks.create(job(), name="refactor-search")
    outcome = await dialog
    timer.cancel()
    if outcome is None:
        state["cancel"] = True
        return None
    kind, value = outcome
    if kind == "error":
        assert isinstance(value, Exception)
        raise value
    return value  # type: ignore[return-value]


def _file_groups(refs: list[Ref]) -> dict[str, list[Ref]]:
    groups: dict[str, list[Ref]] = {}
    for ref in refs:
        groups.setdefault(ref.rel_path, []).append(ref)
    return groups


async def refactor_preview(found: Found, dirty: set[str], *, old: str, new: str) -> list[Ref] | None:
    """A preview of references per file with checkboxes (preselected ones are checked). Files with unsaved changes are
    disabled. Returns the selected references (possibly empty: rename only) or `None` on cancel."""
    dialog, card = dialogs.dialog_card(t("tree.refactor.preview_title", old=old, new=new), size="xl")
    card.classes("aw-ref-dialog")
    boxes: dict[Ref, ui.checkbox] = {}
    with dialog, card:
        ok: ui.button | None = None

        def count() -> None:
            if ok is not None and found.refs:
                n = sum(1 for box in boxes.values() if box.value and box.enabled)
                ok.set_text(t("tree.refactor.apply", n=n))

        if not found.refs:
            ui.label(t("tree.refactor.none")).classes("aw-note").mark("refactor-empty")
        else:
            with ui.column().classes("aw-ref-list"):
                for rel, refs in _file_groups(found.refs).items():
                    blocked = rel in dirty
                    rows: list[ui.checkbox] = []
                    with ui.row().classes("aw-ref-file items-center no-wrap gap-2"):
                        whole = ui.checkbox(value=not blocked and any(r.selected for r in refs)) \
                            .mark(f"refactor-file:{rel}")
                        ui.label(rel).classes("aw-mono aw-name")
                        ui.label(str(len(refs))).classes("aw-count")
                    if blocked:
                        whole.disable()
                        ui.label(t(UNSAVED)).classes("aw-note")
                    for ref in refs:
                        with ui.row().classes("aw-ref-row items-center no-wrap gap-2"):
                            box = ui.checkbox(value=ref.selected and not blocked, on_change=lambda _e: count()) \
                                .mark(f"refactor-match:{rel}:{ref.line}:{ref.start}")
                            if blocked:
                                box.disable()
                            ui.label(str(ref.line)).classes("aw-note aw-mono")
                            before, old_text, new_text, after = preview_parts(ref)
                            ui.label(before).classes("aw-ref-ctx")
                            ui.label(old_text).classes("aw-ref-old")
                            ui.label(new_text).classes("aw-ref-new")
                            ui.label(after).classes("aw-ref-ctx")
                        boxes[ref] = box
                        rows.append(box)

                    def toggle(e, rows: list[ui.checkbox] = rows) -> None:
                        for box in rows:
                            box.set_value(bool(e.value))

                    whole.on_value_change(toggle)
        if found.hidden:
            ui.label(t("tree.refactor.hidden", n=found.hidden)).classes("aw-note") \
                .mark("refactor-hidden")
        ok = dialogs.dialog_buttons(dialog, t("common.rename"), "refactor-confirm")
        assert ok is not None
        ok.on_click(lambda: dialog.submit([r for r, b in boxes.items() if b.value and b.enabled]))
        count()
    return await dialog


def delete_message(name: str, is_dir: bool, files: int, unsaved: int, wsl: bool) -> str:
    if is_dir:
        count = t("tree.delete.many_files") if files > _MANY else tn("common.files", files)
        lines = [t("tree.delete.ask_dir", name=name, count=count)]
    else:
        lines = [t("tree.delete.ask", name=name)]
    if unsaved:
        lines.append(tn("tree.delete.unsaved", unsaved, n=unsaved))
    if wsl:
        lines.append(t("tree.delete.wsl"))
    return "\n".join(lines)
