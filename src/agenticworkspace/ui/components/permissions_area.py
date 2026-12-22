"""Settings → Permissions (DESIGN §4.8, C1): "allow" rules for Claude Code in the project's personal settings
(`.claude/settings.local.json`) and in the settings of all projects (`~/.claude/settings.json`). Removal at once,
without confirmation; adding and cleaning up exact rules in dialogs. Reading and writing through `chat.permissions`.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from nicegui import background_tasks, run, ui

from agenticworkspace.chat import permissions as perms
from agenticworkspace.chat import trust
from agenticworkspace.i18n import t, tn
from agenticworkspace.models import Project
from agenticworkspace.projects import service
from agenticworkspace.ui.components import dialogs, theme, toast

log = logging.getLogger(__name__)

AREA = "permissions"
NOTE = "permissions.area.note"
# Claude Code 2.1.348 (tried 2026-12-16): the running session reads a changed file within a few seconds
APPLIES = "permissions.area.applies"
LOCKED = "permissions.area.locked"
WSL = "permissions.area.wsl"
UNTRUSTED = "permissions.area.untrusted"
EMPTY = "permissions.area.empty"
SHARED = "permissions.area.shared"
_KEYWORDS = ("dovoljenja", "pravila", "permissions", "rules", "claude code")  # sl-ok: aliases (sl, en)

OnSaved = Callable[[str], None]


def exact_note(n: int) -> str:
    """"N exact rules cover …" (plural forms of the interface language)."""
    return tn("permissions.area.exact_note", n)


def _windows_project(project_id: int | None) -> Project | None:
    project = service.get(project_id) if project_id is not None else None
    return project if project is not None and project.env_kind == "windows" else None


def matches_area(query: str) -> bool:
    q = query.strip().casefold()
    return bool(q) and any(q in text.casefold() for text in (*_KEYWORDS, t(NOTE)))


def search_hits(query: str, project_id: int | None) -> list[str]:
    """"Allow" rules (this project, then all projects) that contain the query; a query that matches the area's name or
    note → all rules. Synchronous (two small files)."""
    q = query.strip().casefold()
    if not q:
        return []
    project = _windows_project(project_id)
    rules = [*(perms.read(perms.local_path(project.path)).allow if project else ()),
             *perms.read(perms.user_path()).allow]
    rules = list(dict.fromkeys(rules))
    return rules if matches_area(q) else [r for r in rules if q in r.casefold()]


@dataclass(frozen=True)
class _State:
    project: Project | None         # open project (WSL too)
    trusted: bool
    local: perms.RuleFile | None    # None: no project or WSL
    shared: perms.RuleFile | None
    user: perms.RuleFile


def _load(project_id: int | None) -> _State:
    project = service.get(project_id) if project_id is not None else None
    windows = project is not None and project.env_kind == "windows"
    return _State(
        project=project,
        trusted=bool(windows and trust.trusted(project.id, project.path)),
        local=perms.read(perms.local_path(project.path)) if windows else None,
        shared=perms.read(perms.shared_path(project.path)) if windows else None,
        user=perms.read(perms.user_path()))


class PermissionsArea:
    """The area's content; `render` reads the files again and draws both sections into its container."""

    def __init__(self, project_id: int | None, on_saved: OnSaved) -> None:
        self.project_id = project_id
        self.on_saved = on_saved
        ui.label(t(APPLIES)).classes("aw-note aw-setdlg-note")
        self.box = ui.column().classes("aw-perm w-full gap-0")
        self.host = ui.element("div")       # dialogs: outside `box`, which `render` clears
        background_tasks.create(self.render(), name="permissions")

    async def render(self) -> None:
        state = await run.io_bound(_load, self.project_id)
        if self.box.is_deleted:
            return
        self.box.clear()
        with self.box:
            self._local(state)
            user_path = str(state.user.path)
            self._section("user", t("permissions.area.all_projects"), state.user, user_path, user_path)

    # --- sections ---------------------------------------------------------------------------------------------------
    def _local(self, state: _State) -> None:
        name = t("permissions.area.this_project_named", name=state.project.name) if state.project \
            else t("github.panel.this_project")
        if state.project is None or state.local is None:
            with self._head("local", name, ".claude/settings.local.json", None):
                ui.label(t(LOCKED if state.project is None else WSL)).classes("aw-note")
            return
        notes = () if state.trusted else (t(UNTRUSTED),)
        self._section("local", name, state.local, ".claude/settings.local.json", str(state.local.path), notes)
        shared = state.shared
        if shared is not None and (shared.allow or shared.error):
            self._readonly(t(SHARED), shared.allow, shared.error)

    def _head(self, scope: str, title: str, path_label: str, path_tip: str | None) -> ui.element:
        sec = ui.element("div").classes("aw-perm-sec w-full").mark(f"permissions-section:{scope}")
        with sec, ui.row().classes("aw-setdlg-group no-wrap"):
            ui.icon("folder" if scope == "local" else "workspaces")
            ui.label(title).classes("flex-1")
            path = ui.label(path_label).classes("aw-path aw-perm-path")
            if path_tip:
                path.tooltip(path_tip)
        return sec

    def _section(self, scope: perms.Scope, title: str, rf: perms.RuleFile, path_label: str, path_tip: str,
                 notes: tuple[str, ...] = ()) -> None:
        with self._head(scope, title, path_label, path_tip):
            for note in notes:
                ui.label(note).classes("aw-note aw-perm-note")
            if rf.error:
                ui.label(rf.error).classes("aw-error-text aw-perm-note").props("role=alert") \
                    .mark(f"permissions-error:{scope}")
                return
            exact = [r for r in rf.allow if _exact(r)]
            if exact:
                with ui.row().classes("aw-banner aw-banner--info no-wrap w-full aw-perm-banner"):
                    ui.icon("info")
                    ui.label(exact_note(len(exact))).classes("flex-1")
                    ui.button(t("permissions.area.clean_more"), color=None,
                              on_click=lambda: self._cleanup(scope, rf.path)) \
                        .classes("aw-btn aw-btn--sm").props("flat no-caps").mark(f"permissions-clear:{scope}")
            if not rf.allow:
                ui.label(t(EMPTY)).classes("aw-note aw-perm-note")
            for i, rule in enumerate(rf.allow):
                self._row(scope, i, rule, rf.path)
            ui.button(t("permissions.area.add_rule"), icon="add", color=None,
                      on_click=lambda: self._add(scope, rf.path)) \
                .classes("aw-btn aw-btn--sm aw-perm-add").props("flat no-caps").mark(f"permissions-add:{scope}")
            for key, rules in (("permissions.area.readonly_deny", rf.deny), ("permissions.area.readonly_ask", rf.ask)):
                if rules:
                    self._readonly(t(key, n=len(rules)), rules)

    def _row(self, scope: perms.Scope, i: int, text: str, path: Path) -> None:
        try:
            rule = perms.parse(text)
        except ValueError:
            rule = None
        with ui.row().classes("aw-perm-row no-wrap items-center w-full").mark(f"permission:{scope}:{i}"):
            ui.label(text).classes("aw-mono aw-perm-rule")
            if rule is not None and perms.is_exact(rule):
                theme.tag(t("permissions.area.tag_exact"), "scope").mark("permission-exact") \
                    .tooltip(perms.explain(rule, scope=scope))
            elif rule is not None and perms.is_broad(rule, scope=scope):
                theme.tag(t("permissions.area.tag_broad"), "wait").mark("permission-broad") \
                    .tooltip(perms.explain(rule, scope=scope))
            btn = ui.button(icon="close", color=None, on_click=lambda: self._remove(path, text)) \
                .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat") \
                .mark(f"permission-remove:{scope}:{i}")
            theme.attrs(btn, {"aria-label": t("permissions.area.remove_aria", rule=text)})
            btn.tooltip(t("permissions.area.remove"))

    def _readonly(self, title: str, rules: tuple[str, ...], error: str | None = None) -> None:
        ui.label(title).classes("aw-note aw-perm-ro-title")
        if error:
            ui.label(error).classes("aw-error-text aw-perm-note")
        for text in rules:
            ui.label(text).classes("aw-mono aw-perm-rule aw-perm-ro").mark("permission-read")

    # --- actions ----------------------------------------------------------------------------------------------------
    async def _remove(self, path: Path, rule: str) -> None:
        try:
            removed = await run.io_bound(perms.remove, path, rule)
        except perms.RulesError as e:
            toast.notify(str(e), "negative")
            return
        if removed:
            self.on_saved(t("permissions.area.removed", rule=rule))
        await self.render()

    def _dialog(self, title: str, marker: str) -> tuple[ui.dialog, ui.card]:
        with self.host:
            dialog, card = dialogs.dialog_card(title, size="xl", marker=marker)
        dialog.on_value_change(lambda e: None if e.value else dialog.delete())
        return dialog, card

    def _add(self, scope: perms.Scope, path: Path) -> None:
        """The "Add rule" dialog: a live explanation, a format error; a broad rule → a warning and "Add broad rule" in
        the style of a dangerous action (user decision 2026-12-16: allowed, with a warning). Only a rule whose
        classification (broad or not) the dialog has already shown is written."""
        dialog, card = self._dialog(t("permissions.area.add_rule"), "permission-dialog")
        with dialog, card:
            where = t("github.panel.this_project") if scope == "local" else t("permissions.area.all_projects")
            ui.label(f"{where} · {path}").classes("aw-path")
            field = ui.input(t("permissions.area.rule"), placeholder="Bash(npm test:*)") \
                .props("dense outlined autofocus autocomplete=off spellcheck=false") \
                .classes("aw-input aw-input--mono w-full").mark("permission-field")
            info = ui.label().classes("aw-note").props('aria-live="polite"').mark("permission-explain")
            err = ui.label().classes("aw-error-text").props("role=alert").mark("permission-error")
            ok = dialogs.dialog_buttons(dialog, t("permissions.area.add"), "permission-add-confirm")
        assert ok is not None
        ok.disable()
        shown = {"broad": False}        # what the dialog shows now (the warning and the "Add broad rule" button)

        def check() -> perms.Rule | None:
            info.set_text("")
            err.set_text("")
            text = field.value or ""
            rule: perms.Rule | None = None
            if text.strip():
                try:
                    rule = perms.parse(text)
                except ValueError as e:
                    err.set_text(str(e))
            broad = rule is not None and perms.is_broad(rule, scope=scope)
            if rule is not None:
                meaning = perms.explain(rule, scope=scope)
                info.set_text(t("permissions.area.broad_info", meaning=meaning) if broad else meaning)
            ok.set_text(t("permissions.area.add_broad") if broad else t("permissions.area.add"))
            if broad:
                ok.classes(add="aw-btn--danger", remove="aw-btn--pri")
            else:
                ok.classes(add="aw-btn--pri", remove="aw-btn--danger")
            ok.set_enabled(rule is not None)
            shown["broad"] = broad
            return rule

        async def submit() -> None:
            was_broad = shown["broad"]
            rule = check()
            # the input changed before the dialog showed whether the rule is broad → the user should see it first
            if rule is None or perms.is_broad(rule, scope=scope) != was_broad:
                return
            try:
                added = await run.io_bound(perms.add, path, rule.text)
            except perms.RulesError as e:
                err.set_text(str(e))
                return
            if not added:
                err.set_text(t("permissions.area.exists"))
                return
            warning = None
            if scope == "local" and self.project_id is not None:
                try:
                    warning = await run.io_bound(perms.exclude_local, service.context(self.project_id))
                except Exception:  # noqa: BLE001 — the rule is written; the Git exclusion goes to the log only
                    log.warning("Permissions: excluding the file from Git failed.", exc_info=True)
                    warning = t(perms.NOT_EXCLUDED)
            dialog.close()          # the dialog is deleted on close: the notice goes to the area's container
            self.on_saved(t("settings.saved", label=rule.text))
            if warning and not self.host.is_deleted:
                with self.host:
                    toast.notify(warning, "warning")
            await self.render()

        async def enter() -> None:
            rule = check()
            if rule is not None and not perms.is_broad(rule, scope=scope):      # broad only with an explicit click
                await submit()

        field.on_value_change(lambda _e: check())
        field.on("keydown.enter", enter)
        ok.on_click(submit)
        dialog.open()

    async def _cleanup(self, scope: perms.Scope, path: Path) -> None:
        """The "Clean up exact rules" dialog: for every exact rule its outcome (prefixes or remove), a choice per line,
        one write for all chosen."""
        plan = perms.cleanup_plan((await run.io_bound(perms.read, path)).allow, scope=scope)
        if not plan:
            await self.render()
            return
        dialog, card = self._dialog(t("permissions.area.clean_title"), "permissions-clear-dialog")
        boxes: list[ui.checkbox] = []
        with dialog, card:
            ui.label(t("permissions.area.clean_explain")).classes("aw-note")
            with ui.column().classes("aw-perm-clean gap-0 w-full"):
                for i, c in enumerate(plan):
                    with ui.row().classes("aw-perm-row no-wrap items-start w-full"):
                        cb = ui.checkbox(value=True, on_change=lambda _e: count()) \
                            .mark(f"permissions-clear-row:{i}")
                        theme.attrs(cb, {"aria-label": t("permissions.area.clean_row", rule=c.rule)})
                        with ui.column().classes("gap-0 flex-1 min-w-0"):
                            ui.label(c.rule).classes("aw-mono aw-perm-rule")
                            ui.label(_outcome(c)).classes("aw-note aw-perm-rule")
                    boxes.append(cb)
            ok = dialogs.dialog_buttons(dialog, t("permissions.area.clean_count", n=len(plan)),
                                        "permissions-clear-confirm")
        assert ok is not None

        def chosen() -> dict[str, tuple[str, ...]]:
            return {c.rule: c.new for c, cb in zip(plan, boxes, strict=True) if cb.value}

        def count() -> None:
            n = len(chosen())
            ok.set_text(t("permissions.area.clean_count", n=n))
            ok.set_enabled(n > 0)

        async def submit() -> None:
            changes = chosen()
            try:
                await run.io_bound(perms.replace, path, changes)
            except perms.RulesError as e:
                toast.notify(str(e), "negative")
                return
            dialog.close()
            self.on_saved(t("permissions.area.cleaned", n=len(changes)))
            await self.render()

        ok.on_click(submit)
        dialog.open()


def _outcome(c: perms.Cleanup) -> str:
    if c.new:
        return "→ " + ", ".join(c.new)
    return t("permissions.area.outcome.covered") if c.covered else t("permissions.area.outcome.no_prefix")


def _exact(text: str) -> bool:
    try:
        return perms.is_exact(perms.parse(text))
    except ValueError:
        return False
