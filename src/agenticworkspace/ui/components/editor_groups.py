"""EditorGroups: the split centre — tab groups as siblings in one container (design 2026-11-29-razdeljen-urejevalnik,
section on drawing).

The split tree is the model (`GroupTree`); groups are not nested in the DOM. Each group is an absolutely positioned
island (position in % from `tree.rects()`), separators are their own elements dragged by `assets/groups.js`. Splitting
or closing a group therefore does not redraw the neighbouring groups; only a tab that moves is redrawn.

Tabs (editor, diff, task, terminal) are created by the components themselves in `host(gid)` and then registered with
`register`. This class knows them only by key (the name of `ui.tab`/`ui.tab_panel`) and moves them with `move()`."""
from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import NamedTuple

from nicegui import ui

from agenticworkspace.i18n import t
from agenticworkspace.terminal import agents
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.agent_sign import AGENT_STATE_TEXT, agent_sign, state_text
from agenticworkspace.ui.components.branch_menu import close_on_press, open_menu_js
from agenticworkspace.ui.components.group_tree import Direction, Group, GroupTree, Node, Rect, Sep
from agenticworkspace.ui.components.hidden_tabs import HiddenTabs, tab_title

# a click in an inactive group activates it; the active one sends nothing (else every editor click goes to the server)
_ACTIVATE_JS = "(e) => { if (!e.currentTarget.classList.contains('aw-cgroup--on')) emit(); }"
_DRAG_JS = "(e) => window.awGroups && window.awGroups.drag(e)"
# tab drag (assets/drag.js): on drop it emits `aw_tab_drop` (design 2026-11-29-vlecenje-zavihkov)
_TAB_DRAG_JS = "(e) => window.awDrag && window.awDrag.start(e)"
_SIDES: frozenset[str] = frozenset({"left", "right", "top", "bottom"})
# right click or Shift+F10 on a tab: a menu at the pointer (with the keyboard under the tab)
_MENU_JS = ("(e) => { e.preventDefault(); e.stopPropagation(); let x = e.clientX, y = e.clientY; "
            "if (e.button !== 2) { const b = e.currentTarget.getBoundingClientRect(); x = b.left + 8; y = b.bottom; } "
            "emit({x: Math.round(x), y: Math.round(y)}); }")
_ON = "aw-cgroup--on"
_EMPTY_TASKS_MAX = 8                # tasks in the empty state; the rest are in the "+" menu


def _pct(x: float) -> str:
    return f"{round(x, 4):g}%"


def _span(start: float, size: float) -> tuple[str, str]:
    """Start and size in %, reduced by half the gap on inner edges (the gap `--aw-gap` between islands)."""
    a = "0px" if start <= 0.0001 else "var(--aw-gap) / 2"
    b = "0px" if start + size >= 99.9999 else "var(--aw-gap) / 2"
    return f"calc({_pct(start)} + {a})", f"calc({_pct(size)} - {a} - {b})"


def group_style(r: Rect) -> dict[str, str]:
    left, width = _span(r.left, r.width)
    top, height = _span(r.top, r.height)
    return {"left": left, "top": top, "width": width, "height": height}


def sep_style(s: Sep) -> dict[str, str]:
    r = s.rect
    if s.horizontal:        # rows: a horizontal separator across the split's width
        left, width = _span(r.left, r.width)
        at = r.top + r.height * s.ratio / 100
        return {"left": left, "width": width, "top": f"calc({_pct(at)} - var(--aw-gap) / 2)",
                "height": "var(--aw-gap)"}
    top, height = _span(r.top, r.height)
    at = r.left + r.width * s.ratio / 100
    return {"top": top, "height": height, "left": f"calc({_pct(at)} - var(--aw-gap) / 2)", "width": "var(--aw-gap)"}


def _css(style: dict[str, str]) -> str:
    return ";".join(f"{k}:{v}" for k, v in style.items())


class TaskItem(NamedTuple):
    """A parallel task in the "+" menu and in the empty state: `detail` = "from <base> · <what a click starts>"; `state`
    = the task's agent state ("waiting" | "finished" | None, `agent_sign.summary`)."""
    id: int
    name: str
    tip: str
    detail: str
    state: str | None = None


