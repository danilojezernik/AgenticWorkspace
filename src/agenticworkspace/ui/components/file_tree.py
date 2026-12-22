"""The project's file tree: lazy opening of folders, search, refresh, file selection, revealing a file, the context menu
(`tree_menu`) and keys on a row (Delete, F2/Shift+F6, Ctrl+C/X/V)."""
from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from nicegui import run, ui

from agenticworkspace.core import browsers, textio
from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops, references, tree
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import browser, git_dialogs, theme, toast, tree_menu
from agenticworkspace.ui.components.branch_menu import close_on_press, keyboard_nav, open_menu_js
from agenticworkspace.ui.components.file_dialogs import (
    delete_message,
    name_dialog,
    refactor_preview,
    search_progress,
    stem_selection,
)
from agenticworkspace.ui.components.tree_menu import MenuState, Target
from agenticworkspace.ui.preview import is_html

# A right click (or Shift+F10 / the Menu key) anywhere in the tree: the target is the row under the pointer, the root
# on the empty part. From the keyboard (button ≠ 2) the menu opens under the focused row.
_CONTEXT_JS = """(e) => { e.preventDefault(); const r = e.target.closest('.aw-tree-row');
  let x = e.clientX, y = e.clientY;
  if (e.button !== 2) { const b = (r || e.currentTarget).getBoundingClientRect();
    x = b.left + 16; y = r ? b.bottom : b.top + 8; }
  emit({rel: r ? r.dataset.awRel : '', x: Math.round(x), y: Math.round(y)}); }"""
_KEY_JS = """(e) => { if (e.repeat) return; const r = e.target.closest('.aw-tree-row');
  if (!r || e.altKey || e.metaKey) return; let k = '';
  if (e.key === 'Delete' && !e.ctrlKey && !e.shiftKey) k = 'delete';
  else if ((e.key === 'F2' && !e.ctrlKey && !e.shiftKey) || (e.key === 'F6' && e.shiftKey && !e.ctrlKey)) k = 'rename';
  else if (e.ctrlKey && !e.shiftKey) k = ({KeyC: 'copy', KeyX: 'cut', KeyV: 'paste'})[e.code] || '';
  if (!k) return; e.preventDefault(); e.stopPropagation(); emit({key: k, rel: r.dataset.awRel}); }"""

# At most this many entries per level in an excluded folder (`node_modules`, `site-packages` have thousands): the tree
# redraws on every click, so all the rows would slow down every click. A row "… and N more" tells the rest.
DIM_LEVEL_MAX = 300
# File clipboard per project (key `ctx.id`): stays on project switch and when the tree redraws.
CLIPBOARD: dict[int, fileops.Clip] = {}
# `tree.safe_join` → ValueError (e.g. a link or junction in the tree leads out of the project)
OUTSIDE = "common.outside_project"


async def _nothing(*_args) -> None:
    return None


@dataclass
class TreeHost:
    """What the tree needs from the workspace after a file operation (no effect by default)."""
    moved: Callable[[str, str], Awaitable[None]] = _nothing        # (old rel, new rel): tabs, selection
    deleted: Callable[[str], Awaitable[None]] = _nothing           # rel: close the tabs under it
    dirty: Callable[[], set[str]] = field(default=set)             # rel of open files with unsaved changes
    reload: Callable[[set[str]], Awaitable[None]] = _nothing       # rel: reload open files
    changed: Callable[[], Awaitable[None]] = _nothing              # refresh Git (changes, count)
    preview: Callable[[str], Awaitable[None]] | None = None         # rel of an HTML page: the "Preview" tab


