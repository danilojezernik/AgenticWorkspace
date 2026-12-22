"""Dialogs: the shared window frame (`dialog_card`, `dialog_buttons`, `name_submit`, `file_list`), open project,
unsaved changes, closing a session, renaming a tab, closing the app, folder picker."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence

from nicegui import Client, app, run, ui

from agenticworkspace import settings
from agenticworkspace.chat import session as chats
from agenticworkspace.i18n import t
from agenticworkspace.projects import browse, service
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.ui.components import folder_browser, toast

_log = logging.getLogger("agenticworkspace.dialogs")
_picker = {"open": False}       # the system window is one per process (NiceGUI has one queue of window answers)


_MAX_FILES = 50


def dialog_card(title: str, *, size: str | None = "md", marker: str | None = None) -> tuple[ui.dialog, ui.card]:
    """An empty window with a title; add content with `with dialog, card:`, then `await dialog` or `dialog.open()`.
    `size`: width `aw-dialog--<size>` (`None` = default), `marker`: the card's mark.

    The card MUST be created inside the dialog: outside it, it would be drawn in the row of the button that opened the
    window, the dialog would be empty and would swallow clicks (the "New branch" window hung like that)."""
    with ui.dialog() as dialog, ui.card().classes(f"aw-dialog aw-dialog--{size}" if size else "aw-dialog") as card:
        ui.label(title).classes("aw-h2")
    if marker:
        card.mark(marker)
    return dialog, card


def dialog_buttons(dialog: ui.dialog, ok_label: str | None, ok_marker: str, *, cancel: str | None = None,
                   cancel_value: object = None) -> ui.button | None:
    """A compact row "Cancel" + (optionally) one primary button; returns the primary button (without `on_click`).
    `cancel`: the cancel button's label (default "Cancel")."""
    with ui.row().classes("aw-dialog-actions"):
        ui.button(t("common.cancel") if cancel is None else cancel, color=None,
                  on_click=lambda: dialog.submit(cancel_value)) \
            .classes("aw-btn aw-btn--sm").props("flat no-caps")
        if ok_label is None:
            return None
        return ui.button(ok_label, color=None).classes("aw-btn aw-btn--pri aw-btn--sm").props("no-caps") \
            .mark(ok_marker)


def file_list(paths: Sequence[str], limit: int = _MAX_FILES) -> ui.column:
    """A list of paths in the mono font; above `limit` only the first ones and "… and N more"."""
    with ui.column().classes("aw-filelist") as col:
        for p in paths[:limit]:
            ui.label(p).classes("aw-mono aw-note")
        if len(paths) > limit:
            ui.label(t("dialogs.more", n=len(paths) - limit)).classes("aw-note")
    return col


def name_submit(dialog: ui.dialog, field: ui.input, err: ui.label, ok: ui.button,
                action: Callable[[str], Awaitable[str | None]], *,
                unchanged: str | None = None, empty: str | None = None) -> Callable[[], Awaitable[None]]:
    """Confirming a name field: an error from `action` stays in the window; while waiting another Enter does nothing and
    the window cannot be closed (a cancel would return None although the action succeeds — the UI would not refresh). A
    name equal to `unchanged` closes the window quietly (None) without calling `action`. `empty`: the error for an empty
    field (default "Enter a branch name.")."""
    busy = {"on": False}

    async def submit() -> None:
        if busy["on"]:
            return
        name = (field.value or "").strip()
        if not name:
            err.set_text(t("dialogs.branch_name_empty") if empty is None else empty)
            return
        if name == unchanged:
            dialog.submit(None)
            return
        busy["on"] = True
        buttons = [b for b in dialog.descendants() if isinstance(b, ui.button)]
        for b in buttons:
            b.disable()
        dialog.props(add="persistent")
        try:
            problem = await action(name)
        finally:
            busy["on"] = False
            dialog.props(remove="persistent")
            for b in buttons:
                b.enable()
        if problem:
            err.set_text(problem)
            return
        dialog.submit(name)

    return submit


def open_url(project_id: int) -> str:
    return f"/work?project={project_id}"


