"""The "Activity" strip right of the chat: Claude's todo list, what runs in the background and the files it changed
in the chat (DESIGN §4.4a). What Claude is doing right now is shown by the line above the input in the middle
(`live`), not the strip.

Everything is computed from the chat items (`activity`) — nothing is guessed from the reply text. The strip is drawn
again only when the summary changes (streaming text does not redraw it every tick); the clocks of background tasks
tick (`tick`, 1 s). With no content (`has_content`) it is hidden and the chat gets the full width; it also hides with
the setting `chat.activity` (a class on body) and in a narrow tab (a container query in the style).
"""
from __future__ import annotations

import ntpath
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from nicegui import ui

from agenticworkspace.chat.convert import BgTask
from agenticworkspace.chat.model import Item
from agenticworkspace.chat.session import ChatSession
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components import chat_render as render
from agenticworkspace.ui.components import theme

TICK_S = 1.0
EDIT_TOOLS = frozenset({"Edit", "MultiEdit", "Write", "NotebookEdit"})
# tool → key: what Claude is doing right now (present tense; the past tense is in the action line,
# `chat_render.VERBS`)
NOW_VERBS: dict[str, str] = {
    "Read": "chat.now.read", "Edit": "chat.now.edit", "MultiEdit": "chat.now.edit", "NotebookEdit": "chat.now.edit",
    "Write": "chat.now.write", "Bash": "chat.now.run", "Grep": "chat.now.search", "Glob": "chat.now.search_files",
    "WebFetch": "chat.now.fetch", "WebSearch": "chat.now.search_web", "Task": "chat.now.subagent",
    "Agent": "chat.now.subagent", "TodoWrite": "chat.now.todos",
}
_TASK_ID = re.compile(r"#(\d+)")
TODO_ICON = {"completed": "check", "in_progress": "pending", "pending": "radio_button_unchecked"}
TODO_LABEL = {"completed": "chat.side.todo.completed", "in_progress": "chat.side.todo.in_progress",
              "pending": "chat.side.todo.pending"}
# background task: kind (`BgTask.kind`) → icon and name key; final status → word key, icon, class
BG_KIND: dict[str, tuple[str, str]] = {
    "local_bash": ("terminal", "chat.side.bg.local_bash"), "local_agent": ("smart_toy", "chat.side.bg.local_agent"),
    "remote_agent": ("smart_toy", "chat.side.bg.remote_agent"),
    "local_workflow": ("list", "chat.side.bg.local_workflow"),
}
BG_OTHER = ("schedule", "chat.side.bg.other")        # monitor and unknown kinds
BG_END: dict[str, tuple[str, str, str]] = {
    "ok": ("chat.side.bg.done", "check", "aw-chat-ok"),
    "error": ("chat.action.failed", "error", "aw-chat-out--err"),
    "stopped": ("chat.side.bg.stopped", "block", "aw-chat-mute"),
}
# what waits for the user (`Activity.waiting` = item kind) → word key
WAITING = {"permission": "chat.side.waiting_for.permission", "question": "chat.side.waiting_for.question",
           "trust": "chat.side.waiting_for.trust"}
BG_FINISHED_MAX = 5         # the strip shows this many latest finished background tasks
AGENT_TOOLS = frozenset({"Task", "Agent"})


@dataclass
class Activity:
    """Chat summary for the strip: running tool, pending decision, todos, changed files."""

    running: Item | None = None
    waiting: str = ""                                               # "permission" | "question" | "trust" | ""
    todos: list[tuple[str, str]] = field(default_factory=list)      # (status, text)
    files: list[tuple[str, int, int]] = field(default_factory=list)  # (path, +, −) after the first edit
    background: list[BgTask] = field(default_factory=list)          # background tasks, in order of start
    agent_tool: str = ""                                            # the last tool of the running subagent

    @property
    def bg_running(self) -> list[BgTask]:
        return [t for t in self.background if t.status == "running"]