class FileTree:
    def __init__(self, ctx: ProjectContext, on_open: Callable[[str], Awaitable[None] | None],
                 on_terminal: Callable[[str], Awaitable[None] | None] | None = None,
                 host: TreeHost | None = None) -> None:
        self.ctx = ctx
        self.on_open = on_open
        self.on_terminal = on_terminal      # (folder relative to the root; "" = root) → open a terminal in it
        self.host = host or TreeHost()
        self._target = Target("", True)     # open menu's or key's target (a dialog may redraw the tree)
        self.expanded: set[str] = set()
        self.cache: dict[str, list[tree.Entry]] = {}
        self.selected: str | None = None
        self.query = ""
        self._search_seq = 0
        self._refreshing = False
        self._rows: dict[str, ui.row] = {}             # rel_path → row of the last drawing
        self._shown: dict[str, tree.Entry] = {}        # rel_path → entry of the last drawing (menu target)
        self.search = ui.input(placeholder=t("tree.search")).props(
            "outlined dense clearable debounce=300").classes("w-full")
        self.search.on_value_change(self._on_search)
        # One context menu for the whole tree (not one per row); its items are built on opening for the target.
        # `ui.context_menu` (not `ui.menu`): without a model-value binding `show(evt)` puts the menu at the pointer; the
        # server opens it after building the items (`no-parent-event`: Quasar itself does not listen to the right click
        # on the wrapper).
        with ui.column().classes("w-full gap-0 flex-nowrap aw-tree-wrap").mark("tree-wrap") as wrap:
            self.box = ui.column().classes("w-full gap-0 flex-nowrap")
            self.menu = ui.context_menu().props("no-parent-event max-height=70vh") \
                .classes("aw-bm aw-bm-sub").mark("tree-menu")
        keyboard_nav(self.menu)
        close_on_press(wrap, self.menu)
        wrap.on("contextmenu", self._open_menu, js_handler=_CONTEXT_JS)
        wrap.on("keydown", self._on_key, js_handler=_KEY_JS)

    async def load(self) -> None:
        self.cache[""] = await run.io_bound(tree.list_dir, self.ctx, "")
        self.render()

    # --- drawing -------------------------------------------------------------------------------------------------
    def render(self) -> None:
        self.box.clear()
        self._rows = {}
        self._shown = {}
        with self.box:
            if self.query.strip():
                self._render_results()
            elif not self.cache.get(""):
                theme.empty("folder_open", t("tree.empty_folder"))
            else:
                self._render_level("", 0)

    def _render_level(self, rel: str, depth: int, dim: bool = False) -> None:
        """One level and the expanded subfolders. An excluded folder expands like any other (like in JetBrains); it and
        all its content are dimmed (`dim`), at most `DIM_LEVEL_MAX` entries per level. It stays excluded from search and
        the watcher: when expanded it refreshes on a tree refresh (a change elsewhere, the button), not on every change
        inside it."""
        entries = self.cache.get(rel, [])
        shown = entries[:DIM_LEVEL_MAX] if dim else entries
        for entry in shown:
            self._row(entry, depth, dim=dim)
            if entry.is_dir and entry.rel_path in self.expanded:
                self._render_level(entry.rel_path, depth + 1, dim or entry.excluded)
        if len(entries) > len(shown):
            more = ui.row().classes("aw-row aw-tree-row aw-dim").style(f"--aw-depth:{depth}").mark(f"tree-more:{rel}")
            more._props["data-aw-rel"] = rel        # a right click applies to the folder (e.g. Show in Explorer)
            more._props["data-aw-dir"] = "1"
            with more:
                ui.element("span").classes("aw-tree-gap")
                ui.label(t("tree.more", n=len(entries) - len(shown))).classes("aw-name")
                ui.tooltip(t("tree.dim_more_tip", n=DIM_LEVEL_MAX))

    def _row(self, entry: tree.Entry, depth: int, show_path: bool = False, dim: bool = False) -> None:
        cls = "aw-row aw-tree-row"
        if entry.excluded or dim:
            cls += " aw-dim"
        if entry.rel_path == self.selected and not entry.is_dir:
            cls += " aw-row--on"
        row = ui.row().classes(cls).style(f"--aw-depth:{depth}").props("tabindex=0")
        row._props["title"] = entry.rel_path        # the full name when shortened with "…"
        row._props["data-aw-rel"] = entry.rel_path  # the target of the menu and keys (read by the JS on the wrapper)
        if entry.is_dir:
            row._props["data-aw-dir"] = "1"
        self._rows[entry.rel_path] = row
        self._shown[entry.rel_path] = entry
        row.mark(f"tree:{entry.rel_path}")
        with row:
            for level in range(depth):      # guide lines: one vertical line per level above the row (like in JetBrains)
                ui.element("span").classes("aw-tree-guide").style(f"--aw-lvl:{level}").props("aria-hidden=true")
            if entry.is_dir:
                ui.icon("expand_more" if entry.rel_path in self.expanded else "chevron_right")
            else:
                ui.element("span").classes("aw-tree-gap")
            ui.icon(entry.icon)
            ui.label(entry.name).classes("aw-name")
            if show_path:
                parent = entry.rel_path.rpartition("/")[0]
                if parent:
                    ui.label(parent).classes("aw-note aw-mono aw-name")
        row.on("click", lambda _=None, e=entry: self._activate(e))
        row.on("keydown.enter", lambda _=None, e=entry: self._activate(e))

    def _render_results(self) -> None:
        results = self.results
        if not results:
            theme.empty("search_off", t("tree.no_results"))
            return
        for rel in results:
            name = rel.rpartition("/")[2]
            self._row(tree.Entry(name, rel, False, tree.icon_for(name), False), 0, show_path=True)

    results: list[str] = []

    # --- events --------------------------------------------------------------------------------------------------
    async def _activate(self, entry: tree.Entry) -> None:
        if entry.is_dir:
            if entry.rel_path in self.expanded:
                self.expanded.discard(entry.rel_path)
            else:
                self.expanded.add(entry.rel_path)
                if entry.rel_path not in self.cache:
                    self.cache[entry.rel_path] = await run.io_bound(tree.list_dir, self.ctx, entry.rel_path)
            self.render()
            self._focus(entry.rel_path)
            return
        self.selected = entry.rel_path
        self.render()
        self._focus(entry.rel_path)
        result = self.on_open(entry.rel_path)
        if result is not None:
            await result

    # --- context menu and keys ---------------------------------------------------------------------------------
    def _target_for(self, rel: object) -> Target:
        """The row of the last drawing or the root (the empty part of the tree, an unknown or stale path)."""
        entry = self._shown.get(rel) if isinstance(rel, str) else None
        return Target(entry.rel_path, entry.is_dir) if entry is not None else Target("", True)

    def _menu_state(self, target: Target | None = None) -> MenuState:
        """State for the menu or key; the browser list (registry) only for an HTML page in the menu."""
        html = target is not None and not target.is_dir and is_html(target.rel)
        return MenuState(CLIPBOARD.get(self.ctx.id), self.ctx.is_git, self.on_terminal is not None,
                         preview=self.host.preview is not None, browsers=browsers.cached() if html else None)

    def _open_menu(self, e) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        try:
            x, y = int(args.get("x", 0)), int(args.get("y", 0))
        except (TypeError, ValueError):
            x = y = 0
        self._target = self._target_for(args.get("rel"))
        self.menu.clear()
        with self.menu:
            tree_menu.render(self._target, self._menu_state(self._target), self.on_action, self.menu.close)
        # menu updates reach the browser before this message: when shown, the items already match the target
        ui.run_javascript(open_menu_js(self.menu, x, y))

    async def _on_key(self, e) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        key = args.get("key")
        if key not in ("delete", "rename", "copy", "cut", "paste"):
            return
        target = self._target_for(args.get("rel"))
        if tree_menu.reason(key, target, self._menu_state()):
            return
        self._target = target
        await self.on_action(key, target.rel)

    async def on_action(self, key: str, rel: str | None) -> None:
        """An action from the menu or a key for the target `self._target` (`rel` is its path)."""
        target = self._target if self._target.rel == (rel or "") else self._target_for(rel or "")
        if key in ("copy", "cut"):
            mode: Literal["copy", "cut"] = "copy" if key == "copy" else "cut"
            CLIPBOARD[self.ctx.id] = fileops.Clip(target.rel, target.is_dir, mode)
        elif key in ("copy_abs", "copy_rel"):
            try:
                text = fileops.abs_path(self.ctx, target.rel) if key == "copy_abs" else fileops.project_path(target.rel)
            except ValueError:
                toast.notify(t(OUTSIDE), type="warning")
                return
            ui.clipboard.write(text)
            toast.notify(t("tree.copied", text=text), type="info")
        elif key == "reveal":
            try:
                await run.io_bound(fileops.reveal, self.ctx, target.rel)
            except fileops.FileOpError as exc:
                toast.notify(str(exc), type="warning")
            except ValueError:
                toast.notify(t(OUTSIDE), type="warning")
            except OSError as exc:
                toast.notify(t("tree.reveal_failed", error=exc.strerror or exc), type="negative")
        elif key == "preview" and self.host.preview is not None:
            await self.host.preview(target.rel)
        elif key.startswith("browser:"):
            try:
                path = tree.safe_join(self.ctx, target.rel)
            except ValueError:
                toast.notify(t(OUTSIDE), type="warning")
                return
            await browser.open_in(path, key.removeprefix("browser:"))
        elif key == "terminal" and self.on_terminal is not None:
            result = self.on_terminal(fileops.target_dir(target.rel, target.is_dir))
            if inspect.isawaitable(result):
                await result
        elif key.startswith("new:"):
            await self._new(target, key.removeprefix("new:"))
        elif key == "rename":
            await self._rename(target)
        elif key == "refactor_rename":
            await self._refactor_rename(target)
        elif key == "paste":
            await self._paste(target)
        elif key == "delete":
            await self._delete(target)
        elif key == "gitignore":
            await self._gitignore(target)

    # --- file operations -----------------------------------------------------------------------------------------
    def _list(self, rel: str) -> list[tree.Entry]:
        try:
            return tree.list_dir(self.ctx, rel)
        except ValueError:                  # a path outside the project
            return []

    async def _reload_dirs(self, dirs: set[str]) -> None:
        """Reads the shown folders again (the root and those already read)."""
        for rel in sorted(dirs):
            if rel == "" or rel in self.cache:
                self.cache[rel] = await run.io_bound(self._list, rel)

    async def _show(self, rel: str, *, select: bool = False) -> None:
        """Shows a new or moved item: freshly reads and expands the parent folders, draws, focuses the row."""
        parent = ""
        chain = [""]
        for part in rel.split("/")[:-1]:
            parent = f"{parent}/{part}" if parent else part
            chain.append(parent)
        for folder in chain:
            self.cache[folder] = await run.io_bound(self._list, folder)
            if folder:
                self.expanded.add(folder)
        if select:
            self.selected = rel
        if self.query:
            self.query, self.results = "", []
            self._search_seq += 1
            self.search.value = ""
        self.render()
        self._focus(rel)

    async def _moved(self, old: str, new: str) -> None:
        """After a rename or move `old` → `new`: expansion, selection and the clipboard follow; folders are read again
        (cached entries under `old` have old paths)."""
        self.expanded = {fileops.remap(r, old, new) for r in self.expanded}
        for key in [k for k in self.cache if fileops.under(k, old)]:
            del self.cache[key]
        if self.selected is not None:
            self.selected = fileops.remap(self.selected, old, new)
        self.results = [fileops.remap(r, old, new) for r in self.results]      # search matches in the tree
        clip = CLIPBOARD.get(self.ctx.id)
        if clip is not None and fileops.under(clip.rel, old):
            CLIPBOARD[self.ctx.id] = dataclasses.replace(clip, rel=fileops.remap(clip.rel, old, new))
        await self._reload_dirs({old.rpartition("/")[0], new.rpartition("/")[0]})
        for folder in sorted(d for d in self.expanded if fileops.under(d, new)):
            self.cache[folder] = await run.io_bound(self._list, folder)
        self.render()

    async def _new(self, target: Target, kind_key: str) -> None:
        kind = next((k for k in fileops.NEW_KINDS if k.key == kind_key), None)
        if kind is None:
            return
        parent = fileops.target_dir(target.rel, target.is_dir)
        created: list[str] = []

        async def submit(name: str) -> str | None:
            try:
                created.append(await run.io_bound(fileops.create, self.ctx, parent, name, kind))
            except fileops.FileOpError as exc:
                return str(exc)
            except ValueError:
                return t(OUTSIDE)
            except OSError as exc:
                return t("tree.create_failed", error=exc.strerror or exc)
            return None

        if await name_dialog(kind.title, ok_label=t("tree.dialog.create"), marker="tree-new", submit=submit) is None \
                or not created:
            return
        rel = created[0]
        await self.host.changed()
        await self._show(rel, select=not kind.is_dir)
        if not kind.is_dir:
            result = self.on_open(rel)
            if inspect.isawaitable(result):
                await result

    async def _rename(self, target: Target) -> None:
        old = target.rel
        name = old.rpartition("/")[2]
        renamed: list[str] = []

        async def submit(new_name: str) -> str | None:
            try:
                renamed.append(await run.io_bound(fileops.rename, self.ctx, old, new_name))
            except fileops.FileOpError as exc:
                return str(exc)
            except ValueError:
                return t(OUTSIDE)
            except OSError as exc:
                return t("tree.rename_failed", error=exc.strerror or exc)
            return None

        await name_dialog(t("common.rename"), value=name, select=stem_selection(name, target.is_dir), unchanged=name,
                          ok_label=t("common.rename"), marker="tree-rename",
                          submit=submit)
        if not renamed:
            return
        new = renamed[0]
        await self._moved(old, new)
        await self.host.moved(old, new)
        await self.host.changed()
        self._focus(new)

    async def _refactor_rename(self, target: Target) -> None:
        """Rename and update text references: name → search (progress, cancel) → preview → write."""
        old = target.rel
        name = old.rpartition("/")[2]
        chosen: list[str] = []

        async def submit(new_name: str) -> str | None:
            try:
                problem = await run.io_bound(fileops.rename_problem, self.ctx, old, new_name)
            except (OSError, ValueError) as exc:
                return t("tree.rename_impossible", error=getattr(exc, "strerror", None) or exc)
            if problem:
                return problem
            chosen.append(new_name)
            return None

        await name_dialog(t("tree.refactor.title"), value=name, select=stem_selection(name, target.is_dir),
                          unchanged=name, ok_label=t("tree.dialog.next"), marker="tree-refactor", submit=submit)
        if not chosen:
            return
        new_name = chosen[0]
        try:
            found = await search_progress(
                t("tree.refactor.title"),
                lambda state: references.find_references(self.ctx, old, target.is_dir, new_name, state))
        except Exception as exc:            # runs in the background: else an error goes unnoticed
            toast.notify(t("tree.refactor.search_failed", error=exc), type="negative")
            return
        if found is None or found.cancelled:
            return
        refs = await refactor_preview(found, self.host.dirty(), old=name, new=new_name)
        if refs is None:
            return
        try:
            new = await run.io_bound(fileops.rename, self.ctx, old, new_name)
        except (fileops.FileOpError, OSError) as exc:
            toast.notify(t("tree.rename_failed", error=getattr(exc, "strerror", None) or exc), type="negative")
            return
        await self._moved(old, new)
        await self.host.moved(old, new)
        failed = await run.io_bound(references.apply, self.ctx, refs, found.fingerprints, old, new) if refs else []
        await self.host.reload({fileops.remap(r.rel_path, old, new) for r in refs})
        await self.host.changed()
        self._focus(new)
        if failed:
            toast.notify(t("tree.refactor.update_failed", files="\n".join(failed)), type="warning",
                         multi_line=True)
        else:
            toast.notify(t("tree.refactor.done", n=len(refs)), type="positive")

    async def _paste(self, target: Target) -> None:
        clip = CLIPBOARD.get(self.ctx.id)
        if clip is None:
            return
        dest = fileops.target_dir(target.rel, target.is_dir)
        try:
            new = await run.io_bound(fileops.paste, self.ctx, clip, dest)
        except fileops.SourceMissing as exc:
            CLIPBOARD.pop(self.ctx.id, None)
            toast.notify(str(exc), type="warning")
            return
        except fileops.NameConflict as exc:
            new = await self._paste_as(clip, dest, exc.suggestion)
            if new is None:
                return
        except fileops.FileOpError as exc:
            toast.notify(str(exc), type="warning")
            return
        except ValueError:
            toast.notify(t(OUTSIDE), type="warning")
            return
        except OSError as exc:
            toast.notify(t("tree.paste_failed", error=exc.strerror or exc), type="negative")
            return
        if new is None:                     # cut and paste into the same folder
            return
        if clip.mode == "cut":
            CLIPBOARD.pop(self.ctx.id, None)
            await self._moved(clip.rel, new)
            await self.host.moved(clip.rel, new)
        await self.host.changed()
        await self._show(new)

    async def _paste_as(self, clip: fileops.Clip, dest: str, suggestion: str) -> str | None:
        """The name already exists in the target folder: a dialog with a new name (suggestion `name-copy.ext`)."""
        src_name = clip.rel.rpartition("/")[2]
        pasted: list[str | None] = []

        async def submit(name: str) -> str | None:
            try:
                pasted.append(await run.io_bound(fileops.paste, self.ctx, clip, dest, name))
            except fileops.FileOpError as exc:
                return str(exc)
            except ValueError:
                return t(OUTSIDE)
            except OSError as exc:
                return t("tree.paste_failed", error=exc.strerror or exc)
            return None

        note = t("tree.paste_exists", name=src_name, folder=dest or self.ctx.root.name)
        await name_dialog(t("editor.menu.paste"), value=suggestion, note=note, ok_label=t("editor.menu.paste"),
                          marker="tree-paste",
                          submit=submit)
        return pasted[0] if pasted else None

    async def _delete(self, target: Target) -> None:
        rel = target.rel
        name = rel.rpartition("/")[2]
        wsl = fileops.is_wsl_path(self.ctx)
        try:
            files = await run.io_bound(fileops.count_files, self.ctx, rel) if target.is_dir else 0
            trash = not wsl and await run.io_bound(fileops.trash_available, self.ctx, rel)
        except ValueError:
            toast.notify(t(OUTSIDE), type="warning")
            return
        unsaved = len({r for r in self.host.dirty() if fileops.under(r, rel)})
        if not await git_dialogs.confirm(t("common.delete"), delete_message(name, target.is_dir, files, unsaved, wsl),
                                         t("tree.delete.permanently") if wsl else t("common.delete")):
            return
        if not wsl and not trash and not await git_dialogs.confirm(
                t("common.delete"), t("tree.delete.no_trash"), t("tree.delete.permanently")):
            return
        try:
            await run.io_bound(lambda: fileops.delete(self.ctx, rel, permanent=wsl or not trash))
        except fileops.FileOpError as exc:
            toast.notify(str(exc), type="warning")
            return
        except ValueError:
            toast.notify(t(OUTSIDE), type="warning")
            return
        except OSError as exc:
            toast.notify(t("tree.delete.failed", error=exc.strerror or exc), type="negative")
            return
        self.expanded = {r for r in self.expanded if not fileops.under(r, rel)}
        for key in [k for k in self.cache if fileops.under(k, rel)]:
            del self.cache[key]
        if self.selected is not None and fileops.under(self.selected, rel):
            self.selected = None
        self.results = [r for r in self.results if not fileops.under(r, rel)]     # search matches in the tree
        clip = CLIPBOARD.get(self.ctx.id)
        if clip is not None and fileops.under(clip.rel, rel):
            CLIPBOARD.pop(self.ctx.id, None)
        await self.host.deleted(rel)
        await self.host.changed()
        await self._reload_dirs({rel.rpartition("/")[0]})
        self.render()

    async def _gitignore(self, target: Target) -> None:
        try:
            result = await run.io_bound(fileops.add_to_gitignore, self.ctx, target.rel, target.is_dir)
        except fileops.FileOpError as exc:
            toast.notify(str(exc), type="warning")
            return
        except textio.ExternalChange:
            toast.notify(t("tree.gitignore.changed"), type="warning")
            return
        except (OSError, ValueError, textio.NotText) as exc:
            toast.notify(t("tree.gitignore.failed", error=getattr(exc, "strerror", None) or exc), type="negative")
            return
        if result.added:
            toast.notify(t("tree.gitignore.added", line=result.line), type="positive")
        else:
            toast.notify(t("tree.gitignore.already"), type="info")
        if result.tracked:
            name = target.rel.rpartition("/")[2]
            toast.notify(t("tree.gitignore.tracked", name=name), type="warning")
        await self.host.changed()
        await self.refresh()

    def _focus(self, rel: str) -> None:
        """A redraw replaces all rows: return the focus to the activated row, otherwise it falls to <body> (a panel
        without focus = grey selection, keys no longer work in the tree). Like in IntelliJ the focus stays in the
        Project view."""
        row = self._rows.get(rel)
        if row is not None:
            ui.run_javascript(f"getHtmlElement({row.id})?.focus({{preventScroll: true}})")

    async def reveal(self, rel: str) -> None:
        """Shows a file in the tree (e.g. after a choice in "Search everywhere"): expands the parent folders, selects it
        and scrolls the row into view. The tree search is cleared so the tree is visible. Does not take the focus (it
        stays with the editor). A path outside the project changes nothing; in an excluded folder the folders expand
        like others (the row may be missing if it is past `DIM_LEVEL_MAX`)."""
        rel = rel.replace("\\", "/").strip("/")
        if not rel:
            return
        parent = ""
        try:
            for part in rel.split("/")[:-1]:
                parent = f"{parent}/{part}" if parent else part
                if parent not in self.cache:
                    self.cache[parent] = await run.io_bound(tree.list_dir, self.ctx, parent)
                self.expanded.add(parent)
        except ValueError:                  # a path outside the project
            return
        self.selected = rel
        if self.query:
            self.query, self.results = "", []
            self._search_seq += 1           # the answer of a search still running is stale
            self.search.value = ""          # `_on_search` sees an unchanged query and does not draw again
        self.render()
        row = self._rows.get(rel)
        if row is not None:
            ui.run_javascript(f"getHtmlElement({row.id})?.scrollIntoView({{block: 'nearest'}})")

    async def _on_search(self, event) -> None:
        if (event.value or "") == self.query:       # cleared by `reveal`: the tree is already drawn
            return
        self.query = event.value or ""
        self._search_seq += 1
        seq = self._search_seq
        if not self.query.strip():
            self.results = []
            self.render()
            return
        found = await run.io_bound(tree.search_files, self.ctx, self.query)
        if seq != self._search_seq:          # stale answer
            return
        self.results = found
        self.render()

    async def refresh(self) -> None:
        """Reads all expanded folders again; draws only if something changed."""
        if self._refreshing:
            return
        self._refreshing = True
        try:
            keys = [""] + sorted(k for k in self.expanded if k in self.cache)
            fresh = {k: await run.io_bound(tree.list_dir, self.ctx, k) for k in keys}
            changed = any(self.cache.get(k) != v for k, v in fresh.items())
            self.cache.update(fresh)
            if changed and not self.query.strip():
                self.render()
        finally:
            self._refreshing = False
