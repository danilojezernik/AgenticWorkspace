"""Editor tab (ui.codemirror): reading/writing through core.textio, detection of external changes."""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from nicegui import background_tasks, run, ui

from agenticworkspace import events, win_clipboard
from agenticworkspace.core import editorconfig, images, sqlitedb, syntaxcheck, textio
from agenticworkspace.i18n import number, t
from agenticworkspace.projects import tree
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui import preview
from agenticworkspace.ui.components import theme, toast
from agenticworkspace.ui.components.branch_menu import keyboard_nav
from agenticworkspace.ui.components.browser import BrowserButton
from agenticworkspace.ui.components.image_view import ImageView

if TYPE_CHECKING:       # db_view imports `format_size` from here; the view is imported with the first database
    from agenticworkspace.ui.components.db_view import DbView

EditAction = Literal["cut", "copy", "select_all"]
# the code context menu (right click / Shift+F10): key, caption, shortcut; a line before "Select all"
_MENU = (("cut", "editor.menu.cut", "Ctrl+X"), ("copy", "common.copy", "Ctrl+C"),
         ("paste", "editor.menu.paste", "Ctrl+V"), ("select_all", "editor.menu.select_all", "Ctrl+A"))
CLIPBOARD_UNAVAILABLE = "editor.clipboard_unavailable"
MISSING_BANNER = "editor.missing"
# image preview (design 2026-11-29-predogled-slik)
IMAGE_TOO_LARGE = "editor.image.too_large"
IMAGE_BROKEN = "editor.image.broken"
OPEN_EXTERNAL = "editor.open_external"
SVG_INVALID = "editor.svg.invalid"
SVG_TOO_LARGE = "editor.svg.too_large"
PREVIEW_LABEL = "editor.preview"
PREVIEW_TIP = "editor.preview_tip"
DB_INFO = "editor.db_info"      # SQLite database (task 7)
SvgView = Literal["code", "both", "image"]
SVG_VIEWS: tuple[tuple[SvgView, str], ...] = (("code", "editor.svg.view.code"), ("both", "editor.svg.view.both"),
                                              ("image", "editor.svg.view.image"))
_PREVIEW_DELAY = 0.3    # s after the last change: the SVG preview follows typing, but not on every key press

_LANGUAGES = {
    ".py": "Python", ".pyi": "Python", ".pyw": "Python",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JSX",
    ".ts": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript", ".tsx": "TSX", ".vue": "Vue",
    ".json": "JSON", ".jsonc": "JSON", ".json5": "JSON", ".yml": "YAML", ".yaml": "YAML", ".toml": "TOML",
    ".ini": "Properties files", ".cfg": "Properties files", ".conf": "Properties files",
    ".properties": "Properties files",
    ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".sass": "Sass", ".less": "LESS",
    ".xml": "XML", ".svg": "XML", ".xsd": "XML", ".xsl": "XML",
    ".md": "Markdown", ".mdx": "Markdown", ".tex": "LaTeX", ".j2": "Jinja2", ".jinja": "Jinja2",
    ".rs": "Rust", ".go": "Go", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".scala": "Scala",
    ".groovy": "Groovy", ".gradle": "Groovy", ".swift": "Swift", ".dart": "Dart",
    ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++", ".hh": "C++", ".cs": "C#",
    ".php": "PHP", ".phtml": "PHP", ".rb": "Ruby", ".lua": "Lua", ".pl": "Perl", ".r": "R", ".sql": "SQL",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell", ".psm1": "PowerShell",
    ".psd1": "PowerShell", ".diff": "diff", ".patch": "diff", ".cmake": "CMake", ".proto": "ProtoBuf",
    # 2026-12-05: more languages CodeMirror knows (DESIGN §2.9 also has icons for them)
    ".pyx": "Cython", ".pxd": "Cython", ".ipynb": "JSON", ".xhtml": "HTML", ".pm": "Perl", ".ksh": "Shell",
    ".hxx": "C++", ".ino": "C++", ".cu": "C++", ".cuh": "C++", ".m": "Objective-C", ".mm": "Objective-C++",
    ".sc": "Scala", ".sbt": "Scala", ".hs": "Haskell", ".lhs": "Haskell", ".erl": "Erlang", ".hrl": "Erlang",
    ".fs": "F#", ".fsi": "F#", ".fsx": "F#", ".ml": "OCaml", ".mli": "OCaml", ".jl": "Julia",
    ".clj": "Clojure", ".cljc": "Clojure", ".cljs": "ClojureScript", ".edn": "edn",
    ".scm": "Scheme", ".ss": "Scheme", ".rkt": "Scheme", ".lisp": "Common Lisp", ".lsp": "Common Lisp",
    ".f": "Fortran", ".for": "Fortran", ".f90": "Fortran", ".f95": "Fortran", ".f03": "Fortran",
    ".pas": "Pascal", ".dpr": "Pascal", ".vb": "VB.NET", ".vbs": "VBScript", ".coffee": "CoffeeScript",
    ".elm": "Elm", ".cr": "Crystal", ".hx": "Haxe", ".tcl": "Tcl", ".feature": "Gherkin", ".http": "HTTP",
    ".pug": "Pug", ".jade": "Pug", ".styl": "Stylus", ".liquid": "Liquid", ".njk": "Jinja2", ".twig": "Jinja2",
    ".sv": "SystemVerilog", ".svh": "SystemVerilog", ".vh": "Verilog", ".vhd": "VHDL", ".vhdl": "VHDL",
    ".wat": "WebAssembly", ".wast": "WebAssembly", ".nsi": "NSIS", ".nsh": "NSIS", ".sas": "SAS", ".cql": "CQL",
    ".cypher": "Cypher", ".sparql": "SPARQL", ".rq": "SPARQL", ".textile": "Textile",
    ".pgsql": "PostgreSQL", ".psql": "PostgreSQL", ".rmd": "Markdown", ".sty": "LaTeX", ".cls": "LaTeX",
    ".csproj": "XML", ".vbproj": "XML", ".fsproj": "XML", ".props": "XML", ".targets": "XML", ".resx": "XML",
    ".xaml": "XML", ".plist": "XML", ".rss": "XML", ".atom": "XML", ".wsdl": "XML", ".kml": "XML", ".gpx": "XML",
    # approximations for languages CodeMirror does not know: Svelte/Astro → HTML (script and style are coloured),
    # Elixir → Ruby (do/end, # comments); GraphQL, Zig, Terraform, Prisma and .bat stay uncoloured
    ".svelte": "HTML", ".astro": "HTML", ".ex": "Ruby", ".exs": "Ruby",
}
# exact file names (lower case); Makefile and ignore files are approximated with Shell (# comments, $(…))
_NAMES = {
    "dockerfile": "Dockerfile", "containerfile": "Dockerfile", "cmakelists.txt": "CMake", "nginx.conf": "Nginx",
    ".editorconfig": "Properties files", ".env": "Properties files",
    "makefile": "Shell", "gnumakefile": "Shell", ".gitignore": "Shell", ".dockerignore": "Shell",
    ".npmignore": "Shell", ".prettierignore": "Shell", ".eslintignore": "Shell", ".bashrc": "Shell",
    ".bash_profile": "Shell", ".zshrc": "Shell", ".profile": "Shell",
    ".gitconfig": "Properties files", ".gitmodules": "Properties files", ".npmrc": "Properties files",
    "pipfile": "TOML", "poetry.lock": "TOML", "cargo.lock": "TOML", "uv.lock": "TOML", "pipfile.lock": "JSON",
    "gemfile": "Ruby", "rakefile": "Ruby", "podfile": "Ruby", "vagrantfile": "Ruby", "brewfile": "Ruby",
    "jenkinsfile": "Groovy",
}
_INDENT_2 = {"YAML", "JSON", "JavaScript", "TypeScript", "JSX", "TSX", "HTML", "CSS", "SCSS", "Sass", "LESS", "Vue",
             "XML", "Markdown", "Ruby"}
