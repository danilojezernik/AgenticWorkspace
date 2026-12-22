"""The diff tab: unified and side-by-side views (HTML computed in Python with difflib), with syntax colouring (`syntax`)
in the editor theme's colours; a raster image as a "Before | After" image comparison (like the binary diff in
JetBrains). Git Log uses the same rendering."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

from nicegui import run, ui

from agenticworkspace.core import images
from agenticworkspace.git import diff as gitdiff
from agenticworkspace.git.runner import GitError
from agenticworkspace.git.status import FileChange
from agenticworkspace.i18n import t
from agenticworkspace.projects import tree
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import syntax, theme
from agenticworkspace.ui.components.editor_tab import format_size

_log = logging.getLogger("agenticworkspace.diff")

_SIGN = {"add": "+", "del": "−", "ctx": " "}


@dataclass(frozen=True)
class Highlight:
    """Coloured lines of both sides (index = line number − 1); None: that side stays plain text."""
    old: list[str] | None
    new: list[str] | None


def highlight(model: gitdiff.DiffModel) -> Highlight | None:
    """Syntax colouring for `model` (call in a thread). None: no differences, unknown file type or colouring fails —
    colours are a nicety, a lexer error (recursion, memory …) must not prevent showing the diff."""
    if not model.hunks:
        return None
    try:
        old = syntax.highlight_lines(model.path, model.before) if model.before else None
        new = syntax.highlight_lines(model.path, model.after) if model.after else None
    except Exception:                   # noqa: BLE001 — the diff is shown without colours
        _log.exception("Diff highlighting failed: %s", model.path)
        return None
    return Highlight(old, new) if old is not None or new is not None else None


def _code(line: gitdiff.Line, side: str, hl: Highlight | None) -> str:
    """HTML of a line's text: coloured by the line number on this side or just escaped."""
    lines = None if hl is None else hl.old if side == "old" else hl.new
    number = line.old_no if side == "old" else line.new_no
    if lines is not None and number is not None and 0 < number <= len(lines):
        return lines[number - 1]
    return escape(line.text)


def tab_key(change: FileChange) -> str:
    return f"diff:{change.group}:{change.path}"


# the browser measures the size on load; no round trip to the server (same as the image viewer)
_DIMS_JS = ("(e) => { const d = e.target.closest('.aw-imgdiff-side')?.querySelector('.aw-imgdiff-dims');"
            " if (d) d.textContent = d.title = e.target.naturalWidth + ' × ' + e.target.naturalHeight + ' px'; }")
_FAIL_JS = ("(e) => { const d = e.target.closest('.aw-imgdiff-side')?.querySelector('.aw-imgdiff-dims');"
            " if (d) d.textContent = window.AW_TEXT.diff.image_failed; }")


def render_images(model: gitdiff.DiffModel) -> None:
    """Image comparison: a changed one "Before | After" side by side, a new or deleted one only one side."""
    mime = images.MIME.get(os.path.splitext(model.path.lower())[1], "application/octet-stream")
    name = model.path.rsplit("/", 1)[-1]
    sides = [(label, data) for label, data in (("diff.image.before", model.image_before),
                                               ("diff.image.after", model.image_after))
             if data is not None]
    with ui.element("div").classes("aw-imgdiff" + (" aw-imgdiff--one" if len(sides) == 1 else "")):
        for label, data in sides:
            with ui.element("div").classes("aw-imgdiff-side").mark("image-diff-side"):
                with ui.row().classes("aw-imgdiff-head no-wrap"):
                    ui.label(t(label)).classes("aw-name")
                    ui.element("span").classes("aw-note aw-mono aw-imgdiff-dims")
                    ui.label(format_size(len(data))).classes("aw-note aw-mono")
                with ui.element("div").classes("aw-imgdiff-box"):
                    img = theme.attrs(ui.element("img"), {"src": images.data_url(data, mime),
                                                          "alt": f"{name} — {label.lower()}", "draggable": "false"})
                img.on("load", js_handler=_DIMS_JS)
                img.on("error", js_handler=_FAIL_JS)


def _num(value: int | None) -> str:
    return f'<span class="aw-ln">{value if value is not None else ""}</span>'