def _todos(items: list[Item]) -> list[tuple[str, str]]:
    """The last TodoWrite list; without it the todos from TaskCreate/TaskUpdate (newer Claude Code)."""
    for item in reversed(items):
        if item.kind == "action" and item.tool == "TodoWrite":
            out = []
            for todo in (item.input or {}).get("todos") or []:
                if isinstance(todo, dict) and todo.get("content"):
                    status = str(todo.get("status") or "pending")
                    text = str((todo.get("activeForm") if status == "in_progress" else None) or todo["content"])
                    out.append((status if status in TODO_ICON else "pending", text))
            return out
    tasks: dict[str, list[str]] = {}
    for item in items:
        if item.kind != "action" or item.state == "denied":
            continue
        inp = item.input or {}
        if item.tool == "TaskCreate" and inp.get("subject"):
            m = _TASK_ID.search(item.output or "")
            tasks[m.group(1) if m else str(len(tasks) + 1)] = ["pending", str(inp["subject"])]
        elif item.tool == "TaskUpdate" and str(inp.get("taskId") or "") in tasks:
            task = tasks[str(inp["taskId"])]
            if inp.get("status") == "deleted":
                del tasks[str(inp["taskId"])]
                continue
            if inp.get("status") in TODO_ICON:
                task[0] = str(inp["status"])
            if inp.get("subject"):
                task[1] = str(inp["subject"])
    return [(s, t) for s, t in tasks.values()]


def activity(items: list[Item], tasks: list[BgTask] | tuple[BgTask, ...] = ()) -> Activity:
    out = Activity(todos=_todos(items), background=[t for t in tasks if t.background])
    files: dict[str, list[int]] = {}
    for item in items:
        if item.kind in ("permission", "question", "trust") and item.state == "pending":
            out.waiting = item.kind
        if item.kind != "action":
            continue
        if item.state == "running":
            out.running = item
        inp = item.input or {}
        path = inp.get("file_path") or inp.get("notebook_path")
        if item.tool in EDIT_TOOLS and item.state == "ok" and isinstance(path, str) and path:
            add, rem = render.edit_counts(item) or (0, 0)
            total = files.setdefault(path, [0, 0])
            total[0] += add
            total[1] += rem
    out.files = [(p, a, r) for p, (a, r) in files.items()]
    run = out.running
    if run is not None and run.tool in AGENT_TOOLS:
        out.agent_tool = next((t.last_tool for t in tasks if t.tool_use_id == run.id and t.last_tool), "")
    return out


TURN_TEXT = "chat.side.turn"     # key


@dataclass(frozen=True)
class Live:
    """The line above the input (middle): what is happening now. `icon` "" = a spinner; `since` = start of the clock (0
    = none); `tone` "turn" = it is the user's turn (an emphasized line and input border)."""

    icon: str
    text: str
    target: str = ""
    extra: str = ""
    since: float = 0.0
    tone: str = ""


def now_verb(act: Activity) -> str:
    """What the running tool does (present tense); for a subagent also its last tool."""
    run = act.running
    if run is None:
        return ""
    verb = t(NOW_VERBS[run.tool]) if run.tool in NOW_VERBS else run.tool
    return f"{verb} ({act.agent_tool})" if act.agent_tool else verb


def live(act: Activity, active: bool, turn_started: float, your_turn: bool = False) -> Live | None:
    """A reply runs (with the tool and the reply clock), waits for you (a decision), it is your turn (`your_turn`: a
    finished reply) or only something runs in the background; otherwise `None` (no line)."""
    bg = act.bg_running
    extra = tn("chat.side.bg_extra", len(bg)) if bg else ""
    if act.waiting:
        return Live("verified_user", t("chat.side.waiting", what=t(WAITING[act.waiting])), extra=extra)
    if active:
        if act.running is not None:
            return Live("", now_verb(act), render.action_summary(act.running)[1], extra, turn_started)
        return Live("", t("chat.side.reply_running"), "", extra, turn_started)
    if your_turn:
        return Live("priority_high", t(TURN_TEXT), extra=extra, tone="turn")
    if bg:
        text = t("chat.side.bg_one", description=bg[0].description) if len(bg) == 1 and bg[0].description \
            else tn("chat.side.bg_running", len(bg))
        return Live("", text, since=min(t.started for t in bg))
    return None