_INDENT_TAB = {"Go"}
_TAB_NAMES = {"makefile", "gnumakefile"}
_MAX_INDENT = 16
_CHECK_DELAY = 0.4      # s after the last change: the syntax check does not run on every key press


def language_for(name: str) -> str | None:
    """CodeMirror's language name for syntax colouring; letter case in the file name does not matter."""
    low = name.lower()
    if low in _NAMES:
        return _NAMES[low]
    if low.startswith(("dockerfile.", "containerfile.")) or low.endswith(".dockerfile"):
        return "Dockerfile"
    if low.startswith(".env."):
        return "Properties files"
    return _LANGUAGES.get(os.path.splitext(low)[1])


def indent_for(name: str, props: Mapping[str, str] | None = None) -> str:
    """One indent string: by language by default, `.editorconfig` properties (`props`) take precedence."""
    lang = language_for(name)
    default = "\t" if lang in _INDENT_TAB or name.lower() in _TAB_NAMES else "  " if lang in _INDENT_2 else "    "
    props = props or {}
    style = props.get("indent_style")
    if style not in ("tab", "space"):
        style = "tab" if default == "\t" else "space"
    if style == "tab":
        return "\t"
    size = props.get("indent_size")
    if size == "tab":
        size = props.get("tab_width")
    width = int(size) if size and size.isdigit() else 0
    if not 1 <= width <= _MAX_INDENT:
        width = 4 if default == "\t" else len(default)
    return " " * width


def _stat_sig(path: Path) -> tuple[int, int] | None:
    """A quick file signature (mtime_ns, size) without reading the content; `None` if there is no file."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def format_size(size: int) -> str:
    """»1,2 MB« (en »1.2 MB«), »3,4 kB«, »512 B«."""
    if size >= 1_000_000:
        return f"{number(size / 1_000_000)} MB"
    if size >= 1000:
        return f"{number(size / 1000)} kB"
    return f"{size} B"


def reveal_js(element_id: int, line: int, column: int) -> str:
    """JS: cursor to (line, column; both from 1) and focus. NiceGUI's `reveal_line` only scrolls the line into view."""
    return (f"(() => {{ const v = getElement({int(element_id)})?.editor; if (!v) return; const d = v.state.doc; "
            f"const l = d.line(Math.max(1, Math.min({int(line)}, d.lines))); "
            f"v.dispatch({{selection: {{anchor: Math.min(l.from + Math.max(0, {int(column)} - 1), l.to)}}}}); "
            f"v.focus(); }})()")