async def pick_folder(start: str | None = None) -> str | None:
    """Folder picker for "Browse…": in the real window the Windows system dialog (users find their way better in
    Explorer).

    The initial folder is `start` or its nearest existing parent, otherwise home. A second click while the window is
    opening or open is ignored. In browser mode, in tests and when the call fails the app's own picker opens; an error
    inside the pywebview window is caught and returned as a cancel. Returns a path or `None` (cancel)."""
    window = app.native.main_window
    if window is None:
        return await folder_browser.pick(start)
    if _picker["open"]:
        return None
    _picker["open"] = True
    try:
        import webview

        directory = await run.io_bound(browse.start_dir, start) or ""     # a WSL path may wake the distribution
        picked = await window.create_file_dialog(webview.FileDialog.FOLDER, directory=directory)
    except Exception:
        _log.exception("cannot open the system folder picker")
        return await folder_browser.pick(start)
    finally:
        _picker["open"] = False
    return picked[0] if picked else None


async def open_recent(project) -> None:
    try:
        ctx = await run.io_bound(service.open_project, project.path, env_kind=project.env_kind,
                                 wsl_distro=project.wsl_distro)
    except ValueError as exc:
        toast.notify(str(exc), type="warning")
        return
    ui.navigate.to(open_url(ctx.id))


def open_project_dialog() -> None:
    dialog, card = dialog_card(t("dialogs.open_project.title"), size="lg")
    with dialog, card:
        ui.label(t("dialogs.open_project.help")).classes("aw-note")
        with ui.row().classes("aw-field-row"):          # "Browse…" next to the field it fills
            path_input = ui.input(t("dialogs.open_project.path"), placeholder=t("dialogs.open_project.placeholder")) \
                .props("outlined dense autofocus spellcheck=false hide-bottom-space") \
                .classes("aw-field-grow aw-input--mono").mark("open-path")
            ui.button(t("common.browse"), icon="folder_open", color=None, on_click=lambda: browse_folder()) \
                .classes("aw-btn").props("no-caps").mark("open-browse")
        error_label = ui.label().classes("aw-error-text")
        env_label = ui.label().classes("aw-note")

        def update_env() -> None:
            kind, distro = service.suggest_env(path_input.value or "")
            env_label.set_text(t("dialogs.open_project.env_wsl", distro=distro) if kind == "wsl"
                            else t("dialogs.open_project.env_windows"))

        path_input.on_value_change(lambda _: update_env())

        async def browse_folder() -> None:
            chosen = await pick_folder(path_input.value)
            if chosen:
                path_input.set_value(chosen)

        async def submit() -> None:
            error_label.set_text("")
            try:
                ctx = await run.io_bound(service.open_project, path_input.value or "")
            except ValueError as exc:
                error_label.set_text(str(exc))
                return
            dialog.close()
            ui.navigate.to(open_url(ctx.id))

        path_input.on("keydown.enter", submit)
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
            ui.button(t("common.open"), color=None, on_click=submit).classes("aw-btn aw-btn--pri").props("no-caps")
    dialog.open()


async def confirm_unsaved(name: str, text: str | None = None) -> str:
    """Return `save` | `discard` | `cancel`."""
    dialog, card = dialog_card(t("dialogs.unsaved.title"), marker="unsaved-window")
    with dialog, card:
        ui.label(text or t("dialogs.unsaved.text", name=name))
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit("cancel")) \
                .classes("aw-btn").props("no-caps").mark("unsaved-cancel")
            ui.button(t("dialogs.unsaved.discard"), color=None, on_click=lambda: dialog.submit("discard")) \
                .classes("aw-btn").props("no-caps").mark("unsaved-discard")
            ui.button(t("common.save"), color=None, on_click=lambda: dialog.submit("save")) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("unsaved-save")
    result = await dialog
    dialog.delete()
    return result or "cancel"


async def confirm_close_session(title: str, env_label: str) -> bool:
    """Closing a tab with an active session: a confirmation (the process ends)."""
    dialog, card = dialog_card(t("dialogs.session.title"), size=None)
    with dialog, card:
        ui.label(t("dialogs.session.running", title=title))
        ui.label(t("dialogs.session.env", env=env_label)).classes("aw-note")
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(False)) \
                .classes("aw-btn").props("no-caps")
            ui.button(t("dialogs.session.end"), color=None, on_click=lambda: dialog.submit(True)) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("end-process")
    result = bool(await dialog)
    dialog.delete()                       # the old dialog must not stay on the page (duplicated markers)
    return result


