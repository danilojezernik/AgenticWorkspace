"""Tools overview `/tools`: read only (installs or changes nothing)."""
from __future__ import annotations

from nicegui import run, ui

from agenticworkspace import settings
from agenticworkspace.core import proc, tools
from agenticworkspace.i18n import t
from agenticworkspace.ui.components import theme


def register() -> None:
    @ui.page("/tools")
    async def tools_page():
        first_run = not settings.get("app.first_run_done")
        with theme.frame("tools"), ui.column().classes("aw-tools"):
            with ui.element("div").classes("aw-tools-head"):
                theme.page_head(t("tools.title"), t("tools.subtitle"))
                with ui.row().classes("aw-page-actions"):
                    ui.button(t("tools.refresh"), icon="refresh", color=None,
                              on_click=lambda: refresh()).classes("aw-btn").props("no-caps")
                    if first_run:
                        ui.button(t("tools.continue"), color=None, on_click=lambda: proceed()) \
                            .classes("aw-btn aw-btn--pri").props("no-caps")
            content = ui.column().classes("w-full gap-3").props('aria-live="polite"')

            def proceed() -> None:
                settings.set("app.first_run_done", True)
                ui.navigate.to("/")

            async def refresh() -> None:
                content.clear()
                content.props("aria-busy=true")      # a screen reader waits for the result, not the skeleton
                with content:
                    for _ in range(3):
                        ui.element("div").classes("aw-skel")
                try:
                    result = await run.io_bound(tools.detect_all, proc.get_runner())
                    content.clear()
                    with content:
                        for label, env_tools in result.values():
                            _environment(label, env_tools)
                finally:
                    content.props("aria-busy=false")

            await ui.context.client.connected()
            await refresh()


def _environment(label: str, infos: list[tools.ToolInfo]) -> None:
    with ui.column().classes("aw-card aw-tools-card w-full gap-0"):
        with ui.element("div").classes("aw-card-head"):
            ui.label(t("tools.environment"))
            ui.label(label).classes("aw-note")
        with ui.element("div").classes("aw-tool-grid"):
            for tool in infos:
                ui.label(tool.name).classes("aw-tool-name")
                _state(tool)
                path_label = ui.label(tool.path or "—").classes("aw-path")
                if tool.path:
                    path_label.tooltip(tool.path)
                ui.label(tool.version or "").classes("aw-mono aw-note")
                if tool.problem or tool.hint:
                    with ui.column().classes("aw-tool-hint aw-span-all gap-0"
                                             + (" aw-tool-hint--opt" if tool.optional else "")):
                        if tool.problem:
                            ui.label(tool.problem)
                        if tool.hint:
                            _hint(tool.hint)


def _state(tool: tools.ToolInfo) -> None:
    """State as icon + word (DESIGN §4.7), the same icons as the Environment card on the start screen."""
    with ui.element("div").classes("aw-tool-state"):
        if tool.found:
            ui.icon("check_circle").classes("aw-ok-ic")
            ui.label(t("tools.state.found"))
        elif tool.optional:
            ui.icon("remove_circle_outline").classes("aw-mute")
            ui.label(t("tools.state.optional_missing")).classes("aw-mute")
        else:
            ui.icon("error_outline").classes("aw-warn-ic")
            ui.label(t("tools.state.missing"))


def _hint(text: str) -> None:
    """A hint with commands in backticks: the commands are drawn in mono, the backticks are not printed.

    Each part is a `ui.label` (text, not HTML), so no escaping is needed.
    """
    with ui.element("div").classes("aw-note aw-tool-hint-text"):
        parts = text.split("`")
        if len(parts) % 2 == 0:       # unpaired backtick: the command is unclear, so all of it is plain text
            parts = [text]
        for i, part in enumerate(parts):
            if part:
                ui.label(part).classes("aw-cmd" if i % 2 else "")