def goto_js(element_id: int, line: int | None, column: int = 1) -> str:
    """JS: jump to (line, column) with scrolling into view and focus. The editor of a freshly opened file is still being
    created or its tab is still hidden, so it retries for ~2 s. Without a line only focus (the cursor stays where it
    is)."""
    move = "" if line is None else (
        f"const d = v.state.doc; const l = d.line(Math.max(1, Math.min({int(line)}, d.lines))); "
        f"v.dispatch({{selection: {{anchor: Math.min(l.from + Math.max(0, {int(column)} - 1), l.to)}}, "
        f"scrollIntoView: true}}); ")
    return (f"(() => {{ let n = 0; const go = () => {{ const v = getElement({int(element_id)})?.editor; "
            f"if (!v || !v.dom.offsetParent) {{ if (n++ < 40) setTimeout(go, 50); return; }} "
            f"{move}v.focus(); }}; go(); }})()")


def edit_js(element_id: int, action: EditAction) -> str:
    """JS menu actions; run on the click in the browser so the user's gesture stays valid for the clipboard. Cut and
    Copy trigger CodeMirror's own cut/copy like Ctrl+X/C (the whole line without a selection, several selections, one
    undo step)."""
    if action == "select_all":
        act = "v.dispatch({selection: {anchor: 0, head: v.state.doc.length}}); v.focus();"
    elif action in ("cut", "copy"):
        act = f"v.focus(); document.execCommand('{action}');"
    else:
        raise ValueError(action)
    return f"(() => {{ const v = getElement({int(element_id)})?.editor; if (!v) return; {act} }})()"


def paste_js(element_id: int, text: str) -> str:
    """JS: text in place of the selection as one undo step (like Ctrl+V); CodeMirror splits CRLF itself."""
    return (f"(() => {{ const v = getElement({int(element_id)})?.editor; if (!v) return; "
            f"v.dispatch({{...v.state.replaceSelection({json.dumps(text)}), userEvent: 'input.paste', "
            f"scrollIntoView: true}}); v.focus(); }})()")