def clock(seconds: float) -> str:
    """Clock of the running tool: "0:07", "12:30"."""
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


def short_path(path: str, cwd: str) -> str:
    """A path inside the project folder relative, otherwise full."""
    try:
        rel = ntpath.relpath(path, cwd)
    except ValueError:              # another drive
        return path
    return path if rel.startswith("..") else rel


def has_content(act: Activity) -> bool:
    """Whether the strip has anything to show: todos, background tasks or changed files (otherwise it is hidden)."""
    return bool(act.todos or act.background or act.files)


def files_total(files: list[tuple[str, int, int]]) -> tuple[int, int]:
    """Sum of added and removed lines of all changed files (the section header)."""
    return sum(a for _, a, _ in files), sum(r for _, _, r in files)


def folder_hint(path: str, cwd: str) -> str:
    """The last folder of the path (next to the file name in the strip; the full path is in the tooltip); a file in
    the project root → ""."""
    return ntpath.basename(ntpath.dirname(short_path(path, cwd)))


class ChatSide:
    """The strip next to the chat. `on_diff(file_path)` opens a diff tab (like "Diff" in the action line)."""

    def __init__(self, chat: ChatSession, on_diff: Callable[[str], Awaitable[None]]) -> None:
        self.chat = chat
        self.on_diff = on_diff
        self._sig: object = None
        self._bg_clocks: list[tuple[ui.label, float]] = []      # clocks of running background tasks
        self.box = theme.attrs(ui.element("div").classes("aw-chat-side").props("role=complementary"),
                               {"aria-label": t("chat.side.aria")}).mark("chat-activity")
        self.paint()

    def paint(self) -> None:
        """Draws the strip again if the summary changed. With no content it is hidden (class `aw-chat-side--empty`)."""
        act = activity(self.chat.conv.items, self.chat.tasks)
        sig = (tuple(act.todos), tuple(act.files),
               tuple((t.id, t.kind, t.status, t.description, t.summary, t.started) for t in act.background))
        if sig == self._sig:
            return
        self._sig = sig
        self._bg_clocks = []
        self.box.clear()
        if not has_content(act):
            self.box.classes(add="aw-chat-side--empty")
            return
        self.box.classes(remove="aw-chat-side--empty")
        with self.box:
            if act.todos:
                self._todos(act.todos)
            if act.background:
                self._background(act)
            if act.files:
                self._files(act.files)

    def _section(self, title: str, count: str) -> tuple[ui.element, ui.element]:
        """A strip section: header (title, a counter next to it; room for a sum on the right) and a list of lines."""
        sec = theme.attrs(ui.element("section").classes("aw-chat-sec"), {"aria-label": title})
        with sec:
            head = ui.element("div").classes("aw-group aw-chat-side-head")
            with head:
                ui.label(title).classes("aw-chat-sec-title").props("role=heading aria-level=3")
                if count:
                    ui.label(count).classes("aw-count")
        return sec, head

    def _todos(self, todos: list[tuple[str, str]]) -> None:
        done = sum(1 for s, _ in todos if s == "completed")
        sec, _head = self._section(t("chat.side.todos"), f"{done}/{len(todos)}")
        with sec:
            bar = ui.element("div").classes("aw-chat-prog").props(
                f"role=progressbar aria-valuemin=0 aria-valuemax={len(todos)} aria-valuenow={done}")
            theme.attrs(bar, {"aria-label": t("chat.side.progress", done=done, total=len(todos))})
            with bar.mark("chat-activity-progress"):
                ui.element("div").classes("aw-chat-prog-bar").style(f"width:{100 * done / len(todos):.1f}%")
            with ui.element("div").props("role=list"):
                for status, text in todos:
                    with ui.element("div").classes(f"aw-row aw-chat-todo aw-chat-todo--{status}") \
                            .props("role=listitem"):
                        theme.attrs(ui.icon(TODO_ICON[status]), {"aria-label": t(TODO_LABEL[status])})
                        ui.label(text).classes("aw-chat-side-text")

    def _files(self, files: list[tuple[str, int, int]]) -> None:
        sec, head = self._section(t("chat.side.files"), str(len(files)))
        add, rem = files_total(files)
        with head:
            with ui.element("div").classes("aw-chat-res aw-chat-side-sum").mark("chat-activity-total"):
                if add:
                    ui.label(f"+{add}").classes("aw-chat-add")
                if rem:
                    ui.label(f"−{rem}").classes("aw-chat-del")
        with sec:                       # the lines are links (role=link), so no role=list
            for path, a, r in files:
                self._file(path, a, r)

    def _background(self, act: Activity) -> None:
        """Background tasks: running ones with a clock, then the latest finished (muted, with the outcome)."""
        running = act.bg_running
        finished = [t for t in act.background if t.status != "running"][-BG_FINISHED_MAX:][::-1]
        sec, _head = self._section(t("chat.side.background"), str(len(running)) if running else "")
        with sec, ui.element("div").props("role=list"):
            self._bg_rows(running + finished)

    def _bg_rows(self, tasks: list[BgTask]) -> None:
        for task in tasks:
            icon, kind_key = BG_KIND.get(task.kind, BG_OTHER)
            kind = t(kind_key)
            done = "" if task.status == "running" else " aw-chat-bg--done"
            row = ui.element("div").classes(f"aw-row aw-chat-bg{done}").props("role=listitem") \
                .mark(f"chat-background:{task.id}")
            row.props["title"] = " — ".join(v for v in (kind, task.description, task.summary) if v)
            with row:
                theme.attrs(ui.icon(icon), {"aria-label": kind})
                ui.label(task.description or kind).classes("aw-name")
                with ui.element("div").classes("aw-chat-res"):
                    if task.status == "running":
                        theme.attrs(ui.spinner(size="14px"), {"aria-label": t("chat.side.running")})
                        self._bg_clocks.append((ui.label(clock(time.time() - task.started))
                                                .classes("aw-chat-bg-time"), task.started))
                    else:
                        word, end_icon, cls = BG_END.get(task.status, BG_END["ok"])
                        ui.label(t(word)).classes("aw-chat-out")
                        ui.icon(end_icon).classes(f"aw-chat-bg-end {cls}").props("aria-hidden=true")

    def _file(self, path: str, add: int, rem: int) -> None:
        shown = short_path(path, self.chat.cwd)
        row = ui.element("div").classes("aw-row aw-chat-side-file").props("role=link tabindex=0") \
            .mark(f"chat-activity-file:{path}")
        row.props["title"] = t("chat.side.open_diff", path=path)
        with row:
            ui.icon("description")
            ui.label(ntpath.basename(shown) or shown).classes("aw-name")
            folder = folder_hint(path, self.chat.cwd)
            if folder:
                ui.label(folder).classes("aw-name aw-chat-side-dir")
            with ui.element("div").classes("aw-chat-res"):
                if add:
                    ui.label(f"+{add}").classes("aw-chat-add")
                if rem:
                    ui.label(f"−{rem}").classes("aw-chat-del")
        row.on("click", lambda p=path: self.on_diff(p))
        row.on("keydown.enter", lambda p=path: self.on_diff(p))

    def tick(self) -> None:
        """Clocks of running background tasks (every second while something runs)."""
        now = time.time()
        for label, started in self._bg_clocks:
            if not label.is_deleted:
                label.set_text(clock(now - started))
