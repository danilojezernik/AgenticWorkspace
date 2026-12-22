"""Settings in a modal window (modelled on JetBrains Settings, DESIGN §4.8): search, areas on the left, rows on the
right.

Every change is saved at once (SQLite); theme, density, font size and panels apply without reloading the page (the
`on_applied` call), so the window does not leave the workspace. The route `/settings` stays as a redirect to the start
screen with the window open.
"""
from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from nicegui import run, ui
from starlette.responses import RedirectResponse

from agenticworkspace import autostart, events, settings
from agenticworkspace._studio import update
from agenticworkspace.core import proc, tools
from agenticworkspace.i18n import t
from agenticworkspace.ui.components import dialogs, permissions_area, theme, toast

# area → (catalog key of its name, icon); the names are translated when shown
AREA_LABELS = {
    "general": ("settings.area.general", "palette"),
    "projects": ("settings.area.projects", "folder"),
    "git": ("settings.area.git", "merge"),
    "github": ("settings.area.github", "link"),
    "agent": ("settings.area.agent", "smart_toy"),
    permissions_area.AREA: ("settings.area.permissions", "verified_user"),
    "terminal": ("settings.area.terminal", "terminal"),
    "advanced": ("settings.area.advanced", "build"),
}
AREA_NOTES = {          # catalog keys, except the permissions note (its own group)
    "git": "settings.note.git", "agent": "settings.note.agent", "advanced": "settings.note.advanced",
}
ENV_KEY = "windows"
# changes the window applies at once (the page does not reload); the rest apply on next use
LOOK_KEYS = ("ui.theme", "ui.density", "ui.font_size", "ui.code_font", "chat.width", "chat.activity")
PANEL_PREFIX = "ui.panel."
UPDATES_LABEL = "settings.updates"       # catalog key

OnApplied = Callable[[str], "Awaitable[None] | None"]


def _env_key(defn: settings.SettingDef) -> str | None:
    return ENV_KEY if defn.scope == settings.ENV else None


def matches(defn: settings.SettingDef, query: str) -> bool:
    """Search: a case-insensitive substring in the name, description, key or area name."""
    q = query.strip().lower()
    if not q:
        return True
    area = t(AREA_LABELS[defn.area][0]) if defn.area in AREA_LABELS else ""
    return any(q in text.lower() for text in (defn.label, defn.help, defn.key, area))


def search(query: str) -> dict[str, list[settings.SettingDef]]:
    """Matches per area (areas in the order of the list on the left); empty areas are left out."""
    out: dict[str, list[settings.SettingDef]] = {}
    for area in AREA_LABELS:
        hits = [d for d in settings.visible(area) if matches(d, query)]
        if hits:
            out[area] = hits
    return out


def _updates_available() -> bool:
    return callable(getattr(update, "set_enabled", None)) and callable(getattr(update, "enabled", None))