class EditorTab:
    def __init__(self, ctx: ProjectContext, rel: str, tabs: ui.tabs, panels: ui.tab_panels,
                 cm_theme: str, on_close: Callable[[EditorTab], None], on_state: Callable[[], None], *,
                 on_preview: Callable[[str], Awaitable[None] | None] | None = None,
                 on_saved: Callable[[str], None] | None = None) -> None:
        self.ctx = ctx
        self.rel = rel
        self.name = rel.rpartition("/")[2]
        self.language = language_for(self.name)
        self.kind: images.Kind | None = images.kind_for(self.name)    # None = text
        self.image: images.ImageFile | None = None                     # a preview that is not from the editor's text
        self.view: ImageView | None = None
        self.svg_box: ui.element | None = None
        self.svg_note: ui.label | None = None
        self.svg_view: SvgView = "both"
        self._svg_buttons: dict[str, ui.button] = {}
        self._preview_handle: asyncio.TimerHandle | None = None
        self._preview_text: str | None = None
        self._waiting = False                                          # the image waits for a change on disk
        self._waiting_sig: tuple[int, int] | None = None               # (mtime_ns, size); None = no file
        self._waiting_retry = False                                    # unreadable: the check tries to read again
        self.path: Path = tree.safe_join(ctx, rel)
        self.cm_theme = cm_theme
        self.on_close = on_close
        self.on_state = on_state
        self.on_preview = on_preview                # an HTML page: the "Preview" tab (None = no button)
        self.on_saved = on_saved                    # after saving (rel): previews refresh at once
        self.web: ui.element | None = None          # Preview and "Open in browser" (HTML pages only)
        self.db: DbView | None = None               # SQLite database: a read-only view instead of the editor
        self.file: textio.TextFile | None = None
        self.saved_text = ""
        self.not_text: textio.NotText | None = None
        self.ignored_sha: str | None = None
        self.editor: ui.codemirror | None = None
        self.banner_text: str | None = None
        self._busy = False
        self.problem: syntaxcheck.SyntaxProblem | None = None
        self._check_handle: asyncio.TimerHandle | None = None
        self.closed = False

        with tabs:
            with ui.tab(rel, label="").props("no-caps") as self.tab:
                self._tab_icon = ui.icon(tree.icon_for(self.name)).classes("text-base")
                self._tab_label = ui.label(self.name).classes("aw-tab-title")
                self.dot = ui.icon("circle").classes("aw-dot").mark(f"unsaved:{rel}")
                self.dot.set_visibility(False)
                self.dot.tooltip(t("dialogs.unsaved.title"))
                theme.attrs(ui.icon("close").classes("aw-tab-x").props("role=button tabindex=0"),
                            {"aria-label": t("common.close_tab")}) \
                    .on("click.stop", lambda: self.on_close(self))
        with panels:
            with ui.tab_panel(self.tab) as self.panel:
                self._build_panel()

    # --- drawing -------------------------------------------------------------------------------------------------
    def _build_panel(self) -> None:
        with ui.row().classes("aw-filebar") as self.filebar:
            self._path_label = ui.label(self.rel).classes("aw-mono aw-name aw-fill")
            self.dims = ui.label().classes("aw-note aw-mono")          # image size ("W × H px"), images only
            self.dims.set_visibility(False)
            self.info = ui.label().classes("aw-note aw-mono")
            self.note = ui.label().classes("aw-note")                  # SVG for preview only (too big to edit)
            self.note.set_visibility(False)
            mixed_text = t("editor.mixed_eol")
            self.mixed = ui.label(mixed_text).classes("aw-note")
            self.mixed.tooltip(mixed_text)          # shortened with "…" in a narrow group; not in the status bar
            self.mixed.set_visibility(False)
            self.problem_btn = ui.button(color=None, icon="error", on_click=self._reveal_problem) \
                .classes("aw-btn aw-btn--sm aw-btn--ghost aw-syntax-err").props("no-caps")
            with self.problem_btn:
                self.problem_tip = ui.tooltip("")
            self.problem_btn.set_visibility(False)
            self.web_place = ui.element("div").classes("aw-image-tools-slot")   # HTML page buttons (`_sync_web`)
            self.tools = ui.element("div").classes("aw-image-tools-slot")   # image preview controls
            self.save_btn = ui.button(t("common.save"), icon="save", color=None, on_click=self.save) \
                .classes("aw-btn aw-btn--sm").props("no-caps").tooltip("Ctrl+S")
        with ui.row().classes("aw-banner") as self.banner:
            ui.icon("warning")
            self.banner_label = ui.label().classes("flex-1")
            self._banner_btns = [
                ui.button(t("editor.banner.reload"), color=None, on_click=self.reload).classes("aw-btn aw-btn--sm")
                .props("no-caps"),
                ui.button(t("editor.banner.overwrite"), color=None, on_click=self.overwrite)
                .classes("aw-btn aw-btn--sm").props("no-caps"),
                ui.button(t("editor.banner.keep"), color=None, on_click=self.keep).classes("aw-btn aw-btn--sm")
                .props("no-caps"),
            ]
        self.banner.set_visibility(False)
        self.body = ui.column().classes("aw-fill gap-0 flex-nowrap")
        self._sync_web()

    def _sync_web(self) -> None:
        """An HTML page (also after renaming `.txt` → `.html`): Preview and "Open in browser | ▾" before Save. The
        buttons are built when first needed (the browser list is read from the registry)."""
        html = preview.is_html(self.name)
        if html and self.web is None:
            with self.web_place, ui.element("div").classes("aw-web-tools") as self.web:
                if self.on_preview is not None:
                    btn = ui.button(t(PREVIEW_LABEL), icon="visibility", color=None, on_click=self._preview) \
                        .classes("aw-btn aw-btn--sm").props("no-caps").mark("html-preview")
                    btn.tooltip(t(PREVIEW_TIP))
                BrowserButton(lambda: self.path)
        if self.web is not None:
            self.web.set_visibility(html)

    async def _preview(self) -> None:
        if self.on_preview is None or self.closed:
            return
        result = self.on_preview(self.rel)
        if inspect.isawaitable(result):
            await result

    def retarget(self, rel: str) -> None:
        """The file was renamed or moved (tree): the tab gets the new path. The editor's content and unsaved changes
        stay; saving goes to the new path from now on."""
        self.rel = rel
        self.name = rel.rpartition("/")[2]
        self.path = tree.safe_join(self.ctx, rel)
        language = language_for(self.name)
        if language != self.language:
            self.language = language
            if self.editor is not None:
                self.editor.set_language(language)
        self.tab._props["name"] = rel
        self.tab.update()
        self.dot.mark(f"unsaved:{rel}")
        self.panel._props["name"] = rel
        self.panel.update()
        if self.editor is not None:
            # the browser redraws a panel with a new name, and CodeMirror takes its text from the last server update
            # (user input does not trigger one) — without this it would show the text from when it opened
            self.editor.update()
        self._tab_icon.set_name(tree.icon_for(self.name))
        self._tab_label.set_text(self.name)
        self._path_label.set_text(rel)
        if self.banner_text == t(MISSING_BANNER):
            # change detection saw the old path during the rename; the file is now at the new one
            self._hide_banner()
        if not self._sync_kind() and self.view is not None:
            self.view.set_name(self.name)
        if self.db is not None:
            self.db.set_path(self.path)
        self._sync_web()

    def _sync_kind(self) -> bool:
        """A new extension, a new kind (`.txt` → `.png`): the tab loads in the new mode. Unsaved text stays text — until
        saved (`_saved`). Returns whether it is loading again."""
        kind = images.kind_for(self.name)
        if kind == self.kind or self.dirty:
            return False
        self.kind = kind
        background_tasks.create(self.load(), name="tab-kind")
        return True

    async def load(self) -> None:
        if self.closed:
            return                                  # background loading (`_sync_kind`) after "Save" on closing
        self._waiting = False
        self._leave_db()
        sig = _stat_sig(self.path)                  # before reading: a change during it must show
        if self.kind == "raster":
            await self._load_image(sig)
            return
        self._leave_image()
        try:
            self.file = await run.io_bound(textio.read_text, self.path)
            self.not_text = None
        except textio.NotText as exc:
            if self.kind is None and await run.io_bound(sqlitedb.is_sqlite, self.path):
                await self._load_db(exc.size)
                return
            if self.kind == "svg" and exc.reason == "too_large":
                await self._load_image(sig)         # over the image limit shows the "Image is too large …" state
                if self.view is not None:
                    self.note.set_text(t(SVG_TOO_LARGE, size=format_size(exc.size),
                                         limit=format_size(textio.MAX_BYTES)))
                    self.note.set_visibility(True)
                return
            self.not_text, self.file = exc, None
        except OSError as exc:
            if self.closed:
                return
            self.file, self.not_text = None, None
            if self.kind is not None:
                self._wait_for_disk(sig, retry=True)     # SVG: like an image, follows the disk
            self._show_problem(None)
            self._show_message("error", t("editor.read_failed", error=exc.strerror or exc))
            return
        props = await run.io_bound(editorconfig.properties, self.path, self.ctx.root) if self.file else None
        if self.closed:
            return
        self._show_problem(None)
        self.body.clear()
        with self.body:
            if self.not_text is not None:
                self.editor = None                   # deleted with `body.clear()`; the syntax check must not find it
                self._cancel_check()
                if self.not_text.reason == "binary":
                    text = t("editor.binary", size=format_size(self.not_text.size))
                else:
                    text = t("editor.too_large", size=format_size(self.not_text.size),
                             limit=format_size(textio.MAX_BYTES))
                theme.empty("block", text)
                self.save_btn.set_visibility(False)
                self.info.set_text(format_size(self.not_text.size))
                return
            assert self.file is not None
            self.saved_text = self.file.text
            self.save_btn.set_visibility(True)
            kwargs = {"language": self.language} if self.language else {}

            def make_editor() -> None:
                self.editor = ui.codemirror(self.file.text, theme=self.cm_theme, indent=indent_for(self.name, props),
                                            on_change=lambda _: self._changed(),
                                            keymap={"Mod-s": lambda _: self.save()}, **kwargs).classes("aw-editor")
                self._build_menu(self.editor.id)

            if self.kind == "svg":
                self._build_svg(make_editor)
            else:
                make_editor()
        self._refresh_info()
        await self._check_syntax()

    # --- SVG: code and image at once -----------------------------------------------------------------------------
    def _build_svg(self, make_editor: Callable[[], None]) -> None:
        """Code on the left, image on the right (below in a narrow group, CSS); the "Code · Both · Image" switch before
        the zoom."""
        assert self.file is not None
        with self.tools, theme.attrs(ui.element("div").classes("aw-image-tools").props("role=group"),
                                     {"aria-label": t("editor.svg.view_label")}):
            for key, label in SVG_VIEWS:
                self._svg_buttons[key] = ui.button(t(label), color=None,
                                                   on_click=lambda _e, k=key: self.set_svg_view(k)) \
                    .classes("aw-btn aw-btn--sm aw-btn--ghost").props("no-caps").mark(f"image-mode:{key}")
        with ui.element("div").classes("aw-svg") as self.svg_box, ui.element("div").classes("aw-svg__row"):
            with ui.element("div").classes("aw-svg__code"):
                make_editor()
            with ui.element("div").classes("aw-svg__image"):
                self.view = ImageView(self.name, "svg", self.tools, on_loaded=self._image_loaded,
                                      on_failed=self._image_failed)
                self.svg_note = ui.label(t(SVG_INVALID)).classes("aw-note aw-svg-note")
                self.svg_note.set_visibility(False)
        self._preview_text = self.file.text
        self.view.set_source(images.svg_text_url(self.file.text), images.svg_size(self.file.text))
        self.set_svg_view(self.svg_view)

    def set_svg_view(self, view: SvgView) -> None:
        self.svg_view = view
        if self.svg_box is None:
            return
        self.svg_box.classes(remove=" ".join(f"aw-svg--{k}" for k, _ in SVG_VIEWS), add=f"aw-svg--{view}")
        for key, btn in self._svg_buttons.items():
            theme.attrs(btn, {"aria-pressed": "true" if key == view else "false"})
            btn.update()
        if self.view is not None:
            self.view.zoom.set_visibility(view != "code")

    def _schedule_preview(self) -> None:
        self._cancel_preview()
        if self.svg_box is not None and self.editor is not None and not self.closed:
            self._preview_handle = asyncio.get_running_loop().call_later(_PREVIEW_DELAY, self._update_preview)

    def _cancel_preview(self) -> None:
        if self._preview_handle is not None:
            self._preview_handle.cancel()
            self._preview_handle = None

    def _update_preview(self) -> None:
        """The preview follows the editor's current (also unsaved) text."""
        self._preview_handle = None
        if self.closed or self.editor is None or self.view is None:
            return
        text = self.editor.value
        if text == self._preview_text:
            return
        self._preview_text = text
        self.view.set_source(images.svg_text_url(text), images.svg_size(text))

    # --- SQLite database (task 7) -----------------------------------------------------------------------------------
    async def _load_db(self, size: int) -> None:
        """A read-only database view (`DbView`) instead of the message "A binary file cannot be edited"."""
        from agenticworkspace.ui.components.db_view import DbView

        if self.closed:
            return
        self._leave_db()                            # two loads at once (`_sync_kind`, external change)
        self.file, self.not_text = None, None
        self.editor = None
        self._cancel_check()
        self._show_problem(None)
        self.save_btn.set_visibility(False)
        self.info.set_text(t(DB_INFO, size=format_size(size)))
        self.body.clear()
        with self.body:
            self.db = DbView(self.path, self.tools, self.cm_theme)
        self.on_state()
        await self.db.refresh()

    def _leave_db(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None
            self.tools.clear()

    # --- image preview (design 2026-11-29-predogled-slik) -------------------------------------------------------------
    def _leave_image(self) -> None:
        """Text mode: no preview, controls or size (also after renaming `.png` → `.txt`)."""
        self.image = None
        self.view = None
        self._cancel_preview()
        self.svg_box, self.svg_note, self._svg_buttons, self._preview_text = None, None, {}, None
        self.tools.clear()
        self.dims.set_visibility(False)
        self.note.set_visibility(False)
        self._set_banner_buttons(True)

    def _set_banner_buttons(self, visible: bool) -> None:
        for btn in self._banner_btns:
            btn.set_visibility(visible)

    async def _load_image(self, sig: tuple[int, int] | None) -> None:
        """The image as a `data:` URL in `ImageView`. No editor: no Save, no banner buttons (nothing to load or
        overwrite), the size comes from the browser after loading."""
        self._cancel_check()
        self.editor = None
        self.file, self.not_text = None, None
        self._show_problem(None)
        self.save_btn.set_visibility(False)
        self.mixed.set_visibility(False)
        self._set_banner_buttons(False)
        self._cancel_preview()
        self.svg_box, self.svg_note, self._svg_buttons = None, None, {}
        self.tools.clear()
        self.view = None
        self.dims.set_visibility(False)
        self.note.set_visibility(False)
        try:
            image = await run.io_bound(images.read_image, self.path, max_bytes=images.MAX_BYTES)
        except images.TooLarge as exc:
            if self.closed:
                return
            self.image = None
            self._wait_for_disk(sig)
            self.info.set_text(format_size(exc.size))
            self.body.clear()
            with self.body:
                theme.empty("image_not_supported",
                            t(IMAGE_TOO_LARGE, size=format_size(exc.size), limit=format_size(images.MAX_BYTES)),
                            action=(t(OPEN_EXTERNAL), "open_in_new", self.open_external))
            self.on_state()
            return
        except OSError as exc:
            if self.closed:
                return
            self.image = None
            self._wait_for_disk(sig, retry=True)
            self._show_message("error", t("editor.read_failed", error=exc.strerror or exc))
            return
        if self.closed:
            return
        self.image = image
        self.info.set_text(format_size(image.size))
        self.body.clear()
        with self.body:
            self.view = ImageView(self.name, self.kind or "raster", self.tools, on_loaded=self._image_loaded,
                                  on_failed=self._image_failed)
        self.view.set_source(image.url, image.dims)
        self.on_state()

    def _image_loaded(self, width: float, height: float) -> None:
        if self.closed:
            return
        self.dims.set_text(f"{width:g} × {height:g} px" if width and height else "—")
        self.dims.set_visibility(True)
        if self.svg_note is not None:
            self.svg_note.set_visibility(False)

    def _image_failed(self) -> None:
        """The browser cannot decode the image (damaged, wrong extension). The fingerprint stays: a fixed file on disk
        shows by itself (`check_external`)."""
        if self.closed or self.view is None:
            return
        if self.svg_note is not None:
            # SVG while typing: image.js returned the last good image, the editor stays
            self.svg_note.set_visibility(True)
            return
        self.view = None
        self.tools.clear()
        self.dims.set_visibility(False)
        self.body.clear()
        with self.body:
            theme.empty("image_not_supported", t(IMAGE_BROKEN))

    def _wait_for_disk(self, sig: tuple[int, int] | None, *, retry: bool = False) -> None:
        """The image cannot be shown (too large, unreadable): there is no fingerprint, so `check_external` compares the
        time and size on disk with `sig` (the signature from before reading) and reloads on a change. `retry`
        (unreadable): tries to read even without a change — another program's lock is released without the time or size
        changing."""
        self._waiting = True
        self._waiting_retry = retry
        self._waiting_sig = sig

    async def _readable_again(self) -> bool:
        try:
            await run.io_bound(images.read_image, self.path, max_bytes=images.MAX_BYTES)
        except images.TooLarge:
            return True                             # readable; `load` shows the "too large" state
        except OSError:
            return False
        return True

    async def _refresh_image(self) -> None:
        """The image changed on disk: a new source in the same surface (the zoom in the browser stays), no banner."""
        if self.view is None:
            await self.load()
            return
        try:
            image = await run.io_bound(images.read_image, self.path, max_bytes=images.MAX_BYTES)
        except (images.TooLarge, OSError):
            await self.load()
            return
        if self.closed or self.view is None:
            return
        self.image = image
        self.info.set_text(format_size(image.size))
        self.view.set_source(image.url, image.dims)

    async def _check_image(self) -> None:
        image = self.image
        assert image is not None
        known = image.fingerprint
        try:
            stat = os.stat(self.path)
        except OSError:
            stat = None
        if stat is not None and stat.st_mtime_ns == known.mtime_ns and stat.st_size == known.size:
            if self.banner_text == t(MISSING_BANNER):
                self._hide_banner()                 # a restore from the Recycle Bin keeps the time and size
            return
        fp = await run.io_bound(textio.fingerprint, self.path)
        if self.closed or self.image is not image:
            return                                  # a new load meanwhile (rename, refresh): its result applies
        if fp is None:
            self._show_banner(t(MISSING_BANNER))
            return
        if self.banner_text == t(MISSING_BANNER):
            self._hide_banner()                     # the file is back
        if fp.sha1 == known.sha1 and fp.size == known.size:
            self.image = dataclasses.replace(image, fingerprint=fp)
        else:
            await self._refresh_image()

    async def open_external(self) -> None:
        """An image that cannot be previewed (too large): opened by the program Windows has for this kind."""
        if self.kind is None:
            return
        try:
            await run.io_bound(os.startfile, str(self.path))
        except OSError as exc:
            toast.notify(t("editor.open_failed", error=exc.strerror or exc), type="negative")

    def _build_menu(self, editor_id: int) -> None:
        """The code context menu (right click, Shift+F10) in the current container — the body the editor fills."""
        with ui.context_menu().classes("aw-bm aw-bm-sub").mark("editor-menu") as menu:
            for key, label, keys in _MENU:
                if key == "select_all":
                    ui.separator()
                if key == "paste":
                    item = ui.menu_item(t(label), on_click=self._paste)
                else:                       # in the browser, no server round trip (clipboard gesture)
                    item = ui.menu_item(t(label))
                    item.on("click", js_handler=f"() => {edit_js(editor_id, key)}")
                item.classes("aw-bm-item").mark(f"editor-menu:{key}")
                with item, ui.item_section().props("side"):
                    ui.label(keys).classes("aw-kbd")
        keyboard_nav(menu)

    async def _paste(self) -> None:
        editor = self.editor                # the menu was opened over this editor
        text = await run.io_bound(win_clipboard.read_text)
        if self.closed or editor is None or self.editor is not editor:     # closed or reloaded meanwhile
            return
        if text is None:
            toast.notify(t(CLIPBOARD_UNAVAILABLE), type="warning")
        elif text:
            ui.run_javascript(paste_js(editor.id, text))

    def set_theme(self, cm_theme: str) -> None:
        self.cm_theme = cm_theme
        if self.editor is not None:
            self.editor.set_theme(cm_theme)
        if self.db is not None:
            self.db.set_theme(cm_theme)

    def _show_message(self, kind: str, text: str) -> None:
        self.body.clear()
        with self.body:
            theme.empty("error" if kind == "error" else "info", text)

    def _refresh_info(self) -> None:
        if self.file is None:
            return
        eol = "CRLF" if self.file.eol == "\r\n" else "LF"
        self.info.set_text(f"{self.file.encoding.upper()} · {eol}")
        self.mixed.set_visibility(self.file.mixed_eol)
        self.save_btn.set_enabled(self.dirty)
        self.on_state()

    @property
    def status_text(self) -> str:
        if self.file is None:
            return ""
        eol = "CRLF" if self.file.eol == "\r\n" else "LF"
        return f"{self.file.encoding.upper()} · {eol}"

    # --- state ---------------------------------------------------------------------------------------------------
    @property
    def dirty(self) -> bool:
        return self.editor is not None and self.editor.value != self.saved_text

    def _changed(self) -> None:
        self.dot.set_visibility(self.dirty)
        self.save_btn.set_enabled(self.dirty)
        self._schedule_check()
        self._schedule_preview()

    # --- syntax check (JSON, YAML, TOML) -------------------------------------------------------------------------
    def _schedule_check(self) -> None:
        self._cancel_check()
        if self.editor is not None and not self.closed and self.language in syntaxcheck.LANGUAGES:
            self._check_handle = asyncio.get_running_loop().call_later(_CHECK_DELAY, self._check_later)

    def _cancel_check(self) -> None:
        if self._check_handle is not None:
            self._check_handle.cancel()
            self._check_handle = None

    def _check_later(self) -> None:
        self._check_handle = None
        if not self.closed:
            background_tasks.create(self._check_syntax(), name="syntax-check")

    async def _check_syntax(self) -> None:
        if self.editor is None or self.language not in syntaxcheck.LANGUAGES:
            return
        text = self.editor.value
        problem = await run.io_bound(syntaxcheck.check, self.language, self.rel, text)
        if self.closed or self.editor is None or self.editor.value != text:
            return                                   # the text changed meanwhile: the later check applies
        self._show_problem(problem)

    def _show_problem(self, problem: syntaxcheck.SyntaxProblem | None) -> None:
        if problem is None and self.problem is None:
            return
        self.problem = problem
        if self.editor is not None:
            self.editor.decorations = ([{"kind": "line", "line": problem.line, "class": "aw-cm-syntax-err"}]
                                       if problem else [])
            self.editor.line_tooltips = {problem.line: problem.message} if problem else {}
        self.problem_btn.set_visibility(problem is not None)
        if problem is not None:
            self.problem_btn.set_text(syntaxcheck.label(self.language or "", problem))
            self.problem_tip.text = t("editor.problem_tip", message=problem.message)

    def _reveal_problem(self) -> None:
        """Click on an error: the line comes into view, the cursor goes to the error and the editor gets focus."""
        if self.editor is not None and self.problem is not None:
            self.editor.reveal_line(self.problem.line)
            ui.run_javascript(reveal_js(self.editor.id, self.problem.line, self.problem.column))

    def goto(self, line: int | None, column: int = 1) -> None:
        """Focus into the editor and the cursor to a line (`None` = focus only). Without an editor (binary, too large)
        nothing."""
        if self.editor is not None:
            ui.run_javascript(goto_js(self.editor.id, line, column))

    def dispose(self) -> None:
        """The tab is closing: a pending check must not touch the removed widgets any more."""
        self.closed = True
        self._cancel_check()
        self._cancel_preview()
        if self.db is not None:
            self.db.close()

    def _show_banner(self, text: str) -> None:
        self.banner_text = text
        self.banner_label.set_text(text)
        self.banner.set_visibility(True)

    def _hide_banner(self) -> None:
        self.banner_text = None
        self.banner.set_visibility(False)

    # --- actions -------------------------------------------------------------------------------------------------
    async def save(self) -> bool:
        if self.editor is None or self.file is None or self._busy:
            return False
        self._busy = True
        try:
            text = self.editor.value
            try:
                fp = await run.io_bound(textio.write_text, self.path, text, self.file,
                                        expect=self.file.fingerprint)
            except textio.ExternalChange:
                self._show_banner(t("editor.changed_not_saved"))
                return False
            except OSError as exc:
                toast.notify(t("editor.save_failed", error=exc.strerror or exc), type="negative")
                return False
            self._saved(text, fp)
            return True
        finally:
            self._busy = False

    def _saved(self, text: str, fp: textio.Fingerprint) -> None:
        assert self.file is not None
        self.file = textio.TextFile(text, self.file.encoding, self.file.eol, self.file.mixed_eol,
                                    text.endswith("\n"), fp)
        self.saved_text = text
        self._hide_banner()
        self._changed()
        events.publish("message", project_id=self.ctx.id, level="info", text=t("editor.saved", path=self.rel))
        self.on_state()
        if self.on_saved is not None:
            self.on_saved(self.rel)
        self._sync_kind()                           # renamed while editing (`.txt` → `.svg`): now a new kind

    async def overwrite(self) -> None:
        """Explicitly overwrites the file on disk with the edited version (the user confirmed)."""
        if self.editor is None or self.file is None:
            return
        text = self.editor.value
        try:
            fp = await run.io_bound(textio.write_text, self.path, text, self.file, expect=None)
        except OSError as exc:
            toast.notify(t("editor.save_failed", error=exc.strerror or exc), type="negative")
            return
        self._saved(text, fp)

    async def reload(self) -> None:
        """Discards the edits and loads the content from disk."""
        if self.image is not None:
            await self._refresh_image()
            return
        try:
            self.file = await run.io_bound(textio.read_text, self.path)
        except (textio.NotText, OSError):
            await self.load()
            return
        self.saved_text = self.file.text
        self.ignored_sha = None
        if self.editor is not None:
            self.editor.set_value(self.file.text)
        self._hide_banner()
        self._changed()
        self._refresh_info()

    def keep(self) -> None:
        fp = textio.fingerprint(self.path)
        self.ignored_sha = fp.sha1 if fp else "deleted"
        self._hide_banner()

    async def check_external(self) -> None:
        if self._waiting:
            if _stat_sig(self.path) != self._waiting_sig or (self._waiting_retry and await self._readable_again()):
                await self.load()
            return
        if self.db is not None:
            if sqlitedb.signature(self.path) != self.db.sig and self.path.exists() \
                    and not await run.io_bound(sqlitedb.is_sqlite, self.path):
                await self.load()                   # no longer a database on disk (e.g. replaced with text)
            else:
                await self.db.check_external()
            return
        if self.image is not None:
            await self._check_image()
            return
        if self.file is None or self.file.fingerprint is None or self._busy:
            return
        known = self.file.fingerprint
        try:
            stat = os.stat(self.path)
        except OSError:
            stat = None
        if stat is not None and stat.st_mtime_ns == known.mtime_ns and stat.st_size == known.size:
            return
        fp = await run.io_bound(textio.fingerprint, self.path)
        if fp is None:
            if self.ignored_sha != "deleted":
                self._show_banner(t(MISSING_BANNER))
            return
        if fp.sha1 == known.sha1 and fp.size == known.size:
            self.file = textio.TextFile(self.file.text, self.file.encoding, self.file.eol, self.file.mixed_eol,
                                        self.file.final_newline, fp)
            return
        if fp.sha1 == self.ignored_sha:
            return
        if not self.dirty:
            await self.reload()
            events.publish("message", project_id=self.ctx.id, level="info",
                           text=t("editor.reloaded", path=self.rel))
            return
        self._show_banner(t("editor.changed_dirty"))