@dataclass
class _View:
    gid: str
    el: ui.element
    tabs: ui.tabs
    panels: ui.tab_panels


class EditorGroups:
    def __init__(self, *, on_new_task: Callable[[str], object], on_new_terminal: Callable[[str], object],
                 on_open_file: Callable[[], Awaitable[None]], on_change: Callable[[], None],
                 tree: GroupTree | None = None, on_empty_terminal: Callable[[], object] | None = None,
                 on_moved: Callable[[str], None] | None = None,
                 on_close: Callable[[str], Awaitable[bool] | bool] | None = None,
                 menu_extra: Callable[[str], bool] | None = None,
                 on_new_agent: Callable[[str, str, bool], object] | None = None,
                 on_new_parallel: Callable[[str], object] | None = None,
                 parallel_tasks: Callable[[], list[TaskItem]] | None = None,
                 on_open_parallel: Callable[[int, str], object] | None = None) -> None:
        """Drawn into the current container. `on_new_task`/`on_new_terminal` get the id of the group whose "+" it was;
        `on_new_agent(agent_id, gid, all_permissions)` adds the agents from `AGENTS` to the "+" menu (like the dock's
        "+"; without it there are none; `all_permissions`: the user chose that the agent never asks);
        `on_empty_terminal` is "New terminal" in the empty state (by default like the first group's "+");
        `on_moved(key)` is called when a tab's elements move to another group (the browser redraws the content);
        `on_close(key)` closes a tab with the questions like the × button (False = cancelled); `menu_extra(key)` adds
        items of the tab's kind to the menu (e.g. Rename for a terminal) and returns whether it added any;
        `on_new_parallel(gid)` adds "Parallel task…" (a new branch in a separate folder; without it there is none), and
        under it the project's tasks from `parallel_tasks()` (`TaskItem`), which `on_open_parallel(id, gid)` opens; the
        empty state lists the same tasks. After the list changes, `refresh_parallel()`."""
        self.tree = tree if tree is not None else GroupTree()
        self._on_new_task = on_new_task
        self._on_new_terminal = on_new_terminal
        self._on_new_agent = on_new_agent
        self._on_new_parallel = on_new_parallel
        self._parallel_tasks = parallel_tasks
        self._on_open_parallel = on_open_parallel
        self._parallel_boxes: dict[str, ui.element] = {}
        self._empty_tasks: ui.element | None = None
        self._on_open_file = on_open_file
        self._on_change = on_change
        self._on_empty_terminal = on_empty_terminal
        self._on_moved = on_moved
        self._on_close = on_close
        self._menu_extra = menu_extra
        self._bound: set[int] = set()       # ids of the `ui.tab` elements that already open the tab menu
        self._views: dict[str, _View] = {}
        self._seps: dict[str, ui.element] = {}
        self._syncing = False
        self.root = ui.element("div").classes("aw-cgroups").mark("groups")
        with self.root:
            # one menu for all tabs of the centre; built on opening for the tab that was right-clicked
            self._menu = ui.context_menu().props("no-parent-event").classes("aw-bm").mark("tab-menu")
        close_on_press(self.root, self._menu)       # anchored to the whole centre: an editor click closes it
        self._empty: ui.element | None = None
        ui.on("aw_group_ratio", self._on_ratio)
        ui.on("aw_tab_drop", self._on_drop)
        self.refresh_layout()

    # --- building ---------------------------------------------------------------------------------------------------
    def _build_view(self, gid: str) -> _View:
        with self.root:
            el = (ui.element("div").classes("aw-cgroup").props(f"data-gid={gid}").mark(f"group:{gid}"))
        el.on("pointerdown", lambda _e, gid=gid: self._focus_group(gid), [], js_handler=_ACTIVATE_JS)
        el.on("focusin", lambda _e, gid=gid: self._focus_group(gid), [], js_handler=_ACTIVATE_JS)
        with el:
            # ▾ hidden tabs (only on overflow) and "+" right after the tabs: the empty state with buttons disappears
            # at the first tab, "+" stays
            with ui.row().classes("aw-tabgroup aw-tabgroup--lead no-wrap"):
                tabs = ui.tabs(on_change=lambda e, gid=gid: self._tab_changed(gid, e.value)) \
                    .classes("aw-tabs").props("dense align=left shrink inline-label")
                HiddenTabs(tabs, self.activate, mark=f"hidden-tabs:{gid}")
                with theme.attrs(ui.button(icon="add", color=None).classes("aw-btn aw-btn--icon aw-tab-add")
                                 .props("flat aria-haspopup=menu"), {"aria-label": t("editor.groups.new_tab")}) \
                        .mark(f"center-new center-new:{gid}"):
                    theme.menu_tip(t("editor.groups.new_tip_agent") if self._on_new_agent is not None
                                   else t("editor.groups.new_tip"))
                    with ui.menu().mark(f"center-new-menu center-new-menu:{gid}"):
                        ui.menu_item(t("editor.groups.new_task"), on_click=lambda gid=gid: self._on_new_task(gid)) \
                            .mark(f"center-new-task center-new-task:{gid}")
                        ui.menu_item(t("terminal.dock.new_terminal"),
                                     on_click=lambda gid=gid: self._on_new_terminal(gid)) \
                            .mark(f"center-new-terminal center-new-terminal:{gid}")
                        if self._on_new_parallel is not None:
                            ui.menu_item(t("editor.groups.new_parallel"),
                                         on_click=lambda gid=gid: self._on_new_parallel(gid)) \
                                .mark(f"center-parallel center-parallel:{gid}")
                            self._parallel_boxes[gid] = ui.element("div").mark(f"center-tasks:{gid}")
                            self._fill_parallel(gid)
                        if self._on_new_agent is not None:
                            ui.separator()
                            for spec in agents.AGENTS.values():
                                ui.menu_item(t("editor.groups.agent_in_terminal", name=spec.name),
                                             on_click=lambda gid=gid, agent_id=spec.id:
                                             self._on_new_agent(agent_id, gid, False)) \
                                    .mark(f"center-agent:{spec.id} center-agent:{spec.id}:{gid}")
                                if spec.all_permissions:
                                    ui.menu_item(t("editor.groups.agent_in_terminal_all", name=spec.name),
                                                 on_click=lambda gid=gid, agent_id=spec.id:
                                                 self._on_new_agent(agent_id, gid, True)) \
                                        .mark(f"center-agent-all:{spec.id} center-agent-all:{spec.id}:{gid}")
            panels = ui.tab_panels(tabs, animated=False).props("keep-alive").classes("aw-panels")
        view = _View(gid, el, tabs, panels)
        self._views[gid] = view
        return view

    def _fill_parallel(self, gid: str) -> None:
        """The project's tasks in the "+" menu of group `gid` (fork icon, name; a click opens or selects the task's
        tab)."""
        box = self._parallel_boxes.get(gid)
        if box is None or self._parallel_tasks is None:
            return
        box.clear()
        with box:
            for task in self._parallel_tasks():
                item = ui.menu_item(on_click=lambda t=task.id, g=gid: self._open_parallel(t, g)).classes("aw-menu-task")
                item.mark(f"center-task:{task.id} center-task:{task.id}:{gid}")
                item.props["aria-label"] = self._task_aria(task)     # the state sign is aria-hidden
                with item:
                    ui.icon("call_split")
                    ui.label(task.name).classes("aw-name aw-mono")
                    agent_sign(f"task-sign:{task.id} task-sign:{task.id}:{gid}",
                               task.state)
                    ui.tooltip(task.tip)

    @staticmethod
    def _task_aria(task) -> str:
        """"Open task X" and the agent state, if any (the state sign is aria-hidden)."""
        if task.state in AGENT_STATE_TEXT:
            return t("editor.groups.open_task_state", name=task.name, state=state_text(task.state))
        return t("editor.groups.open_task", name=task.name)

    def _open_parallel(self, task_id: int, gid: str) -> object:
        return self._on_open_parallel(task_id, gid) if self._on_open_parallel is not None else None

    def refresh_parallel(self) -> None:
        """The task list in the "+" menus of all groups and in the empty state after a task is created, cleaned up or
        forgotten."""
        for gid in [g for g in self._parallel_boxes if g in self._views]:
            self._fill_parallel(gid)
        self._fill_empty_tasks()

    def _fill_empty_tasks(self) -> None:
        """The project's tasks in the empty state (at most `_EMPTY_TASKS_MAX`, then "and N more (+ menu)"); without
        tasks the section is hidden. A click, Enter or Space opens the task in the first group (where the empty state
        is)."""
        box = self._empty_tasks
        if box is None:
            return
        items = self._parallel_tasks() if self._parallel_tasks is not None else []
        box.clear()
        box.set_visibility(bool(items))
        if not items:
            return
        with box:
            ui.label(t("editor.groups.parallel_tasks")).classes("aw-empty-tasks-head")
            for task in items[:_EMPTY_TASKS_MAX]:
                row = ui.element("div").classes("aw-row aw-empty-task").mark(f"empty-task:{task.id}") \
                    .props("tabindex=0 role=button")
                row.props["aria-label"] = self._task_aria(task)  # not through the props string: `"` in the branch name
                row.on("click", lambda _e, t=task.id: self._open_parallel(t, self._first_gid()))
                row.on("keydown.enter", lambda _e, t=task.id: self._open_parallel(t, self._first_gid()))
                row.on("keydown.space.prevent", lambda _e, t=task.id: self._open_parallel(t, self._first_gid()))
                with row:
                    ui.icon("call_split")
                    ui.label(task.name).classes("aw-name aw-mono")
                    agent_sign(f"task-sign:{task.id} task-sign:{task.id}:empty",
                               task.state)
                    ui.label(task.detail).classes("aw-empty-task-detail")
                    ui.tooltip(task.tip)
            more = len(items) - _EMPTY_TASKS_MAX
            if more > 0:
                ui.label(t("editor.groups.more_tasks", n=more)).classes("aw-empty-tasks-more").mark("empty-tasks-more")

    def _build_empty(self) -> ui.element:
        with ui.element("div").classes("aw-fill aw-empty-hero").mark("empty-center") as empty:
            ui.icon("description")
            ui.label(t("editor.groups.empty_title")).classes("aw-h2")
            ui.label(t("editor.groups.empty_text"))
            with ui.element("div").classes("aw-empty-actions"):
                ui.button(t("editor.groups.new_task"), icon="auto_awesome", color=None,
                          on_click=lambda: self._on_new_task(self._first_gid())) \
                    .classes("aw-btn aw-btn--pri").props("no-caps").mark("empty-new-task")
                if self._on_new_agent is not None:      # the "+" menu's agents, an interactive session at once
                    for spec in agents.AGENTS.values():
                        self._empty_agent(spec)
                ui.button(t("terminal.dock.new_terminal"), icon="terminal", color=None, on_click=self._empty_terminal) \
                    .classes("aw-btn").props("no-caps").mark("empty-new-terminal")
                ui.button(t("editor.groups.open_file"), icon="description", color=None, on_click=self._on_open_file) \
                    .classes("aw-btn").props("no-caps").mark("open-file")
            self._empty_tasks = ui.element("div").classes("aw-empty-tasks").mark("empty-tasks")
        self._fill_empty_tasks()
        return empty

    def _empty_agent(self, spec: agents.AgentSpec) -> None:
        """The agent's button in the empty state: starts it, or (when the agent can run with all permissions) opens a
        menu with both ways."""
        def start(all_permissions: bool) -> object:
            return self._on_new_agent(spec.id, self._first_gid(), all_permissions)

        btn = ui.button(t("editor.groups.agent_in_terminal", name=spec.name), icon="smart_toy", color=None) \
            .classes("aw-btn").props("no-caps").mark(f"empty-agent:{spec.id}")
        if not spec.all_permissions:
            btn.on_click(lambda: start(False))
            return
        with btn.props("icon-right=expand_more aria-haspopup=menu"), ui.menu():
            ui.menu_item(t("agent.start_regular"), on_click=lambda: start(False)).mark(f"empty-agent-start:{spec.id}")
            ui.menu_item(t("chat.mode.all"), on_click=lambda: start(True)).mark(f"empty-agent-all:{spec.id}")

    def _empty_terminal(self) -> object:
        if self._on_empty_terminal is not None:
            return self._on_empty_terminal()
        return self._on_new_terminal(self._first_gid())

    def _first_gid(self) -> str:
        return self.tree.groups()[0].id

    def _build_sep(self, s: Sep) -> ui.element:
        with self.root:
            el = ui.element("div").classes(f"aw-cgroup-sep aw-cgroup-sep--{'h' if s.horizontal else 'v'}") \
                .props(f"data-split={s.split_id}").mark(f"separator:{s.split_id}")
        el.on("pointerdown", js_handler=_DRAG_JS)
        self._seps[s.split_id] = el
        return el

    # --- finding elements -------------------------------------------------------------------------------------------
    def _find(self, key: str) -> tuple[_View, ui.element, ui.element] | None:
        """The view, `ui.tab` and `ui.tab_panel` of a key (by name)."""
        for view in self._views.values():
            tab = next((t for t in view.tabs.default_slot.children if t.props.get("name") == key), None)
            if tab is None:
                continue
            panel = next((p for v in self._views.values() for p in v.panels.default_slot.children
                          if p.props.get("name") == key), None)
            if panel is not None:
                return view, tab, panel
        return None

    # --- public interface -------------------------------------------------------------------------------------------
    def host(self, gid: str | None = None) -> tuple[ui.tabs, ui.tab_panels]:
        """`ui.tabs` and `ui.tab_panels` of group `gid` (the active one by default), to which a component adds a tab."""
        gid = gid if gid is not None else self.tree.active_id
        view = self._views.get(gid)
        if view is None:
            self.tree.group(gid)            # unknown group: KeyError
            self.refresh_layout()
            view = self._views[gid]
        return view.tabs, view.panels

    def view(self, gid: str) -> ui.element:
        """The group's island (for tests and diagnostics)."""
        return self._views[gid].el

    def tab(self, key: str) -> ui.element | None:
        """The `ui.tab` of a key (anywhere in the centre)."""
        found = self._find(key)
        return found[1] if found is not None else None

    def register(self, key: str, gid: str | None = None) -> None:
        """A key the component has just added in `host(gid)` becomes active in that group. A key already in the tree
        (layout restore) stays in its group and does not change the active one."""
        if self.tree.group_of(key) is None:
            self.tree.add(key, gid)
        self.refresh_layout()
        tab = self.tab(key)
        if tab is not None and tab.id not in self._bound:
            self._bound.add(tab.id)
            tab.on("contextmenu", lambda e, tab=tab: self._open_menu(tab, e), js_handler=_MENU_JS)
            tab.on("pointerdown", js_handler=_TAB_DRAG_JS)
        self._on_change()

    def activate(self, key: str) -> None:
        if self.tree.group_of(key) is None:
            return
        self.tree.activate(key)
        self._apply()
        self._on_change()

    def active_key(self) -> str | None:
        return self.tree.active_group().active

    def discard(self, key: str, tab: ui.element, panel: ui.element) -> None:
        """Removes the tab and panel and the key from the tree; an emptied group disappears (except the last one)."""
        for el in (tab, panel):
            if not el.is_deleted and el.parent_slot is not None:
                el.parent_slot.parent.remove(el)
        self.tree.remove(key)
        self.refresh_layout()
        self._on_change()

    def relocate(self, key: str, gid: str, tab: ui.element | None = None, panel: ui.element | None = None) -> None:
        """Moves the tab to the end of group `gid` and activates it (the "Move to …" menu; dragging goes through
        `drop`). The own group only activates the tab. A group that disappeared meanwhile (the submenu remembers it on
        opening) does nothing."""
        src = self.tree.group_of(key)
        if src is None or all(g.id != gid for g in self.tree.groups()):
            return
        if src.id == gid:
            self.tree.activate(key)
        else:
            self.tree.move(key, gid)
        if tab is not None and panel is not None:
            dst_tabs, dst_panels = self.host(gid)
            moved = tab.parent_slot is None or tab.parent_slot.parent is not dst_tabs
            if moved:
                tab.move(dst_tabs)
                panel.move(dst_panels)
                if self._on_moved is not None:
                    self._on_moved(key)
        self.refresh_layout()
        self._on_change()

    def split(self, key: str, direction: Direction) -> None:
        """Split and move: a new group right of/below the tab's group, the tab goes into it (tab menu)."""
        g = self.tree.group_of(key)
        if g is None or len(g.keys) < 2:
            return
        self.tree.split(key, direction)
        self.refresh_layout()
        self._on_change()

    def merge_all(self) -> None:
        """Merges all groups into one (group order from the top left); the active tab stays active."""
        if len(self.tree.groups()) < 2:
            return
        self.tree.merge_all()
        self.refresh_layout()
        self._on_change()

    def drop(self, key: str, gid: str, where: str, before: str | None = None) -> bool:
        """Drop of a dragged tab: `where` is a side (`left`/`right`/`top`/`bottom` → splits group `gid`), `center`
        (to the end of the group) or `tabs` (before tab `before`, else at the end; reorders within the same group). An
        invalid or empty drop (same group, same place) changes nothing → False."""
        src = self.tree.group_of(key)
        if src is None or gid not in {g.id for g in self.tree.groups()}:
            return False
        if where in _SIDES:
            try:
                self.tree.place(key, gid, where)  # type: ignore[arg-type]
            except ValueError:
                return False
        elif where == "center":
            if src.id == gid:
                return False
            self.tree.move(key, gid)
        elif where == "tabs":
            if src.id == gid:           # same place in the same tab row: no change (not even the active group)
                rest = [k for k in src.keys if k != key]
                i = rest.index(before) if before in rest else len(rest)
                if before == key or [*rest[:i], key, *rest[i:]] == src.keys:
                    return False
            self.tree.move(key, gid, before)
        else:
            return False
        self.refresh_layout()
        self._on_change()
        # reordering within the same row does not change the layout: bring the active tab into view explicitly
        self.root.client.run_javascript(f"window.awGroups && window.awGroups.reveal('{self.root.html_id}')")
        return True

    async def close(self, key: str) -> bool:
        """Closes a tab like the × button (with the questions); False = the user cancelled."""
        if self._on_close is None:
            return False
        result = self._on_close(key)
        if inspect.isawaitable(result):
            result = await result
        return result is not False

    async def close_others(self, key: str) -> None:
        """Close others in the group: with the same questions as one by one; a cancel stops the rest."""
        g = self.tree.group_of(key)
        if g is None:
            return
        for other in [k for k in g.keys if k != key and self.tab(k) is not None]:
            if self.tree.group_of(other) is not None and not await self.close(other):
                return

    def menu(self, key: str) -> None:
        """The tab menu items in the current container (`ui.context_menu`); disabled by the current layout. Counts only
        keys with a tab: during a layout restore the tree also has files that are still loading."""
        g = self.tree.group_of(key)
        if g is None:
            return
        alone = sum(self.tab(k) is not None for k in g.keys) < 2
        others = [o for o in self.tree.groups() if o is not g]
        right = ui.menu_item(t("editor.groups.split_right"), on_click=lambda: self.split(key, "right")) \
            .mark(f"tab-split-right:{key}")
        down = ui.menu_item(t("editor.groups.split_down"), on_click=lambda: self.split(key, "down")) \
            .mark(f"tab-split-down:{key}")
        with ui.menu_item(t("editor.groups.move_to"), auto_close=False).mark(f"tab-move-to:{key}") as move_to:
            with ui.item_section().props("side"):
                ui.icon("chevron_right")
            with ui.menu().props('anchor="top end" self="top start"').classes("aw-bm aw-bm-sub"):
                for o in others:
                    ui.menu_item(t("editor.groups.beside", title=self._title(o.active)),
                                 on_click=lambda gid=o.id: self.relocate(key, gid)) \
                        .mark(f"tab-move:{key}:{o.id}")
        merge = ui.menu_item(t("editor.groups.merge_all"), on_click=self.merge_all).mark(f"tab-merge:{key}")
        ui.separator()
        if self._menu_extra is not None and self._menu_extra(key):
            ui.separator()
        ui.menu_item(t("common.close"), on_click=lambda: self._outside_menu(self.close(key))) \
            .mark(f"tab-close:{key}")
        close_others = ui.menu_item(t("editor.groups.close_others"),
                                    on_click=lambda: self._outside_menu(self.close_others(key))) \
            .mark(f"tab-close-others:{key}")
        for item, off in ((right, alone), (down, alone), (close_others, alone), (move_to, not others),
                          (merge, not others)):
            if off:
                item.disable()

    async def _outside_menu(self, action: Awaitable[object]) -> None:
        """A menu action that opens a dialog (unsaved, confirmation): the dialog is created in the groups container, not
        in the menu — the menu is rebuilt on every opening (`clear`) and would delete a dialog that is just closing."""
        with self.root:
            await action

    def _title(self, key: str | None) -> str:
        """The tab's caption (its first label), e.g. for "next to README.md"; without a tab (the file is still loading)
        the name from the key."""
        tab = self.tab(key) if key else None
        return tab_title(tab) if tab is not None else (key or "").rsplit("/", 1)[-1]

    def _open_menu(self, tab: ui.element, e) -> None:
        key = tab.props.get("name")
        g = self.tree.group_of(key) if isinstance(key, str) else None
        if g is None:
            return
        # a right click activates the tab's group (like pointerdown on the island; whatever the order of events)
        self._focus_group(g.id)
        args = e.args if isinstance(e.args, dict) else {}
        try:
            x, y = int(args.get("x", 0)), int(args.get("y", 0))
        except (TypeError, ValueError):
            x = y = 0
        for tip in tab.descendants():           # the mouse stays on the tab — a tooltip would cover the menu
            if isinstance(tip, ui.tooltip):
                tip.run_method("hide")
        self._menu.clear()
        with self._menu:
            self.menu(key)
        # menu updates reach the browser before this message: when shown, the items already match the tab
        ui.run_javascript(open_menu_js(self._menu, x, y))

    def cycle(self, step: int, keys: list[str]) -> None:
        """Ctrl+Tab in the active group, only among the given keys."""
        g = self.tree.active_group()
        candidates = [k for k in g.keys if k in keys]
        if not candidates:
            return
        i = candidates.index(g.active) + step if g.active in candidates else (0 if step > 0 else -1)
        self.activate(candidates[i % len(candidates)])

    def set_empty(self, empty: bool) -> None:
        """The empty state in the first group; empty panels then take no space."""
        if self._empty is not None and self._empty.visible != empty:
            self._empty.set_visibility(empty)
        first = self._views.get(self._first_gid())
        if first is not None and first.panels.visible == empty:
            first.panels.set_visibility(not empty)

    # --- syncing ----------------------------------------------------------------------------------------------------
    def refresh_layout(self) -> None:
        """Syncs the drawing with the tree: creates/removes islands and separators, moves tab elements into groups by
        the tree, sets positions from `rects()`/`separators()` and the active group. Existing islands are only moved."""
        groups = self.tree.groups()
        for g in groups:
            if g.id not in self._views:
                self._build_view(g.id)
        first = self._views[groups[0].id]
        if self._empty is None:
            with first.el:
                self._empty = self._build_empty()
            self._empty.move(first.el, target_index=1)
        elif self._empty.parent_slot is None or self._empty.parent_slot.parent is not first.el:
            self._empty.move(first.el, target_index=1)
        self._reconcile(groups)
        alive = {g.id for g in groups}
        for gid in [gid for gid in self._views if gid not in alive]:
            self._parallel_boxes.pop(gid, None)
            self._views.pop(gid).el.delete()
        for gid, r in self.tree.rects().items():
            el = self._views[gid].el
            style = group_style(r)
            if any(el.style.get(k) != v for k, v in style.items()):
                el.style(_css(style))
        seps = self.tree.separators()
        live = {s.split_id for s in seps}
        for sid in [sid for sid in self._seps if sid not in live]:
            self._seps.pop(sid).delete()
        for s in seps:
            el = self._seps.get(s.split_id) or self._build_sep(s)
            el.classes(remove="aw-cgroup-sep--v aw-cgroup-sep--h", add=f"aw-cgroup-sep--{'h' if s.horizontal else 'v'}")
            style = sep_style(s)
            if any(el.style.get(k) != v for k, v in style.items()):
                el.style(_css(style))
        layout = json.dumps(self._layout_json(self.tree.root), separators=(",", ":"))
        changed = self.root.props.get("data-layout") != layout
        if changed:
            self.root.props["data-layout"] = layout
            self.root.update()
        self._apply()
        if changed:
            # the groups got new sizes: active tabs into view (on a width change Quasar only recomputes the arrows),
            # groups.js then watches the rows itself. Before the connection (first build, layout restore) NiceGUI holds
            # the call and sends it on connecting — after the element updates.
            self.root.client.run_javascript(f"window.awGroups && window.awGroups.reveal('{self.root.html_id}')")

    def _reconcile(self, groups: list[Group]) -> None:
        """The tab elements in the group the key belongs to by the tree, in key order."""
        for g in groups:
            dst = self._views[g.id]
            for i, key in enumerate(g.keys):
                found = self._find(key)
                if found is None:
                    continue
                view, tab, panel = found
                if view is not dst:
                    tab.move(dst.tabs, target_index=i)
                    panel.move(dst.panels)
                    if self._on_moved is not None:
                        self._on_moved(key)
                elif dst.tabs.default_slot.children.index(tab) != i:
                    tab.move(dst.tabs, target_index=i)

    def _layout_json(self, node: Node) -> dict:
        """The tree for groups.js (dragging a separator recomputes positions live and keeps the minimum sizes)."""
        if isinstance(node, Group):
            return {"type": "group", "id": node.id}
        return {"type": "split", "id": node.id, "horizontal": node.horizontal, "ratio": node.ratio,
                "first": self._layout_json(node.first), "second": self._layout_json(node.second)}

    def _apply(self) -> None:
        """The value of the tab rows by the groups' active keys and the active group's highlight. A programmatic change
        of the value does not activate the group (`_syncing`)."""
        self._syncing = True
        try:
            for g in self.tree.groups():
                view = self._views.get(g.id)
                if view is None:
                    continue
                if view.tabs.value != g.active:
                    view.tabs.set_value(g.active)
                on = g.id == self.tree.active_id
                if on and _ON not in view.el.classes:
                    view.el.classes(add=_ON)
                elif not on and _ON in view.el.classes:
                    view.el.classes(remove=_ON)
        finally:
            self._syncing = False
        self.set_empty(not any(g.keys for g in self.tree.groups()))

    # --- events -----------------------------------------------------------------------------------------------------
    def _tab_changed(self, gid: str, value: object) -> None:
        if self._syncing or not isinstance(value, str):
            return
        g = self.tree.group_of(value)
        if g is None or g.id != gid:
            return
        self.tree.activate(value)
        self._apply()
        self._on_change()

    def _focus_group(self, gid: str) -> None:
        if gid == self.tree.active_id or gid not in {g.id for g in self.tree.groups()}:
            return
        self.tree.active_id = gid
        self._apply()
        self._on_change()

    def _on_ratio(self, e) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        if args.get("root") != self.root.html_id or self.root.is_deleted:
            return
        try:
            ratio = float(args["ratio"])
        except (KeyError, TypeError, ValueError):
            return
        self.tree.set_ratio(str(args.get("split")), ratio)
        self.refresh_layout()
        self._on_change()

    def _key_of(self, html_id: object) -> str | None:
        """The tab key by the html id of the `ui.tab` element (drag.js does not read keys from the DOM)."""
        if not isinstance(html_id, str):
            return None
        for view in self._views.values():
            for tab in view.tabs.default_slot.children:
                if tab.html_id == html_id:
                    name = tab.props.get("name")
                    return name if isinstance(name, str) else None
        return None

    def _on_drop(self, e) -> None:
        args = e.args if isinstance(e.args, dict) else {}
        if args.get("root") != self.root.html_id or self.root.is_deleted:
            return
        key = self._key_of(args.get("tab"))
        if key is None:
            return
        before = self._key_of(args.get("before"))
        if args.get("before") is not None and before is None:
            return                          # the `before` tab closed during the drag: not to the end, ignore
        self.drop(key, str(args.get("gid")), str(args.get("where")), before)