def _cell(line: gitdiff.Line | None, side: str, hl: Highlight | None) -> str:
    if line is None:
        return '<div class="aw-dl aw-dl--blank"><span class="aw-ln"></span><span class="aw-lt"></span></div>'
    number = line.old_no if side == "old" else line.new_no
    kind = line.kind if (side == "old" and line.kind != "add") or (side == "new" and line.kind != "del") else "ctx"
    return (f'<div class="aw-dl aw-dl--{kind}">{_num(number)}'
            f'<span class="aw-lt">{_code(line, side, hl)}</span></div>')


def render_unified(model: gitdiff.DiffModel, hl: Highlight | None = None) -> str:
    out = []
    for hunk in model.hunks:
        out.append(f'<div class="aw-dh">{escape(hunk.header)}</div>')
        for ln in hunk.lines:
            code = _code(ln, "old" if ln.kind == "del" else "new", hl)
            out.append(f'<div class="aw-dl aw-dl--{ln.kind}">{_num(ln.old_no)}{_num(ln.new_no)}'
                       f'<span class="aw-lt">{_SIGN[ln.kind]} {code}</span></div>')
    return "".join(out)


def render_split(model: gitdiff.DiffModel, hl: Highlight | None = None) -> str:
    out = []
    for hunk in model.hunks:
        out.append(f'<div class="aw-dh">{escape(hunk.header)}</div><div class="aw-split2">')
        left = "".join(_cell(a, "old", hl) for a, _b in hunk.rows)
        right = "".join(_cell(b, "new", hl) for _a, b in hunk.rows)
        out.append(f'<div class="aw-side">{left}</div><div class="aw-side">{right}</div></div>')
    return "".join(out)


def _load(ctx: ProjectContext, change: FileChange) -> tuple[gitdiff.DiffModel, Highlight | None]:
    model = gitdiff.get_diff(ctx, change)
    return model, highlight(model)


class DiffTab:
    def __init__(self, ctx: ProjectContext, change: FileChange, tabs: ui.tabs, panels: ui.tab_panels,
                 on_close: Callable[[DiffTab], None]) -> None:
        self.ctx = ctx
        self.change = change
        self.key = tab_key(change)
        self.on_close = on_close
        self.mode = "unified"
        self.model: gitdiff.DiffModel | None = None
        self.hl: Highlight | None = None
        with tabs:
            with ui.tab(self.key, label="").props("no-caps") as self.tab:
                ui.icon("difference").classes("text-base")
                ui.label(t("diff.tab_title", name=change.name)).classes("aw-tab-title")
                theme.attrs(ui.icon("close").classes("aw-tab-x").props("role=button tabindex=0"),
                            {"aria-label": t("common.close_tab")}) \
                    .on("click.stop", lambda: self.on_close(self))
        with panels:
            with ui.tab_panel(self.tab) as self.panel:
                with ui.row().classes("aw-filebar"):
                    ui.icon(tree.icon_for(change.name)).classes("text-base")
                    self.title = ui.label(change.path).classes("aw-mono aw-name aw-fill")
                    self.counts = ui.label().classes("aw-note aw-mono")
                    self.toggle = ui.toggle({m: t(f"diff.mode.{m}") for m in ("unified", "split")}, value=self.mode,
                                            on_change=self._mode).props("no-caps dense unelevated") \
                        .classes("aw-toggle")
                    theme.attrs(ui.button(icon="refresh", color=None, on_click=self.load)
                                .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat"),
                                {"aria-label": t("diff.refresh")}).tooltip(t("diff.refresh"))
                self.body = ui.column().classes("aw-fill gap-0 flex-nowrap aw-diff")

    async def load(self) -> None:
        try:
            self.model, self.hl = await run.io_bound(_load, self.ctx, self.change)
        except GitError as exc:
            self.model, self.hl = None, None
            self.body.clear()
            with self.body:
                theme.empty("error", str(exc))
            return
        self._render()

    def _mode(self, event) -> None:
        self.mode = event.value
        self._render()

    def _render(self) -> None:
        model = self.model
        assert model is not None
        self.title.set_text(model.title)
        self.counts.set_text(f"+{model.added} −{model.removed}" if model.hunks else "")
        self.toggle.set_visibility(not model.image)         # an image has no line view
        self.body.clear()
        with self.body:
            if model.image:
                render_images(model)
                return
            if model.note and not model.hunks:
                theme.empty("block" if model.binary else "info", model.note)
                return
            html = render_split(model, self.hl) if self.mode == "split" else render_unified(model, self.hl)
            ui.html(html, sanitize=False).classes("aw-diffbox")
