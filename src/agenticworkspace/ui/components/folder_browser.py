"""In-app folder picker (DESIGN §4.9): places on the left (home folder, drives, WSL distributions), subfolders on the
right.

Fallback for `dialogs.pick_folder`: in the real window "Browse…" opens the Windows system dialog, this picker only in
browser mode, tests and when the system dialog call fails. It only reads the disk; the chosen path goes back to the
caller.
"""
from __future__ import annotations

import os
import time

from nicegui import run, ui

from agenticworkspace.core import proc
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects import browse

_ICON = {"home": "folder_open", "drive": "storage", "wsl": "terminal"}
_CLICK_PAUSE = 0.4               # s: a double click's second click must not open a subfolder of the new list


def _keys(row: ui.element, action) -> None:
    """The row is `role=button`: Enter and Space trigger it (Space must not scroll the list)."""
    row.on("keydown.enter", action)
    row.on("keydown.space.prevent", action)


async def pick(start: str | None = None, title: str | None = None) -> str | None:
    """Opens the picker and waits for a choice (`title` defaults to "Choose folder"). Returns the path or `None`
    (cancel)."""
    state: dict = {"path": "", "token": 0, "click_after": 0.0}

    with ui.dialog() as dialog, ui.card().classes("aw-dialog aw-fb").mark("folder-picker"):
        ui.label(t("folder_browser.title") if title is None else title).classes("aw-h2")
        with ui.element("div").classes("aw-fb-body"):
            places = ui.column().classes("aw-fb-places gap-0").props("role=navigation")
            places.props.update({"aria-label": t("folder_browser.places_aria")})
            with ui.column().classes("aw-fb-main gap-0"):
                with ui.row().classes("aw-fb-bar no-wrap"):
                    up_btn = ui.button(icon="arrow_upward", color=None).classes("aw-btn aw-btn--icon") \
                        .props("flat").mark("picker-up").tooltip(t("folder_browser.parent"))
                    up_btn.props.update({"aria-label": t("folder_browser.parent")})
                    path_field = ui.input().props("outlined dense").classes("aw-fb-path").mark("picker-path")
                    path_field.props.update({"aria-label": t("folder_browser.path_aria")})
                entries = ui.column().classes("aw-fb-list gap-0").props('aria-live="polite"')
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(None)) \
                .classes("aw-btn").props("no-caps")
            choose_btn = ui.button(t("folder_browser.choose"), color=None).classes("aw-btn aw-btn--pri") \
                .props("no-caps")

    def make_row(name: str, target: str) -> ui.element:
        with ui.element("div").classes("aw-row aw-fb-row").props("tabindex=0 role=button") \
                .mark("picker-row") as row:
            ui.icon("folder")
            ui.label(name).classes("aw-name")
        row.on("click", lambda: click(target))
        _keys(row, lambda: go(target, focus=True))
        return row

    async def click(target: str) -> None:
        if time.monotonic() >= state["click_after"]:
            await go(target)

    async def go(target: str, *, wsl: bool = False, initial: bool = False, focus: bool = False) -> None:
        """Opens a folder. `focus`: the keyboard triggered it on a row that will disappear, so the new list gets the
        focus."""
        state["token"] += 1
        token = state["token"]
        state["path"] = ""           # no folder is selected while loading: "Choose" must not return the previous one
        choose_btn.disable()
        entries.clear()
        with entries:
            for _ in range(4):
                ui.element("div").classes("aw-skel aw-fb-skel")
        try:
            if initial:
                target = await run.io_bound(browse.start_dir, target)
            if wsl:      # starting a distribution can take a few seconds
                target = await run.io_bound(browse.wsl_start, target)
            listing = await run.io_bound(browse.listing, target)
        except Exception as exc:     # the error shows in the list, the skeleton must not stay
            listing = browse.Listing(target, None, error=t("folder_browser.open_failed", error=exc))
        if dialog.is_deleted or token != state["token"]:  # dialog closed or another folder opened meanwhile
            return
        state["path"] = "" if listing.error else listing.path
        state["parent"] = listing.parent
        path_field.set_value(listing.path)
        up_btn.set_enabled(listing.parent is not None)
        choose_btn.enable()              # also on error: the user fixes the path and clicks ("confirm" opens it first)
        entries.clear()
        with entries:
            if listing.error:
                ui.label(listing.error).classes("aw-error-text aw-fb-note").props("role=alert")
            elif not listing.dirs:
                ui.label(t("folder_browser.no_subfolders")).classes("aw-note aw-fb-note")
            rows = [make_row(name, os.path.join(listing.path, name)) for name in listing.dirs]
            if listing.more:
                ui.label(tn("folder_browser.more", listing.more)).classes("aw-note aw-fb-note")
        state["click_after"] = time.monotonic() + _CLICK_PAUSE
        if focus:                    # the first subfolder, otherwise the path field (empty folder or error)
            (rows[0] if rows else path_field).run_method("focus")

    async def go_up() -> None:
        if state.get("parent"):
            await go(state["parent"])

    async def confirm() -> None:
        typed = (path_field.value or "").strip()
        if typed != state["path"]:      # typed but not opened yet: show it first, not the old folder
            await go(typed)
        elif state["path"]:
            dialog.submit(state["path"])

    up_btn.on_click(go_up)
    choose_btn.on_click(confirm)
    path_field.on("keydown.enter", lambda: go(path_field.value or ""))

    async def load_places() -> None:
        found = await run.io_bound(browse.places, proc.get_runner())
        with places:
            for place in found or []:
                with ui.element("div").classes("aw-row aw-fb-row").props("tabindex=0 role=button") as row:
                    ui.icon(_ICON[place.kind])
                    ui.label(place.label).classes("aw-name")
                row.on("click", lambda m=place: go(m.path, wsl=m.kind == "wsl"))
                _keys(row, lambda m=place: go(m.path, wsl=m.kind == "wsl", focus=True))
            if not any(place.kind == "wsl" for place in found or []):
                ui.label(t("folder_browser.wsl_missing")).classes("aw-note aw-fb-note")

    dialog.open()
    ui.timer(0, load_places, once=True)
    ui.timer(0, lambda: go(start or "", initial=True), once=True)  # the path is checked in a thread, not in the loop
    try:
        return await dialog
    finally:
        dialog.delete()               # otherwise the elements pile up on every "Browse…"
