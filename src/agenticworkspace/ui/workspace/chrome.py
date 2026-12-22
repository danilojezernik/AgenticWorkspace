"""Main window frame: top bar, left rail, panels, bottom area and status bar."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING

from nicegui import background_tasks, ui

from agenticworkspace import DISPLAY_NAME
from agenticworkspace.i18n import t
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.branch_menu import BranchMenu
from agenticworkspace.ui.components.branch_menu import reason as menu_reason
from agenticworkspace.ui.components.changes_panel import ChangesPanel
from agenticworkspace.ui.components.conflict_list import ConflictsDialog
from agenticworkspace.ui.components.editor_groups import EditorGroups
from agenticworkspace.ui.components.git_oplog import OPS_KEY, GitOpsView
from agenticworkspace.ui.components.git_window import GitWindow
from agenticworkspace.ui.components.github_panel import GitHubPanel
from agenticworkspace.ui.components.hidden_tabs import HiddenTabs
from agenticworkspace.ui.components.history_panel import HistoryPanel

from . import git_status

if TYPE_CHECKING:
    from .page import Workspace

_log = logging.getLogger("agenticworkspace.workspace")

# (view, icon, label key); the view names are stored (`ui.left_view`)
RAIL = (("projects", "workspaces", "chrome.view.projects"), ("project", "folder", "chrome.view.files"),
        ("github", "hub", "chrome.view.github"), ("history", "history", "chrome.view.history"))


def _rail_tip(button: ui.button, text: str) -> None:
    """Tooltip of a left-menu button to the right of the button (a vertical menu at the window edge: below it would hang
    over the edge)."""
    with button:
        ui.tooltip(text).props('anchor="center right" self="center left" :offset="[8, 0]"')


class Chrome:
    """Main window frame: builds the elements (attributes keep their existing names) and updates them."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.top_branch = self.badge = self.branch_menu = self.top_tip = None
        self.github_menu: ui.element | None = None

    def build(self) -> None:
        """Build the frame synchronously, without `await` (the first render in the final layout, ARCHITECTURE §18.4)."""
        with ui.element("div").classes("aw-shell"):
            self.merge_host = ui.element("div").classes("aw-merge-host")     # stable parent for Merge Tool windows
            self._title()
            self._body()
            self._status()

    def _title(self) -> None:
        """Title bar: projects, branch, Git actions, theme, the ⋮ menu and window buttons."""
        branch = self.ws.state.branch
        # --- title bar ----------
        with ui.element("div").classes("aw-title"):
            ui.html(theme.logo_svg()).classes("aw-logo")
            ui.label(DISPLAY_NAME).classes("font-semibold aw-appname")
            ui.element("div").classes("aw-sep")
            self.ptabs = theme.attrs(ui.element("div").classes("aw-ptabs").props("role=tablist"),
                                     {"aria-label": t("chrome.open_projects_aria")}).mark("projects-tabs")
            # ▾ all open projects: visible only when the tabs do not fit the bar (`aw-ptabs--overflow`, assets/tabs.js)
            with ui.button(icon="expand_more", color=None).classes("aw-btn aw-btn--icon aw-ptabs-more") \
                    .props("flat aria-haspopup=menu aria-expanded=false") \
                    .mark("projects-all") as ptabs_more:
                theme.attrs(ptabs_more, {"aria-label": t("chrome.all_projects")})
                theme.menu_tip(t("chrome.all_projects"))
                self.ptabs_menu = ui.menu().classes("aw-bm").mark("projects-all-menu")
            self.ptabs_menu.on_value_change(
                lambda e: ptabs_more.props(f"aria-expanded={'true' if e.value else 'false'}"))
            with ui.button(icon="add", color=None).classes("aw-btn aw-btn--icon aw-ptab-add") \
                    .props("flat").mark("project-add") as add_btn:
                theme.attrs(add_btn, {"aria-label": t("chrome.open_project_aria")})
                ui.tooltip(t("chrome.open_project_tip"))
                self.add_menu = ui.menu()
            ui.element("div").classes("aw-sep")
            if self.ws.ctx.is_git:
                with ui.button(color=None, on_click=lambda: self.ws.actions.open_branch_menu()) \
                        .classes("aw-btn aw-btn--ghost aw-btn--sm aw-branch") \
                        .props("flat no-caps aria-haspopup=menu") \
                        .mark("titlebar-branch") as self.badge:
                    theme.attrs(self.badge, {"aria-label": t("chrome.branches_aria")})
                    ui.icon("fork_right")
                    self.top_branch = ui.label(branch or "…").classes("aw-mono aw-name").mark("titlebar-branch-name")
                    ui.icon("expand_more")
                    self.top_tip = theme.menu_tip(t("chrome.branch_tip", branch=branch) if branch
                                                  else t("chrome.branches_tip"))
                    self.branch_menu = BranchMenu(lambda key, name: self.ws.actions.branch_action(key, name),
                                                  trigger=self.badge)
            ui.label(self.ws.ctx.env.label).classes("aw-env aw-name")
            ui.element("div").classes("flex-1")
            self.git_buttons: dict[str, ui.button] = {}
            self.git_tips: dict[str, ui.tooltip] = {}
            if self.ws.ctx.is_git:
                for name, icon, tip in (
                        ("fetch", "sync_alt", t("chrome.fetch_tip")),
                        ("pull", "download", t("chrome.pull_tip")),
                        ("push", "upload", t("chrome.push_tip", key=git_status.PUSH_KEY))):
                    self.git_buttons[name] = ui.button(name.capitalize(), icon=icon, color=None,
                                                       on_click=lambda n=name: self.ws.actions.branch_action(n, None)) \
                        .classes("aw-btn aw-btn--top").props(f"no-caps aria-label='{name}'") \
                        .mark(f"git-{name}")
                    with self.git_buttons[name]:
                        self.git_tips[name] = ui.tooltip(tip)
                self.git_buttons["commit"] = ui.button("Commit", icon="check", color=None,
                                                       on_click=lambda: self.ws.actions.branch_action("commit", None)) \
                    .classes("aw-btn aw-btn--top aw-btn--top-acc").props("no-caps aria-label='commit'") \
                    .tooltip(t("chrome.commit_tip")) \
                    .mark("git-commit")
                refresh = ui.button(icon="refresh", color=None,
                                    on_click=lambda: self.ws.git_status.refresh_changes(force=True)) \
                    .classes("aw-btn aw-btn--icon").props("flat").tooltip(t("chrome.refresh_tip")).mark("refresh")
                theme.attrs(refresh, {"aria-label": t("chrome.refresh_aria")})
                ui.element("div").classes("aw-sep")
            self.right_btn = ui.button(icon="vertical_split", color=None,
                                       on_click=lambda: self.ws.layout.toggle("right")) \
                .classes("aw-btn aw-btn--icon").props("flat") \
                .tooltip(t("chrome.changes_panel_tip")).mark("right-panel")
            theme.attrs(self.right_btn, {"aria-label": t("chrome.changes_panel_aria")})
            theme_btn = ui.button(icon="palette", color=None) \
                .classes("aw-btn aw-btn--icon").props("flat aria-haspopup=menu") \
                .mark("theme-toggle")
            theme.attrs(theme_btn, {"aria-label": t("chrome.theme_aria")})
            self.theme_marks: dict[str, ui.icon] = {}
            with theme_btn:
                theme.menu_tip(t("chrome.theme_tip"))
                with ui.menu().classes("aw-bm aw-bm-sub").mark("menu-themes") as self.theme_menu:
                    ui.label(t("chrome.theme_head")).classes("aw-bm-group aw-bm-head")
                    for th in theme.THEMES:
                        with ui.menu_item(on_click=lambda k=th.key: self.ws.appearance.set_theme(k), auto_close=False) \
                                .classes("aw-bm-item").mark(f"theme:{th.key}"):
                            with ui.element("span").classes("aw-swatch"):
                                theme.attrs(ui.element("span"), {"style": f"background:{th.swatch[0]}"})
                                theme.attrs(ui.element("span"), {"style": f"background:{th.swatch[1]}"})
                            ui.label(th.label).classes("aw-bm-name")
                            ui.label(t("chrome.theme_dark" if th.dark else "chrome.theme_light")).classes("aw-bm-ab")
                            self.theme_marks[th.key] = ui.icon("check").classes("aw-bm-ic aw-bm-check")
                    ui.separator()
                    with ui.menu_item(on_click=lambda: self.ws.appearance.set_theme("system"), auto_close=False) \
                            .classes("aw-bm-item").mark("theme:system"):
                        ui.icon("contrast").classes("aw-bm-ic")
                        ui.label(t("chrome.theme_system")).classes("aw-bm-name")
                        self.theme_marks["system"] = ui.icon("check").classes("aw-bm-ic aw-bm-check")
            with ui.button(icon="more_vert", color=None).classes("aw-btn aw-btn--icon") \
                    .props("flat").mark("menu-more") as more_btn:
                theme.attrs(more_btn, {"aria-label": t("chrome.more")})
                theme.menu_tip(t("chrome.more"))
                with ui.menu():
                    if self.ws.ctx.is_git:
                        ui.menu_item(t("chrome.new_branch"), on_click=lambda: self.ws.branches.new_branch())
                        ui.menu_item(t("chrome.merge_into"), on_click=lambda: self.ws.actions.open_branch_menu())
                        ui.menu_item("Git Log (Alt+9)", on_click=lambda: self.ws.actions.open_gitlog()) \
                            .mark("menu-gitlog")
                        # the "GitHub · owner/repo" section is drawn by render_github_menu on every refresh_git
                        self.github_menu = ui.element("div").mark("menu-github")
                        self.github_menu.set_visibility(False)
                        ui.separator()
                    ui.menu_item(t("chrome.start_screen"),
                                 on_click=lambda: self.ws.projects.leave_then(lambda: ui.navigate.to("/")))
                    ui.menu_item(t("chrome.tools"),
                                 on_click=lambda: self.ws.projects.leave_then(lambda: ui.navigate.to("/tools")))
                    ui.menu_item(t("chrome.settings_menu"), on_click=lambda: self.ws.appearance.open_settings()) \
                        .mark("menu-settings")
            theme.window_buttons()

    def _body(self) -> None:
        """Left rail and panels: left | centre | right, at the bottom the Terminal and Git tool windows."""
        with ui.element("div").classes("aw-body"):
            # --- left rail ---
            self.rail_buttons: dict[str, ui.button] = {}
            with ui.element("div").classes("aw-rail"):
                for key, icon, label_key in RAIL:
                    self.rail_buttons[key] = ui.button(icon=icon, color=None,
                                                       on_click=lambda k=key: self.select_view(k)) \
                        .classes("aw-rail-btn").props("flat").mark(f"view-{key}")
                    theme.attrs(self.rail_buttons[key], {"aria-label": t(label_key)})
                    _rail_tip(self.rail_buttons[key], t(label_key))
                # below: the bottom area's tool windows (JetBrains): Terminal and Git right above the settings
                ui.element("div").classes("flex-1")
                term_btn = ui.button(icon="terminal", color=None,
                                     on_click=lambda: self.ws.layout.toggle_view("terminal")) \
                    .classes("aw-rail-btn").props("flat aria-label='Terminal'").mark("rail-terminal")
                _rail_tip(term_btn, "Terminal (Ctrl+J)")
                with term_btn:          # DESIGN §left menu: a --aw-ok dot while some session of the project runs
                    self.term_dot = ui.element("span").classes("aw-rail-dot").props("aria-hidden=true") \
                        .mark("terminal-dot")
                self.term_dot.set_visibility(bool(term_manager.get().active(self.ws.ctx.id)))
                git_btn = ui.button(icon="merge_type", color=None,
                                    on_click=lambda: self.ws.layout.toggle_view("git")) \
                    .classes("aw-rail-btn").props("flat aria-label='Git'").mark("rail-git")
                _rail_tip(git_btn, "Git (Alt+9)")
                self.bottom_btns = {"terminal": term_btn, "git": git_btn}
                settings_btn = ui.button(icon="settings", color=None,
                                       on_click=lambda: self.ws.appearance.open_settings()) \
                    .classes("aw-rail-btn").props("flat").mark("rail-settings")
                theme.attrs(settings_btn, {"aria-label": t("chrome.settings_aria")})
                _rail_tip(settings_btn, t("chrome.settings_tip"))

            # --- panels: top left | centre | right; below, the Terminal and Git tool windows at full width ---
            self.vsplit = ui.splitter(horizontal=True, value=self.ws.layout.sizes["bottom"], limits=[120, 600],
                                      reverse=True, on_change=lambda e: self.ws.layout.remember("bottom", e.value)) \
                .classes("aw-split").props("unit=px")
            with self.vsplit.before:
                self.outer = ui.splitter(value=self.ws.layout.sizes["left"], limits=[180, 600],
                                         on_change=lambda e: self.ws.layout.remember("left", e.value)) \
                    .classes("aw-split aw-split--l").props("unit=px")
                with self.outer.before:
                    # tabindex=-1: a click in the panel focuses it (selection blue, not grey); not in the Tab order
                    with ui.element("div").classes("aw-pane h-full").props("tabindex=-1"):
                        with ui.element("div").classes("aw-phead"):
                            self.left_title = ui.label(t("chrome.view.files")).classes("aw-eyebrow")
                        self.views: dict[str, ui.element] = {}
                        with ui.column().classes("aw-pbody gap-0") as self.views["projects"]:
                            self.projects_view = ui.column().classes("w-full gap-0").mark("projects-view")
                        with ui.column().classes("aw-pbody") as self.views["project"]:
                            pass
                        with ui.column().classes("aw-pbody") as self.views["github"]:
                            self.github_panel = GitHubPanel(
                                self.ws.ctx.env, lambda launch, title: self.ws.dock.open_launch(launch, title)
                            )
                            self.github_panel.render()
                        with ui.column().classes("aw-pbody gap-0") as self.views["history"]:
                            self.history_panel = HistoryPanel(
                                self.ws.ctx.id, self.ws.ctx.name,
                                on_insert=lambda text: self.ws.centre.insert_prompt(text),
                                on_open=lambda record_id: self.ws.centre.open_chat_record(record_id),
                                title_of=lambda record_id: self.ws.centre.chat_title(record_id))
                            self.history_panel.build()
                with self.outer.after:
                    self.inner = ui.splitter(value=self.ws.layout.sizes["right"], limits=[200, 600], reverse=True,
                                             on_change=lambda e: self.ws.layout.remember("right", e.value)) \
                        .classes("aw-split aw-split--r").props("unit=px")
                    with self.inner.before:
                        with ui.element("div").classes("aw-center h-full"):
                            self.scrim = ui.element("div").classes("aw-scrim").mark("drawer-scrim")
                            self.scrim.on("click", lambda: self.ws.layout.close_overlay())
                            self.scrim.set_visibility(False)
                            with ui.element("div").classes("aw-banner aw-banner--warn") as self.banner:
                                ui.icon("warning")
                                self.banner_text = ui.label().classes("flex-1").mark("conflict-notice")
                                ui.button(t("chrome.open_conflicts"), color=None,
                                          on_click=lambda: self.ws.conflicts.open_conflicts()) \
                                    .classes("aw-btn aw-btn--pri aw-btn--sm").props("no-caps") \
                                    .mark("conflict-open")
                            self.banner.set_visibility(False)
                            self.conflicts_dialog = ConflictsDialog(lambda path: self.ws.conflicts.open_merge(path),
                                                                    lambda: self.ws.conflicts.continue_op(),
                                                                    lambda: self.ws.conflicts.abort_op(),
                                                                    project_name=self.ws.ctx.name,
                                                                    on_accept=lambda p, s:
                                                                    self.ws.conflicts.accept_side(p, s))
                            # split centre: tab groups (each with a bar, "+" and content); the empty state with
                            # buttons in the first group when the centre has nothing
                            self.groups = EditorGroups(
                                tree=self.ws.centre_tree,
                                on_new_task=lambda gid: self.ws.centre.new_chat(gid),
                                on_new_terminal=lambda gid: self.ws.dock.new_terminal("center", group=gid),
                                on_new_agent=lambda agent_id, gid, all_permissions: self.ws.dock.new_agent(
                                    agent_id, "center", group=gid, all_permissions=all_permissions),
                                on_new_parallel=((lambda gid: self.ws.parallel.open_task_dialog(gid))
                                                 if self.ws.ctx.is_git else None),
                                parallel_tasks=lambda: self.ws.parallel.task_items(),
                                on_open_parallel=lambda task_id, gid: self.ws.dock.open_task(task_id, gid,
                                                                                             resume=True),
                                on_open_file=lambda: self.ws.centre.focus_search(),
                                on_change=lambda: self.ws.centre.groups_changed(),
                                on_empty_terminal=lambda: self.ws.dock.new_terminal(),
                                on_moved=lambda key: self.ws.centre.tab_moved(key),
                                on_close=lambda key: self.ws.centre.close_key(key),
                                menu_extra=lambda key: (self.ws.dock.menu_extra(key)
                                                        if self.ws.dock is not None else False))
                    with self.inner.after:
                        with ui.element("div").classes("aw-pane h-full").props("tabindex=-1"):
                            with ui.element("div").classes("aw-phead"):
                                ui.label(t("chrome.changes")).classes("aw-eyebrow")
                                ui.element("div").classes("flex-1")
                                theme.attrs(ui.button(icon="refresh", color=None,
                                                      on_click=lambda: self.ws.git_status.refresh_changes(force=True))
                                            .classes("aw-btn aw-btn--icon").props("flat")
                                            .tooltip(t("chrome.refresh_changes")),
                                            {"aria-label": t("chrome.refresh_changes")})
                                theme.attrs(ui.button(icon="close", color=None,
                                                      on_click=lambda: self.ws.layout.toggle("right"))
                                            .classes("aw-btn aw-btn--icon").props("flat")
                                            .tooltip(t("chrome.hide_changes_tip")),
                                            {"aria-label": t("chrome.hide_panel_aria")})
                            self.changes = ChangesPanel(lambda c: self.ws.conflicts.open_change(c),
                                                        lambda items, st: self.ws.actions.stage_changes(items, st),
                                                        on_commit=lambda t, b, p:
                                                        self.ws.actions.do_commit_selected(t, b, p),
                                                        on_push=lambda: self.ws.actions.do_push(),
                                                        on_draft=lambda t, b: self.ws.actions.save_draft(t, b),
                                                        project_id=self.ws.ctx.id, draft=self.ws.draft)
            with self.vsplit.after:
                with ui.element("div").classes("aw-pane aw-dock h-full").props("tabindex=-1") \
                        .mark("terminal-pane") as self.term_pane:
                    with ui.row().classes("aw-tabgroup no-wrap"):
                        self.btabs = ui.tabs().classes("aw-tabs") \
                            .props("dense align=left shrink inline-label")
                        with self.btabs:
                            msg_tab = ui.tab("messages", label=t("chrome.messages")).props("no-caps")
                            ui.tab(OPS_KEY, label=t("chrome.git_ops")).props("no-caps").mark("tab-git-ops")
                        HiddenTabs(self.btabs, self.btabs.set_value, mark="hidden-tabs:dock")
                        self.dock_actions = ui.row().classes("aw-dock-head no-wrap items-center gap-1")
                    self.bpanels = ui.tab_panels(self.btabs, value=msg_tab, animated=False).props("keep-alive") \
                        .classes("aw-panels")
                    with self.bpanels:
                        with ui.tab_panel(msg_tab).classes("aw-termpanel"):
                            self.log = ui.log(max_lines=200).classes("aw-msg aw-pbody") \
                                .style(f"--aw-msg-empty: {json.dumps(t('chrome.messages_empty'), ensure_ascii=False)}")
                        with ui.tab_panel(OPS_KEY).classes("aw-termpanel"):
                            self.git_ops = GitOpsView(self.ws.ctx.id)
                self.git_window = GitWindow(
                    self.ws.ctx, self.ws.layout, on_action=lambda key, name: self.ws.actions.branch_action(key, name),
                    on_open_conflict=lambda p: self.ws.conflicts.open_merge(p),
                    on_continue=lambda: self.ws.conflicts.continue_op(),
                    on_abort=lambda: self.ws.conflicts.abort_op(),
                    reason=lambda key: menu_reason(key, self.ws.actions.menu_state(())))

    def _status(self) -> None:
        """Status bar."""
        branch = self.ws.state.branch
        # --- status bar ---------
        with ui.element("div").classes("aw-status"):
            ui.button("Terminal", icon="terminal", color=None,
                      on_click=lambda: self.ws.layout.toggle_view("terminal")) \
                .classes("aw-btn aw-btn--ghost aw-btn--sm aw-status-btn") \
                .props("flat no-caps aria-label='Terminal'") \
                .tooltip(t("chrome.terminal_tip")).mark("status-terminal")
            self.sync_chips: dict[str, tuple[ui.button, ui.tooltip]] = {}
            if self.ws.ctx.is_git:
                ui.icon("fork_right")
                self.branch_label = ui.label(branch or "…").classes("aw-mono")
                for key, kind in (("push", "out"), ("pull", "in")):        # ↑N opens the Push window, ↓M runs Pull
                    chip = ui.button("", color=None, on_click=lambda k=key: self.ws.actions.branch_action(k, None)) \
                        .classes(f"aw-sync-chip aw-sync-chip--{kind} aw-sync-chip--btn") \
                        .props("flat dense no-caps").mark(f"status-{key}")
                    with chip:
                        self.sync_chips[key] = (chip, ui.tooltip(""))
                    chip.set_visibility(False)
                self.status_state = ui.label("").mark("status-state")
            else:
                self.branch_label = ui.label("")
                self.status_state = ui.label(t("chrome.not_git")).mark("status-state")
            ui.element("div").classes("flex-1")
            self.status_env = ui.label(self.ws.ctx.env.label)

    def log_message(self, project_id: int, level: str, text: str) -> None:
        if project_id != self.ws.ctx.id:
            return
        try:
            self.log.push(f"{datetime.now():%H:%M:%S}  {text}")
        except RuntimeError:        # the client was closed, the subscription is not cancelled yet
            return

    def update_chrome(self) -> None:
        # Terminal and Git toggle the bottom area, they are not views: --pressed (grey), not --on (blue)
        for view, btn in self.bottom_btns.items():
            on = self.ws.layout.bottom_shown(view)
            btn.classes(add="aw-rail-btn--pressed" if on else "", remove="" if on else "aw-rail-btn--pressed")
            btn.props(f"aria-pressed={'true' if on else 'false'}")
        # hidden, not removed: terminal sessions keep running, the Git window keeps its selection
        self.term_pane.set_visibility(self.ws.layout.bottom_view == "terminal")
        self.git_window.root.set_visibility(self.ws.layout.bottom_view == "git")
        self.git_window.sync()
        if self.ws.layout.bottom_shown("git") and self.git_window.log is not None and not self.git_window.log.loaded:
            background_tasks.create(self.git_window.ensure_loaded(), name="git-window-load")
        for k, btn in self.rail_buttons.items():
            on = self.ws.layout.shown("left") and self.ws.state.view == k
            btn.classes(add="aw-rail-btn--on" if on else "", remove="" if on else "aw-rail-btn--on")
        self.scrim.set_visibility(self.ws.layout.overlay is not None)
        pressed = self.ws.layout.shown("right")
        self.right_btn.classes(add="aw-btn--pressed" if pressed else "", remove="" if pressed else "aw-btn--pressed")
        self.right_btn.props(f"aria-pressed={'true' if pressed else 'false'}")
        if self.ws.dock is not None:
            self.ws.dock.sync()

    def on_width(self, e) -> None:
        with contextlib.suppress(TypeError, ValueError):
            self.ws.layout.on_width(int((e.args or {}).get("width", 0)))

    def select_view(self, key: str) -> None:
        if self.ws.layout.shown("left") and self.ws.state.view == key:
            self.ws.layout.toggle("left")
            return
        self.ws.state.view = key
        for k, el in self.views.items():
            el.set_visibility(k == key)
        self.left_title.set_text(t(dict((k, label_key) for k, _i, label_key in RAIL)[key]))
        if not self.ws.layout.shown("left"):
            self.ws.layout.toggle("left")
        else:
            self.update_chrome()
        if key == "github" and self.github_panel.status is None:
            asyncio.ensure_future(self.github_panel.refresh())
        elif key == "projects":
            asyncio.ensure_future(self.ws.projects.render_projects_view())
        elif key == "history":
            asyncio.ensure_future(self.history_panel.refresh())