async def rename_session(current: str) -> str | None:
    """Renaming a session tab; `None` = cancel, an empty name = automatic name."""
    dialog, card = dialog_card(t("dialogs.rename.title"), size=None)
    with dialog, card:
        field = ui.input(t("dialogs.rename.label"), value=current).props("outlined dense autofocus maxlength=40") \
            .classes("w-full").mark("tab-name")
        ui.label(t("dialogs.rename.hint")).classes("aw-note")
        field.on("keydown.enter", lambda: dialog.submit(field.value or ""))
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(None)) \
                .classes("aw-btn").props("no-caps")
            ui.button(t("common.rename"), color=None, on_click=lambda: dialog.submit(field.value or "")) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("rename-confirm")
    result = await dialog
    dialog.delete()
    return result


# --- closing the app (× on the window) --------------------------------------------------------------------------
# Unsaved files per client (`client.id` → a function returning the names); the workspace screen registers them.
UNSAVED: dict[str, Callable[[], list[str]]] = {}
CLOSE_JS = "window.pywebview && window.pywebview.api && window.pywebview.api.aw_close_confirm()"
_asking: set[str] = set()                 # clients with an open question (a double click on × = one window)


def running_sessions() -> list[str]:
    """Titles of the sessions that closing would interrupt — the same rule as when closing a tab (`TerminalDock.close`,
    `CentreTabs.close_chat`): an agent's session, a terminal the user already typed into, or a chat that is answering;
    the "do not ask" setting applies here too."""
    if settings.get("terminal.on_close") != "ask":
        return []
    sessions = [s.title for s in term_manager.get().active() if s.kind == "agent" or s.touched]
    return sessions + [c.title for c in chats.get().all() if c.active]


def unsaved_files() -> list[str]:
    names: list[str] = []
    for client_id, collect in list(UNSAVED.items()):
        client = Client.instances.get(client_id)
        if client is None or not client.has_socket_connection:
            continue                      # the page was left (navigation); its draft is already saved
        try:
            names.extend(collect())
        except Exception:                 # the client is going away — that must not stop the closing
            continue
    return names


def _forget_deleted_clients() -> None:
    """Entries of deleted clients (the page vanished during an open question or while the screen was being built) do not
    stay."""
    _asking.intersection_update(Client.instances)
    for client_id in [c for c in UNSAVED if c not in Client.instances]:
        UNSAVED.pop(client_id, None)


def close_window() -> None:
    """Confirm the closing to the window (subprocess, `close_guard`)."""
    ui.run_javascript(CLOSE_JS)


async def request_quit() -> None:
    """The user clicked × on the window. Without running sessions and unsaved files the app closes at once."""
    client_id = ui.context.client.id
    _forget_deleted_clients()
    if client_id in _asking:
        return
    try:
        sessions, unsaved = running_sessions(), unsaved_files()
    except Exception:                     # the state cannot be determined: ask without the lists, do not stay silent
        sessions, unsaved, unknown = [], [], True
    else:
        unknown = False
    if not sessions and not unsaved and not unknown:
        close_window()
        return
    _asking.add(client_id)
    try:
        confirmed = await confirm_quit(sessions, unsaved)
    finally:
        _asking.discard(client_id)
    if confirmed:
        close_window()


def _name_list(names: list[str], limit: int = 6) -> None:
    with ui.element("ul").classes("aw-quit-list"):
        for name in names[:limit]:
            with ui.element("li"):
                ui.label(name)
        if len(names) > limit:
            with ui.element("li"):
                ui.label(t("dialogs.more", n=len(names) - limit)).classes("aw-note")


async def confirm_quit(sessions: list[str], unsaved: list[str]) -> bool:
    dialog, card = dialog_card(t("dialogs.quit.title"), marker="quit-window")
    with dialog, card:
        if sessions:
            ui.label(t("dialogs.quit.sessions"))
            _name_list(sessions)
        if unsaved:
            ui.label(t("dialogs.quit.unsaved"))
            _name_list(unsaved)
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(False)) \
                .classes("aw-btn").props("no-caps autofocus").mark("quit-cancel")
            ui.button(t("dialogs.quit.confirm"), color=None, on_click=lambda: dialog.submit(True)) \
                .classes("aw-btn aw-btn--pri").props("no-caps").mark("quit-confirm")
    result = bool(await dialog)
    dialog.delete()
    return result
