"""Centre of the main window: editors, diffs, HTML page previews and chats in tab groups, host of the file tree."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING

from nicegui import run

from agenticworkspace import settings
from agenticworkspace.chat import links
from agenticworkspace.chat import session as chats
from agenticworkspace.core import images, sqlitedb, textio
from agenticworkspace.git import status as gitstatus
from agenticworkspace.i18n import t
from agenticworkspace.projects import fileops
from agenticworkspace.projects import tree as project_tree
from agenticworkspace.ui import preview
from agenticworkspace.ui.components import dialogs, toast
from agenticworkspace.ui.components.chat_tab import ChatTab, drop_tokens
from agenticworkspace.ui.components.chat_tab import tab_key as chat_key
from agenticworkspace.ui.components.diff_tab import DiffTab, tab_key
from agenticworkspace.ui.components.editor_tab import EditorTab
from agenticworkspace.ui.components.preview_tab import PreviewTab
from agenticworkspace.ui.components.preview_tab import tab_key as preview_key

from . import memory

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")
# saving in the editor refreshes previews at once; the folder watcher soon reports the same change (debounce 400 ms
# + the loop's wait) — in this window it is not counted again, so the page does not load twice
SAVE_ECHO_S = 2.0
# changes within this window give one page load: several watchers can report the same change (a page still waiting
# for a reconnect has its own), saving several files arrives in several batches
RELOAD_DELAY_S = 0.25


def rel_to_git(file_path: str, git_root: str) -> str | None:
    """A path from the Claude Code tool (absolute, Windows) relative to the repository root, as Git tracks it
    (`a/b.py`). Letter case is ignored (Windows); a relative path, a path outside the repository or the root itself →
    None."""
    path, root = PureWindowsPath(file_path), PureWindowsPath(git_root)
    if not path.is_absolute() or not root.is_absolute():
        return None
    try:
        rel = path.relative_to(root)
    except ValueError:
        return None
    return rel.as_posix() if rel.parts else None


def chat_status(chat: chats.ChatSession) -> str:
    """Status bar text for the active chat tab (empty when the chat is idle and seen)."""
    if chat.agent_state == "waiting":
        if chat.waiting_trust:
            return t("workspace.chat_status.waiting_you")
        return t("workspace.chat_status.waiting_permission")
    if chat.active:
        return t("workspace.chat_status.running")
    if chat.agent_state == "finished":
        return t("workspace.chat_status.finished")
    return ""


class CentreTabs:
    """Editors, diffs and chats in the centre, the host of the file tree, and the status text."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.editors: dict[str, EditorTab] = {}
        self.diffs: dict[str, DiffTab] = {}
        self.chats: dict[str, ChatTab] = {}
        self.previews: dict[str, PreviewTab] = {}
        self._saved_at: dict[str, float] = {}       # rel → when the editor saved it (`SAVE_ECHO_S`)
        self._reload_handle: asyncio.TimerHandle | None = None
        self._closing: set[str] = set()             # closing a chat is running (the confirmation window is open)
        self._last_chat: str | None = None          # the Chat tab that was active last (target of the input history)

    def tabs_all(self) -> dict:
        return {**self.editors, **self.diffs, **self.previews, **self.chats,
                **(self.ws.dock.centre_items() if self.ws.dock is not None else {})}

    def active_editor(self) -> EditorTab | None:
        """The editor of the active tab of the active centre group."""
        key = self.ws.chrome.groups.active_key()
        return self.editors.get(key) if key else None

    def groups_changed(self) -> None:
        """Switching a tab or group, a new/closed tab, the divider ratio: the status bar and the visible terminals; the
        layout is remembered for returning to the project."""
        memory.LAYOUT[self.ws.ctx.id] = self.ws.chrome.groups.tree.snapshot()
        key = self.ws.chrome.groups.active_key()
        if key in self.chats:
            self._last_chat = key
        self.update_status()
        if self.ws.dock is not None:
            self.ws.dock.fit_centre()
            self.ws.dock.mark_seen()                 # an agent tab selected: "done" is seen
            self.mark_chats_seen()
            self.ws.dock.centre_changed()            # a session tab selected: focus into the terminal

    def tab_moved(self, key: str) -> None:
        """The tab was moved to another group (the browser draws it anew)."""
        editor = self.editors.get(key)
        if editor is not None:
            if editor.editor is not None:
                # CodeMirror takes the text from the last server update when redrawn (like EditorTab.retarget)
                editor.editor.update()
        elif key in self.chats:
            self.chats[key].remount()
        elif self.ws.dock is not None:
            self.ws.dock.remount(key)

    def update_status(self) -> None:
        key = self.ws.chrome.groups.active_key()
        ed = self.editors.get(key) if key else None
        chat = self.chats.get(key) if key else None
        extra = ed.status_text if ed else chat_status(chat.chat) if chat else ""
        self.ws.chrome.status_env.set_text(f"{self.ws.ctx.env.label} · {extra}" if extra else self.ws.ctx.env.label)

    async def focus_search(self) -> None:
        self.ws.chrome.select_view("project")
        self.ws.tree.search.run_method("focus")

    async def open_file(self, rel: str) -> None:
        existing = self.editors.get(rel)
        if existing is not None:
            self.ws.chrome.groups.activate(rel)            # already open: shown in its group, which becomes active
            return
        home = self.ws.chrome.groups.tree.group_of(rel)    # layout restore: the key is already in its group
        gid = home.id if home is not None else None
        try:
            editor = EditorTab(self.ws.ctx, rel, *self.ws.chrome.groups.host(gid), self.ws.state.cm_theme,
                               on_close=self.close_editor, on_state=self.update_status, on_preview=self.open_preview,
                               on_saved=self.file_saved)
        except ValueError:
            if home is not None:
                self.ws.chrome.groups.tree.remove(rel)
                self.ws.chrome.groups.refresh_layout()
            toast.notify(t("common.outside_project"), type="warning")
            return
        self.editors[rel] = editor
        self.ws.chrome.groups.register(rel, gid)
        if not self.ws.state.restoring:             # a restore keeps the full list saved (see the end of the build)
            memory.OPEN_FILES[self.ws.ctx.id] = list(self.editors)
        await editor.load()
        # another tab was selected while loading (a click in the tree or on a tab): the focus stays there
        if not self.ws.state.restoring and rel in self.editors and self.ws.chrome.groups.active_key() == rel:
            self.ws.chrome.groups.activate(rel)
        self.update_status()

    async def open_found(self, rel: str, line: int | None) -> None:
        """A match from "Search Everywhere": opens the file, shows it in the tree and for a text match jumps to the
        line."""
        await self.open_file(rel)
        await self.ws.tree.reveal(rel)
        editor = self.editors.get(rel)
        if editor is not None:
            editor.goto(line)           # without a line only the focus: typing goes into the open file

    async def terminal_here(self, rel_dir: str) -> None:
        """Right click in the tree → a terminal in the chosen folder (the bottom panel, like JetBrains "Open In
        Terminal")."""
        try:
            folder = project_tree.safe_join(self.ws.ctx, rel_dir)
        except ValueError:
            toast.notify(t("common.outside_project"), type="warning")
            return
        if not await run.io_bound(folder.is_dir):
            toast.notify(t("workspace.folder_gone", name=rel_dir or self.ws.ctx.root.name), type="warning")
            return
        await self.ws.dock.new_terminal("bottom", cwd=str(folder))

    async def close_editor(self, editor: EditorTab) -> bool:
        """Close the editor; asks when there are unsaved changes. False = cancel (or saving failed)."""
        if editor.dirty:
            choice = await dialogs.confirm_unsaved(editor.name)
            if choice == "cancel" or (choice == "save" and not await editor.save()):
                return False
        self.drop_editor(editor)
        return True

    async def close_key(self, key: str) -> bool:
        """Close from the centre tab menu (any kind of tab), with the same questions as the × button."""
        if key in self.editors:
            return await self.close_editor(self.editors[key])
        if key in self.diffs:
            self.close_diff(self.diffs[key])
            return True
        if key in self.previews:
            self.close_preview(self.previews[key])
            return True
        if key in self.chats:
            return await self.close_chat(self.chats[key])
        if self.ws.dock is not None and key in self.ws.dock.items:
            return await self.ws.dock.close(key)
        return True

    def drop_editor(self, editor: EditorTab) -> None:
        """Remove an editor tab without asking (after a confirmed close or after the file was deleted in the tree)."""
        self.editors.pop(editor.rel, None)
        editor.dispose()
        memory.OPEN_FILES[self.ws.ctx.id] = list(self.editors)
        self.ws.chrome.groups.discard(editor.rel, editor.tab, editor.panel)
        self.update_status()

    async def open_diff(self, change: gitstatus.FileChange) -> None:
        key = tab_key(change)
        if key in self.diffs:
            self.ws.chrome.groups.activate(key)
            await self.diffs[key].load()
            return
        item = DiffTab(self.ws.ctx, change, *self.ws.chrome.groups.host(), self.close_diff)
        self.diffs[key] = item
        self.ws.chrome.groups.register(key)
        await item.load()
        if key in self.diffs:
            self.ws.chrome.groups.activate(key)
        self.update_status()

    def close_diff(self, item: DiffTab) -> None:
        self.diffs.pop(item.key, None)
        self.ws.chrome.groups.discard(item.key, item.tab, item.panel)
        self.update_status()

    # --- HTML page preview -------
    async def open_preview(self, rel: str) -> None:
        """The "Preview" tab next to the code (like "Open Preview to the Side"): in the group next to this page's
        editor, without one in a new group on the right; a page with no open editor goes to the active group. One
        already open is shown and refreshed."""
        groups = self.ws.chrome.groups
        key = preview_key(rel)
        item = self.previews.get(key)
        if item is not None:
            groups.activate(key)
            item.reload()
            return
        home = groups.tree.group_of(rel)
        everyone = groups.tree.groups()
        gid, split = None, False
        if home is not None and len(everyone) > 1:
            i = everyone.index(home)
            gid = (everyone[i + 1] if i + 1 < len(everyone) else everyone[i - 1]).id
        elif home is not None:
            gid, split = home.id, True
        item = PreviewTab(self.ws.ctx, rel, *groups.host(gid), on_close=self.close_preview)
        self.previews[key] = item
        groups.register(key, gid)
        if split:
            groups.split(key, "right")
        groups.activate(key)
        self.update_status()

    def close_preview(self, item: PreviewTab) -> None:
        item.close()
        self.previews.pop(item.key, None)
        self.ws.chrome.groups.discard(item.key, item.tab, item.panel)
        self.update_status()

    def file_saved(self, rel: str) -> None:
        """The editor saved a file: previews refresh at once (they do not wait for the folder watcher)."""
        if not preview.is_web(rel):
            return
        self._saved_at[rel] = time.monotonic()
        self._reload_soon()

    def files_changed(self, paths: list[str] | None) -> None:
        """Folder watcher: a changed web file (page, style, script, image …) refreshes the previews. The echo of a save
        from the editor (`SAVE_ECHO_S`) is not counted again."""
        if not self.previews or not paths:
            return
        now = time.monotonic()
        if any(preview.is_web(p) and now - self._saved_at.get(p, -SAVE_ECHO_S) >= SAVE_ECHO_S for p in paths):
            self._reload_soon()

    def _reload_soon(self) -> None:
        if self.previews and self._reload_handle is None:
            self._reload_handle = asyncio.get_running_loop().call_later(RELOAD_DELAY_S, self._reload_previews)

    def _reload_previews(self) -> None:
        self._reload_handle = None
        for item in list(self.previews.values()):
            if not item.frame.is_deleted:            # the page was closed meanwhile
                item.reload()

    def dispose_previews(self) -> None:
        """The page was deleted (`Lifecycle.teardown`): preview tokens are no longer valid, a pending load is
        dropped."""
        for item in self.previews.values():
            item.close()
        if self._reload_handle is not None:
            self._reload_handle.cancel()
            self._reload_handle = None

    def _drop_previews(self, rel: str) -> None:
        """The page under `rel` is gone (deleted): the frame would show "The file is not in the project."."""
        for item in [p for p in self.previews.values() if fileops.under(p.rel, rel)]:
            self.close_preview(item)

    def _move_previews(self, old: str, new: str) -> None:
        """A rename or move: the preview follows the page (its place in the group stays). A name that is no longer an
        HTML page (`index.html` → `index.txt`) closes the preview — the frame would show bare text."""
        for item in [p for p in self.previews.values() if fileops.under(p.rel, old)]:
            new_rel = fileops.remap(item.rel, old, new)
            if not preview.is_html(new_rel):
                self.close_preview(item)
                continue
            old_key = item.key
            item.retarget(new_rel)
            self.previews[item.key] = self.previews.pop(old_key)
            self.ws.chrome.groups.tree.rename_key(old_key, item.key)

    # --- chats (Claude Code through the Agent SDK) ---
    async def new_chat(self, gid: str | None = None) -> None:
        """"New task": a new Chat in the Windows environment, elsewhere (WSL) the task form in the terminal."""
        if self.ws.ctx.env.kind != "windows":
            self.ws.dock.new_task(gid)
            return
        self.open_chat(chats.get().new(self.ws.ctx), gid)

    def open_chat(self, chat: chats.ChatSession, gid: str | None = None, *, activate: bool = True) -> ChatTab:
        """A chat tab in group `gid` (the active one by default); a chat already open is only shown."""
        key = chat_key(chat.id)
        tab = self.chats.get(key)
        if tab is None:
            tab = ChatTab(chat, *self.ws.chrome.groups.host(gid), on_close=self._close_chat_tab,
                          on_diff=self.open_chat_diff, on_open=self.open_chat_file)
            self.chats[key] = tab
            self.ws.chrome.groups.register(key, gid)
        if activate:
            self.ws.chrome.groups.activate(key)
        self.update_status()
        return tab

    def _chat_of_record(self, record_id: int) -> chats.ChatSession | None:
        return next((c for c in chats.get().for_project(self.ws.ctx.id) if c.record_id == record_id), None)

    def chat_title(self, record_id: int) -> str | None:
        """Title of the open chat with record `record_id`; None = the chat is closed."""
        chat = self._chat_of_record(record_id)
        return chat.title if chat is not None else None

    def open_chat_record(self, record_id: int) -> None:
        """Input history "Open chat": shows the chat in which the input was sent."""
        chat = self._chat_of_record(record_id)
        if chat is None:
            toast.notify(t("workspace.chat_closed"))
            return
        self.open_chat(chat)

    def insert_prompt(self, text: str) -> None:
        """Input history: the text into the Chat input — the active one, otherwise the last used, otherwise a new
        one."""
        if not drop_tokens(text).strip():
            toast.notify(t("workspace.only_images"), "warning")
            return
        key = self.ws.chrome.groups.active_key()
        tab = self.chats.get(key) if key else None
        if tab is None and self._last_chat is not None:
            tab = self.chats.get(self._last_chat)
        if tab is None and self.chats:              # after a start (restored chats were not active yet): the last one
            tab = list(self.chats.values())[-1]
        if tab is None:
            if self.ws.ctx.env.kind != "windows":
                toast.notify(t("workspace.no_chat"), "warning")
                return
            tab = self.open_chat(chats.get().new(self.ws.ctx))
        else:
            self.ws.chrome.groups.activate(tab.key)
        tab.insert(text)

    def adopt_chats(self) -> None:
        """On page build: the project's chats (live and restored from the database) in their group of the saved layout,
        otherwise in the active one; the selected tab stays as it is."""
        for chat in chats.get().for_project(self.ws.ctx.id):
            home = self.ws.chrome.groups.tree.group_of(chat_key(chat.id))
            self.open_chat(chat, home.id if home is not None else None, activate=False)

    async def close_chat(self, tab: ChatTab) -> bool:
        """Close the tab and forget the chat (the database record is deleted). While it answers it asks (setting
        `terminal.on_close`, as for terminal sessions). False = the user cancelled."""
        if tab.key in self._closing:
            return False                                # the same tab is already closing (the window is open)
        self._closing.add(tab.key)
        try:
            chat = tab.chat
            if chat.active and settings.get("terminal.on_close") == "ask" \
                    and not await dialogs.confirm_close_session(chat.title, self.ws.ctx.env.label):
                return False
            self.chats.pop(tab.key, None)
            tab.dispose()
            self.ws.chrome.groups.discard(tab.key, tab.tab, tab.panel)
            self.update_status()
            await chats.get().forget(chat.id)
            return True
        finally:
            self._closing.discard(tab.key)

    async def _close_chat_tab(self, tab: ChatTab) -> None:
        await self.close_chat(tab)

    def mark_chats_seen(self) -> None:
        """"Done" on chats the user sees (the group's active tab, the window in front) is seen."""
        if self.ws.dock is None:
            return
        for key in self.ws.dock.seen_keys():
            tab = self.chats.get(key)
            if tab is not None:
                tab.chat.mark_seen()

    def chats_changed(self) -> None:
        """The state of some chat changed: "done" on a visible tab is seen, the status bar."""
        self.mark_chats_seen()
        self.update_status()

    async def open_chat_file(self, path: str, line: int | None) -> bool:
        """A link to a file in a chat reply: the editor on its line, the file shown in the tree. False = not for the
        editor (outside the project, binary, too large) — the chat tab shows such a file in Explorer."""
        rel = await run.io_bound(self._editor_rel, path)
        if rel is None:
            return False
        await self.open_found(rel, line)
        return rel in self.editors

    def _editor_rel(self, path: str) -> str | None:
        """The project file at `path` as the editor names it: relative, with the names as they are on disk (`SRC/A.py`
        is `src/a.py` — one tab per file). None = outside the project, or nothing the editor shows (text, an image, an
        SQLite database). Reads the disk."""
        ctx = self.ws.ctx
        rel = links.inside(str(ctx.root), path)
        if rel is None:
            return None
        try:
            file = project_tree.safe_join(ctx, rel)
            rel = links.inside(os.path.realpath(ctx.root), os.path.realpath(file))
            if images.kind_for(file.name) is not None:
                # an image over the preview limit the editor would only offer to another program
                shows = os.stat(file).st_size <= images.MAX_BYTES
            else:
                shows = textio.is_text(file) or sqlitedb.is_sqlite(file)
        except (ValueError, OSError):
            return None
        return rel if rel is not None and shows else None

    async def open_chat_diff(self, file_path: str) -> None:
        """"Diffs" when editing in a chat: the existing diff tab for the file from the Git state."""
        root = self.ws.ctx.git_root
        rel = rel_to_git(file_path, str(root)) if root is not None else None
        if rel is None:
            toast.notify(t("workspace.no_changes"))
            return
        change = self._find_change(rel)
        if change is None:                          # the Git state may be older than the edit: read it again
            await self.ws.git_status.refresh_changes()
            change = self._find_change(rel)
        if change is None:
            toast.notify(t("workspace.no_changes"))
            return
        await self.open_diff(change)

    def _find_change(self, rel: str) -> gitstatus.FileChange | None:
        status = self.ws.state.status
        if status is None:
            return None
        want = rel.casefold()                       # Windows: the letter case in the tool's path may differ
        for group in (status.unstaged, status.staged, status.untracked):
            for change in group:
                if change.path.casefold() == want:
                    return change
        return None

    # --- tree: file operations move or close open tabs ---------------------------
    async def tree_moved(self, old: str, new: str) -> None:
        """A rename or move in the tree: open editors and previews under `old` get the new path (their place in the
        group and the order stay)."""
        self._move_previews(old, new)
        items = list(self.editors.items())
        self.editors.clear()
        for rel, editor in items:
            if fileops.under(rel, old):
                new_rel = fileops.remap(rel, old, new)
                editor.retarget(new_rel)
                self.ws.chrome.groups.tree.rename_key(rel, new_rel)
                rel = new_rel
            self.editors[rel] = editor
        memory.OPEN_FILES[self.ws.ctx.id] = list(self.editors)
        self.ws.chrome.groups.refresh_layout()
        self.groups_changed()

    async def tree_deleted(self, rel: str) -> None:
        for editor in [e for r, e in self.editors.items() if fileops.under(r, rel)]:
            self.drop_editor(editor)
        self._drop_previews(rel)

    def tree_dirty(self) -> set[str]:
        return {e.rel for e in self.editors.values() if e.dirty}

    async def tree_reload(self, rels: set[str]) -> None:
        for rel in rels:
            editor = self.editors.get(rel)
            if editor is not None and not editor.dirty:
                await editor.reload()