class SettingsDialog:
    """Modal window; `project_id` enables settings with the "Project" scope (otherwise they are read only)."""

    def __init__(self, *, on_applied: OnApplied | None = None, project_id: int | None = None,
                 area: str = "general") -> None:
        self.on_applied = on_applied
        self.project_id = project_id
        self.area = area if area in AREA_LABELS else "general"
        self.query = ""
        self._shells: dict[str, str] | None = None
        self._shell_select: ui.select | None = None
        with theme.attrs(ui.dialog(), {"aria-label": t("settings.title")}) as self.dialog, \
                ui.card().classes("aw-dialog aw-setdlg aw-window").mark("settings-window"):
            with ui.element("div").classes("aw-setdlg-head"):
                ui.icon("settings").classes("aw-setdlg-ic")
                ui.label(t("settings.title")).classes("aw-h2")
                ui.element("div").classes("flex-1")
                close = ui.button(icon="close", color=None, on_click=self.dialog.close) \
                    .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat") \
                    .tooltip(t("settings.close_tooltip")).mark("settings-close")
                theme.attrs(close, {"aria-label": t("settings.close_aria")})
            with ui.element("div").classes("aw-setdlg-body"):
                with ui.column().classes("aw-setdlg-side gap-0"):
                    self.search_box = ui.input(placeholder=t("settings.search"),
                                               on_change=lambda e: self._set_query(e.value or "")) \
                        .props("dense outlined clearable autofocus") \
                        .classes("aw-input aw-setdlg-search").mark("settings-search")
                    theme.attrs(self.search_box, {"aria-label": t("settings.search")})
                    with self.search_box.add_slot("prepend"):
                        ui.icon("search")
                    self.nav = theme.attrs(ui.column().classes("aw-setdlg-nav gap-0").props("role=tablist"),
                                           {"aria-label": t("settings.areas_aria")})
                self.main = ui.column().classes("aw-setdlg-main gap-0").props("role=region") \
                    .mark("settings-content")
            with ui.element("div").classes("aw-setdlg-foot"):
                with ui.row().classes("aw-setdlg-saved no-wrap items-center").props('aria-live="polite"'):
                    self.saved_icon = ui.icon("check").classes("aw-setdlg-saved-ic")
                    self.saved_icon.set_visibility(False)
                    self.saved = ui.label(t("settings.saved_hint")).mark("settings-saved")
                ui.element("div").classes("flex-1")
                ui.button(t("common.close"), color=None, on_click=self.dialog.close).classes("aw-btn").props("no-caps")
        self.dialog.on_value_change(lambda e: None if e.value else self.dialog.delete())
        self._render()

    def open(self) -> None:
        self.dialog.open()

    # --- drawing --------------------------------------------------------------------------------------------------
    def _set_query(self, value: str) -> None:
        self.query = value
        self._render()

    def _show_area(self, area: str) -> None:
        self.area = area
        if self.query:
            self.query = ""
            self.search_box.set_value("")        # fires `_set_query` → drawing
        else:
            self._render()

    def _render(self) -> None:
        hits = search(self.query) if self.query.strip() else None
        perm_hits = permissions_area.search_hits(self.query, self.project_id) if hits is not None else []
        perm_area = hits is not None and (bool(perm_hits) or permissions_area.matches_area(self.query))
        self.nav.clear()
        with self.nav:
            for key, (label_key, icon) in AREA_LABELS.items():
                if hits is not None and key not in hits and not (key == permissions_area.AREA and perm_area):
                    continue
                on = hits is None and key == self.area
                with ui.element("div").classes("aw-row aw-setdlg-area" + (" aw-row--on" if on else "")) \
                        .props(f"role=tab tabindex=0 aria-selected={'true' if on else 'false'}") \
                        .mark(f"settings-area:{key}") as row:
                    ui.icon(icon)
                    ui.label(t(label_key)).classes("aw-name flex-1")
                    if hits is not None:
                        n = len(perm_hits) if key == permissions_area.AREA else len(hits[key])
                        ui.label(str(n)).classes("aw-gtree-n")
                    row.on("click", lambda _e, k=key: self._show_area(k))
                    row.on("keydown.enter", lambda _e, k=key: self._show_area(k))
        self.main.clear()
        with self.main:
            if hits is None:
                self._area(self.area)
            elif not hits and not perm_area:
                theme.empty("search_off", t("settings.no_results", query=self.query.strip()))
            else:
                for area in AREA_LABELS:
                    perm = area == permissions_area.AREA and perm_area
                    if area not in hits and not perm:
                        continue
                    self._group(area)
                    if perm:
                        self._permission_hits(perm_hits)
                    for defn in hits.get(area, ()):
                        self._row(defn)

    def _group(self, area: str) -> None:
        label_key, icon = AREA_LABELS[area]
        with ui.row().classes("aw-setdlg-group no-wrap"):
            ui.icon(icon)
            ui.label(t(label_key))

    def _permission_hits(self, rules: list[str]) -> None:
        """Search matches in the permission rules: the rule text and the path to its area (editing is there)."""
        for rule in rules:
            ui.label(rule).classes("aw-mono aw-perm-rule aw-perm-ro")
        ui.button(t("settings.open_permissions"), color=None, on_click=lambda: self._show_area(permissions_area.AREA)) \
            .classes("aw-btn aw-btn--sm").props("flat no-caps").mark("permissions-open")

    def _area(self, area: str) -> None:
        label_key, _icon = AREA_LABELS[area]
        ui.label(t(label_key)).classes("aw-h2 aw-setdlg-title").mark("settings-title")
        note = t(permissions_area.NOTE) if area == permissions_area.AREA else t(AREA_NOTES[area]) \
            if area in AREA_NOTES else ""
        if note:
            ui.label(note).classes("aw-note aw-setdlg-note")
        for defn in settings.visible(area):
            self._row(defn)
        if area == permissions_area.AREA:
            permissions_area.PermissionsArea(self.project_id, self._mark_note)
        if area == "general":
            self._updates_row()
        if area == "advanced":
            self._advanced()

    # --- setting row -------------------------------------------------------------------------------------------------
    def _value(self, defn: settings.SettingDef) -> Any:
        if defn.scope == settings.PROJECT:
            return defn.default if self.project_id is None else settings.get(defn.key, project_id=self.project_id)
        return settings.get(defn.key, env_key=_env_key(defn))

    def _row(self, defn: settings.SettingDef) -> None:
        locked = defn.scope == settings.PROJECT and self.project_id is None
        with ui.element("div").classes("aw-set-row").mark(f"setting:{defn.key}"):
            with ui.element("div").classes("aw-set-label"):
                ui.label(defn.label).classes("aw-set-name")
                if defn.help:
                    ui.label(defn.help).classes("aw-note")
                meta = ui.row().classes("aw-set-meta")
            with ui.element("div").classes("aw-set-ctl"):
                control = self._control(defn, self._value(defn), locked, lambda v: self._save(defn, v, meta))
        self._meta(meta, defn, None, locked)
        if defn.key == "terminal.shell":
            self._shell_select = control                # options arrive after shell detection (background)
            ui.timer(0.01, self._load_shells, once=True)

    def _meta(self, meta: ui.row, defn: settings.SettingDef, error: str | None, locked: bool = False) -> None:
        meta.clear()
        value = self._value(defn)
        with meta:
            theme.tag(t(settings.SCOPE_LABELS[defn.scope]))
            ui.label(t("settings.default_value", value=defn.label_for(defn.default) or "—")).classes("aw-num")
            if locked:
                ui.label(t("settings.project_only"))
            elif value != defn.default:
                default = defn.label_for(defn.default) or t("settings.empty")
                reset = ui.button(t("settings.reset"), color=None, on_click=lambda: self._reset(defn)) \
                    .classes("aw-set-reset").props("flat dense no-caps") \
                    .tooltip(t("settings.reset_tooltip", value=default)).mark(f"reset:{defn.key}")
                theme.attrs(reset, {"aria-label": t("settings.reset_aria", label=defn.label)})
            if error:
                ui.label(error).classes("aw-error-text aw-set-err").props("role=alert")

    def _control(self, defn: settings.SettingDef, value: Any, locked: bool,
                 save: Callable[[Any], Awaitable[None]]) -> ui.element:
        if defn.type == "bool":
            el = ui.switch(value=value, on_change=lambda e: save(e.value))
            theme.attrs(el, {"aria-label": defn.label})
        elif defn.type == "int":
            el = ui.number(value=value, min=defn.min, max=defn.max, step=1, precision=0, format="%d",
                           on_change=lambda e: None if e.value is None else save(e.value)) \
                .props("outlined dense").classes("aw-input")
            if defn.min is not None and defn.max is not None:
                el.props(f"hint='{defn.min}–{defn.max}' hide-bottom-space")     # numbers, without quotes
        elif defn.type == "choice" or defn.key == "terminal.shell":
            options = dict(defn.options) or {str(value): str(value)}
            el = ui.select(options, value=value, on_change=lambda e: save(e.value)) \
                .props("outlined dense options-dense").classes("aw-input")
        else:
            # debounce: the text is saved and applied after a pause, not on every key (the font would otherwise
            # re-measure all open terminals on every character)
            el = ui.input(value=value, on_change=lambda e: save(e.value or "")) \
                .props("outlined dense debounce=600").classes("aw-input aw-input--mono")
        if defn.type != "bool":
            theme.attrs(el, {"aria-label": defn.label})
        if locked:
            el.disable()
        return el

    async def _save(self, defn: settings.SettingDef, value: Any, meta: ui.row) -> None:
        try:
            if defn.scope == settings.PROJECT:
                if self.project_id is None:
                    raise ValueError(t("settings.error.open_project"))
                settings.set(defn.key, value, project_id=self.project_id)
            else:
                settings.set(defn.key, value, env_key=_env_key(defn))
        except ValueError as exc:
            self._meta(meta, defn, str(exc))
            return
        if defn.key == "startup.at_login":
            try:
                (autostart.enable if value else autostart.disable)()
            except OSError as exc:
                toast.notify(t("settings.autostart_failed", error=exc), type="negative")
        events.publish("settings.changed", key=defn.key)      # e.g. open terminals take the font at once
        self._meta(meta, defn, None)
        self._mark_saved(defn.label)
        await self._apply(defn.key)

    async def _reset(self, defn: settings.SettingDef) -> None:
        if defn.scope == settings.PROJECT:
            settings.reset(defn.key, project_id=self.project_id)
        else:
            settings.reset(defn.key, env_key=_env_key(defn))
        if defn.key == "startup.at_login":
            try:
                autostart.disable() if not defn.default else autostart.enable()
            except OSError as exc:
                toast.notify(t("settings.autostart_failed", error=exc), type="negative")
        events.publish("settings.changed", key=defn.key)
        self._mark_saved(defn.label, reset=True)
        self._render()
        await self._apply(defn.key)

    def _mark_saved(self, label: str, *, reset: bool = False) -> None:
        self._mark_note(t("settings.reset_done" if reset else "settings.saved", label=label))

    def _mark_note(self, text: str) -> None:
        """Footer after a saved change (also "Removed: …" in the Permissions area)."""
        self.saved_icon.set_visibility(True)
        self.saved.set_text(text)

    async def _apply(self, key: str) -> None:
        if key not in LOOK_KEYS and not key.startswith(PANEL_PREFIX):
            return
        if self.on_applied is None:
            if key in LOOK_KEYS:
                ui.navigate.reload()
            return
        result = self.on_applied(key)
        if inspect.isawaitable(result):
            await result

    async def _load_shells(self) -> None:
        if self._shells is None:
            self._shells = await _shells()
        select = self._shell_select
        if select is not None and not select.is_deleted:
            select.set_options(self._shells, value=settings.get("terminal.shell"))

    # --- special rows -----------------------------------------------------------------------------------------------
    def _updates_row(self) -> None:
        if not _updates_available():
            return          # development environment: the switch is hidden
        enabled, set_enabled = update.enabled, update.set_enabled
        with ui.element("div").classes("aw-set-row").mark("setting:updates"):
            with ui.element("div").classes("aw-set-label"):
                ui.label(t(UPDATES_LABEL)).classes("aw-set-name")
                with ui.row().classes("aw-set-meta"):
                    theme.tag(t(settings.SCOPE_LABELS[settings.APP]))
                    ui.label(t("settings.default_value", value=t("common.on")))
            with ui.element("div").classes("aw-set-ctl"):
                theme.attrs(ui.switch(value=bool(enabled()), on_change=lambda e: set_enabled(e.value)),
                            {"aria-label": t(UPDATES_LABEL)})

    def _advanced(self) -> None:
        async def detect() -> None:
            output.clear()
            with output:
                for _ in range(2):
                    ui.element("div").classes("aw-skel")
            result = await run.io_bound(tools.detect_all, proc.get_runner())
            output.clear()
            with output:
                for label, infos in result.values():
                    ui.label(t("settings.tools.environment", name=label)).classes("aw-setdlg-group")
                    for info in infos:
                        with ui.row().classes("aw-row no-wrap"):
                            ui.icon("check_circle" if info.found else "error_outline") \
                                .classes("aw-ok-ic" if info.found else "aw-warn-ic")
                            ui.label(info.name).classes("aw-set-tool")
                            ui.label(info.path or t("settings.tools.not_found")).classes("aw-path flex-1")
                            ui.label(info.version or "").classes("aw-mono aw-note")

        with ui.element("div").classes("aw-set-row"):
            with ui.element("div").classes("aw-set-label"):
                ui.label(t("settings.tools.title")).classes("aw-set-name")
                ui.label(t("settings.tools.help")).classes("aw-note")
            with ui.element("div").classes("aw-set-ctl"):
                ui.button(t("settings.tools.detect"), icon="refresh", color=None, on_click=detect) \
                    .classes("aw-btn").props("no-caps").mark("settings-detect")
        output = ui.column().classes("w-full gap-0")

        async def reset_all() -> None:
            dialog, card = dialogs.dialog_card(t("settings.reset_all.title"))
            with dialog, card:
                ui.label(t("settings.reset_all.confirm")).classes("aw-measure")
                with ui.row().classes("aw-dialog-actions"):
                    ui.button(t("common.cancel"), color=None, on_click=lambda: dialog.submit(False)) \
                        .classes("aw-btn").props("no-caps autofocus")
                    ui.button(t("settings.reset"), color=None, on_click=lambda: dialog.submit(True)) \
                        .classes("aw-btn aw-btn--danger").props("no-caps").mark("confirm")
            ok = bool(await dialog)
            dialog.delete()
            if not ok:
                return
            settings.reset_app()
            try:        # the autostart entry must follow the default value
                (autostart.enable if settings.SETTINGS["startup.at_login"].default else autostart.disable)()
            except OSError as exc:
                toast.notify(t("settings.autostart_failed", error=exc), type="negative")
            for key in settings.SETTINGS:
                events.publish("settings.changed", key=key)
            if self.on_applied is None:
                ui.navigate.reload()            # no in-place apply: one reload for everything
                return
            for key in (*LOOK_KEYS, PANEL_PREFIX):  # before _render: it deletes the button whose context we run in
                await self._apply(key)
            self._mark_saved(t("settings.all_app_settings"), reset=True)
            self._render()

        with ui.element("div").classes("aw-set-danger"):
            ui.label(t("settings.reset_all.action")).classes("aw-set-name")
            ui.label(t("settings.reset_all.help")).classes("aw-note")
            ui.button(t("settings.reset_all.action"), icon="restart_alt", color=None, on_click=reset_all) \
                .classes("aw-btn aw-btn--danger").props("no-caps").mark("settings-reset-all")


def open_settings(*, on_applied: OnApplied | None = None, project_id: int | None = None,
                  area: str = "general") -> SettingsDialog:
    """Open the Settings window (one instance per call; deleted on close)."""
    dlg = SettingsDialog(on_applied=on_applied, project_id=project_id, area=area)
    dlg.open()
    return dlg


async def _shells() -> dict[str, str]:
    found = await run.io_bound(tools.detect_all, proc.get_runner())
    options = {"powershell": "PowerShell", "pwsh": "PowerShell 7", "cmd": t("settings.shell.cmd")}
    result: dict[str, str] = {}
    for key, (label, infos) in found.items():
        for info in infos:
            if info.found and key == "windows" and info.id in options:
                result[info.id] = options[info.id]
        if key != "windows":
            result[key] = f"WSL: {label}"
    current = settings.get("terminal.shell")
    result.setdefault(current, current)
    return result


def register() -> None:
    @ui.page("/settings")
    def settings_route():
        """Old route: settings are a window now — the start screen opens it itself."""
        return RedirectResponse("/?settings_dialog=1")
