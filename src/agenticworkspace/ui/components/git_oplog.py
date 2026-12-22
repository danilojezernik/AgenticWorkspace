"""The "Git operations" tab in the bottom panel: the log of the project's Git actions (newest on top) with start,
duration, outcome, error message and Git output (masked, in a collapsible part). The source is `git.oplog`."""
from __future__ import annotations

import contextlib

from nicegui import ui
from nicegui.elements.mixins.text_element import TextElement

from agenticworkspace import events
from agenticworkspace.git import oplog
from agenticworkspace.i18n import t
from agenticworkspace.ui.components import theme

OPS_KEY = "git-operations"
SHOWN = 100                     # this many latest records are drawn (the log keeps up to `oplog.MAX_ENTRIES`)
_ICON = {"running": "pending", "ok": "check_circle", "error": "error"}
_TAG = {"running": "ready", "ok": "done", "error": "error"}


class GitOpsView:
    def __init__(self, project_id: int) -> None:
        self.project_id = project_id
        with theme.attrs(ui.column().classes("aw-pbody aw-ops").mark("git-operations")
                         .props("role=log aria-live=polite"), {"aria-label": t("git.oplog.view_label")}):
            self._view()
        self._unsubscribe = events.subscribe("git.oplog", self._on_event)

    def dispose(self) -> None:
        self._unsubscribe()

    def _on_event(self, project_id: int, **_kw) -> None:
        if project_id != self.project_id:
            return
        with contextlib.suppress(RuntimeError):     # the client was closed, the subscription is not cancelled yet
            self._view.refresh()

    def _clear(self) -> None:
        oplog.clear(self.project_id)

    @ui.refreshable_method
    def _view(self) -> None:
        rows = oplog.entries(self.project_id)
        with ui.row().classes("aw-ops-head no-wrap w-full"):
            ui.label(t("git.oplog.intro")).classes("aw-note flex-1 aw-name")
            ui.button(t("common.clear"), icon="delete_sweep", color=None, on_click=self._clear) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost").props("flat no-caps").mark("git-operations-clear") \
                .set_enabled(bool(rows))
        if not rows:
            ui.label(t("git.oplog.empty")).classes("aw-note aw-ops-empty")
            return
        for e in rows[:SHOWN]:
            self._row(e)
        if len(rows) > SHOWN:
            ui.label(t("git.oplog.shown", shown=SHOWN, total=len(rows))).classes("aw-note aw-ops-empty")

    @staticmethod
    def _row(e: oplog.OpEntry) -> None:
        when = f"{e.started:%H:%M:%S}" + (f"–{e.ended:%H:%M:%S}" if e.ended and e.duration_s and
                                          e.duration_s >= 1 else "")
        with ui.element("div").classes(f"aw-ops-row aw-ops-row--{e.state}").mark(f"git-operation:{e.id}"):
            with ui.row().classes("aw-ops-line no-wrap"):
                ui.icon(_ICON[e.state]).classes(f"aw-ops-ic aw-ops-ic--{e.state}")
                ui.label(when).classes("aw-mono aw-note aw-ops-time")
                ui.label(e.action).classes("aw-ops-act")
                if e.detail:
                    ui.label(e.detail).classes("aw-mono aw-name aw-ops-detail").tooltip(e.detail)
                ui.element("div").classes("flex-1")
                if e.duration_text:
                    ui.label(e.duration_text).classes("aw-note aw-mono")
                ui.label(e.state_text if not e.running else t("git.oplog.running_now")) \
                    .classes(f"aw-tag aw-tag--{_TAG[e.state]}") \
                    .mark(f"git-operation-state:{e.id}")
            if e.message:
                ui.label(e.message).classes("aw-ops-msg" + (" aw-ops-msg--error" if e.state == "error" else ""))
            if e.output:
                with ui.element("details").classes("aw-ops-out"):
                    TextElement(tag="summary", text=t("git.oplog.output")).classes("aw-note")
                    ui.label(e.output).classes("aw-mono aw-ops-pre")
