"""Branch menu (the branch badge in the top bar, modelled on JetBrains) and a branch's submenu (the same in the Git
panel).

Without a search a group shows only recent branches (the current one + the latest by commit time, `RECENT` in all);
others are found by searching. A repository with hundreds of branches so does not build hundreds of rows.

Pure functions compute the actions and the reasons for disabling from the state; drawing only shows them. Every action
goes through one call `on_action(key, branch_name_or_None)`, which the workspace runs.
"""
from __future__ import annotations

import contextlib
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

from nicegui import ui

from agenticworkspace.git.branches import Branch
from agenticworkspace.git.operation import Operation
from agenticworkspace.i18n import t
from agenticworkspace.ui.components import theme

OnAction = Callable[[str, str | None], Awaitable[None]]

# rename: during a rebase HEAD is detached and the branch being rebased is not "current" — a rename breaks --continue
# new / new_from are NOT here: during an operation the "New branch" window creates a branch without switching
# (`git branch`), which does not touch the index, the working tree or the operation
_BLOCKED_BY_OP = {"switch", "merge", "delete", "revision", "revision_at", "rename", "rebase", "cherry_pick",
                  "revert"}
# actions that create commits on the current branch or move it — on a detached HEAD the commits would be lost
_NEED_BRANCH = {"merge", "preview", "rebase", "cherry_pick", "revert"}
_SUBMENU = 'anchor="top end" self="top start" max-height=70vh'
RECENT = 5                  # branches per group without a search
MATCH_LIMIT = 50            # search matches per group

# ↑/↓ moves the focus over the enabled menu rows (cyclically); from the search field ↓ jumps to the first row.
# The submenu is teleported into <body>, so its keys do not reach the top menu and vice versa.
_NAV_JS = """(e) => {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
  const items = [...e.currentTarget.querySelectorAll('.aw-bm-item:not(.disabled)')];
  if (!items.length) return;
  e.preventDefault();
  e.stopPropagation();
  const cur = document.activeElement ? document.activeElement.closest('.aw-bm-item') : null;
  const i = items.indexOf(cur);
  const step = e.key === 'ArrowDown' ? 1 : -1;
  const n = i < 0 ? (step > 0 ? 0 : items.length - 1) : (i + step + items.length) % items.length;
  items[n].focus();
}"""


def keyboard_nav(menu: ui.menu | ui.context_menu) -> None:
    """↑ ↓ between menu rows (also the ⋯ menu and the context menu in the Git panel)."""
    menu.on("keydown", js_handler=_NAV_JS)


# A context menu the server opens (`no-parent-event`: items are built for the target only on right click).
# The anchor of such a menu is its parent (the tree wrapper, all centre groups). No Quasar listeners on the anchor:
#  - a click outside (`click-outside`) ignores presses INSIDE the anchor → after a click in the tree the menu stays;
#  - `show()` on an already open menu does nothing (`processShow`) → a second right click leaves it in place.
# So, like Quasar's context menu itself: a mouse press on the anchor hides the menu, and opening first hides it and
# shows it in the new place on the next tick (`contextClick`).
def open_menu_js(menu: ui.element, x: int, y: int) -> str:
    """JS that opens the context menu `menu` at point (x, y); an open menu moves."""
    return (f"(() => {{ const m = getElement({menu.id}); if (!m) return; m.hide(); "
            f"m.$nextTick(() => m.show({{clientX: {int(x)}, clientY: {int(y)}}})); }})()")


def close_on_press(anchor: ui.element, menu: ui.element) -> None:
    """A press of any mouse button on the anchor closes the menu (a right click then opens it again, at the pointer)."""
    anchor.on("mousedown", js_handler=f"() => getElement({menu.id})?.hide()")


# The first arrival of the mouse or focus on a row is reported to the server once (a flag on the DOM element).
_APPROACH_JS = "(e) => { const t = e.currentTarget; if (!t.dataset.awBuilt) { t.dataset.awBuilt = '1'; emit(); } }"
# A click (right click) before its submenu existed in the browser: Quasar could not open it, so the server opens it.
# `data-aw-ready` comes together with the submenu — from then on Quasar opens it itself (no server event, no double).
_OPEN_JS = "(e) => { if (!e.currentTarget.hasAttribute('data-aw-ready')) { e.preventDefault(); emit(); } }"

Opener = tuple[ui.element, str, Callable[[], None]]      # (target, event "click"/"contextmenu", open)


def on_approach(trigger: ui.element, build: Callable[[], None], opens: tuple[Opener, ...] = ()) -> Callable[[], None]:
    """Builds a row's submenu only when the user approaches it (mouse over the row or focus in it) — so before a click
    or Shift+F10 it is already in the browser, and a list of hundreds of branches does not build thousands of menu rows
    upfront.

    `opens`: a click on the target before the submenu is in the browser (the mouse rested on a new row, or "mouseenter"
    and the click came almost together) builds it and opens it on the server. Returns `ensure()` (builds if not yet)."""
    built = [False]

    def ensure(_e=None) -> None:
        if built[0]:
            return
        build()             # an exception: stays unbuilt (the next approach tries again), the opening is not done
        built[0] = True
        for target, _event, _open in opens:
            target.props("data-aw-ready")

    def opener(open_: Callable[[], None]) -> Callable[[], None]:
        return lambda: (ensure(), open_())

    trigger.on("mouseenter", ensure, [], js_handler=_APPROACH_JS)
    trigger.on("focusin", ensure, [], js_handler=_APPROACH_JS)
    for target, event, open_ in opens:
        target.on(event, opener(open_), [], js_handler=_OPEN_JS)
    return ensure


def truncated_tooltip(label: ui.label, text: str) -> ui.tooltip:
    """A tooltip with the full text only when the label is shortened ("…") — only the browser knows the width."""
    with label:
        tip = ui.tooltip(text).props("no-parent-event")
    label.on("mouseenter", js_handler=f"(e) => {{ const t = e.currentTarget; "
                                      f"if (t.scrollWidth > t.clientWidth) getElement({tip.id}).show(); }}")
    label.on("mouseleave", js_handler=f"() => getElement({tip.id}).hide()")
    return tip


@dataclass(frozen=True)
class MenuState:
    branches: tuple[Branch, ...] = ()
    current: str | None = None        # None = detached HEAD
    operation: Operation | None = None
    unresolved: int = 0
    busy: bool = False
    staged: int = 0
    push: str = ""                    # why push has nothing to send (`git.actions.push_blocked`); empty = it has
    tasks: tuple[tuple[str, int, str], ...] = ()  # the project's parallel tasks: (branch, task id, task name)


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    reason: str = ""                  # non-empty = disabled; the tooltip text
    shortcut: str = ""                # keyboard shortcut (on the right of the menu row)
    icon: str = ""                    # icon before the label (only general actions of the top menu)


def matches(text: str, query: str) -> bool:
    return query.strip().casefold() in text.casefold()


def reason(key: str, s: MenuState) -> str:
    """Why an action is disabled (empty = enabled); the same in the branch menu and in the Git Log."""
    if s.busy:
        return t("git.actions.busy")
    if s.operation is not None and key in _BLOCKED_BY_OP:
        return t("git.branch_menu.op_running", title=s.operation.title)
    if s.current is None and key in _NEED_BRANCH:
        return t("git.error.detached")
    if key == "commit" and s.staged == 0:
        return t("git.branch_menu.no_staged")
    if key == "push" and s.push:
        return s.push
    return ""


# shortcuts as in JetBrains (`ui.workspace.keys.shortcut` runs them)
SHORTCUTS = {"pull": "Ctrl+T", "commit": "Ctrl+K", "push": "Ctrl+Shift+K"}


def _actions(pairs: list[tuple[str, str]], s: MenuState) -> list[Action]:
    return [Action(key, label, reason(key, s), SHORTCUTS.get(key, "")) for key, label in pairs]


_ICONS = {"fetch": "sync_alt", "pull": "download", "commit": "commit", "push": "upload", "new": "add"}


def general_actions(s: MenuState) -> list[Action]:
    """General actions: synchronisation first (Fetch, Pull, Commit, Push), then branches (`branch_group` separates
    them)."""
    return [replace(a, icon=_ICONS.get(a.key, "")) for a in _actions(
        [("fetch", "Fetch"), ("pull", "Pull"), ("commit", "Commit…"), ("push", "Push"),
         ("new", t("chrome.new_branch")), ("revision", t("git.branch_menu.revision"))], s)]


def branch_group(a: Action) -> bool:
    return a.key in ("new", "revision")


def visible_branches(items: list[Branch], query: str) -> tuple[list[Branch], int]:
    """(branches shown, how many are not shown). With a search: matches (at most `MATCH_LIMIT`). Without a search: the
    current branch and then the latest by commit time, `RECENT` in all."""
    if query.strip():
        found = [b for b in items if matches(b.name, query)]
        return found[:MATCH_LIMIT], max(0, len(found) - MATCH_LIMIT)
    recent = sorted(items, key=lambda b: (not b.current, -b.date, b.name.lower()))[:RECENT]
    return recent, len(items) - len(recent)


def operation_actions(s: MenuState) -> list[Action]:
    if s.operation is None:
        return []
    return _actions([("op_open", t("chrome.open_conflicts")), ("op_continue", t("git.branch_menu.continue")),
                     ("op_abort", t("git.branch_menu.abort"))], s)


def branch_actions(b: Branch, s: MenuState) -> list[Action]:
    cur, x = s.current or "HEAD", b.name
    new_from = ("new_from", t("git.branch_menu.new_from", name=x))
    preview = ("preview", t("git.branch_menu.preview", current=cur))
    merge = ("merge", t("git.branch_menu.merge", name=x, current=cur))
    rebase = ("rebase", t("git.branch_menu.rebase", name=x, current=cur))
    switch, rename = ("switch", t("git.branch_menu.switch")), ("rename", t("git.branch_menu.rename"))
    if b.is_remote:
        pairs = [switch, new_from, preview, merge, rebase]
    elif b.current:
        pairs = [new_from, rename]
    else:
        pairs = [switch, new_from, preview, merge, rebase, rename, ("delete", t("git.branch_menu.delete"))]
    acts = _actions(pairs, s)
    if b.is_remote or not b.worktree:
        return acts
    # the branch is checked out in another folder (git worktree): Git neither switches nor deletes it here; the reason
    # stays after a Git action ends too, so it takes precedence over being busy
    task = next((t for t in s.tasks if t[0] == x), None)
    why = t("git.branch_menu.in_task", task=task[2]) if task else t("git.branch_menu.in_folder", path=b.worktree)
    acts = [replace(a, reason=why) if a.key in ("switch", "delete") else a for a in acts]
    return [Action("open_task", t("git.branch_menu.open_task")), *acts] if task else acts


def render_actions(actions: list[Action], name: str | None, on_action: OnAction, marker: str,
                   close: Callable[[], Awaitable[None] | None], *, icons: bool = False) -> None:
    """Action rows in the current menu. A click closes the menu (`close`, may be async) and then starts the action."""
    with_icons = icons or any(a.icon for a in actions)
    for a in actions:
        async def run(_e=None, key: str = a.key) -> None:
            closed = close()
            if inspect.isawaitable(closed):
                await closed
            await on_action(key, name)

        if with_icons:                  # an icon or empty space for it: the labels line up in a column
            with ui.menu_item(on_click=run, auto_close=False).classes("aw-bm-item").mark(f"{marker}:{a.key}") as item:
                ui.icon(a.icon).classes("aw-bm-ic").props("aria-hidden=true")
                ui.label(a.label).classes("aw-bm-name")
        else:
            item = ui.menu_item(a.label, on_click=run, auto_close=False).classes("aw-bm-item") \
                .mark(f"{marker}:{a.key}")
        if a.shortcut:
            with item, ui.item_section().props("side"):
                ui.label(a.shortcut).classes("aw-kbd")
        if a.reason:
            item.disable()
            with item:
                ui.tooltip(a.reason)


class BranchMenu:
    """The top branch menu: operation in progress, search, general actions, Local/Remote groups with submenus."""

    def __init__(self, on_action: OnAction, trigger: ui.element | None = None) -> None:
        self.on_action = on_action
        self.trigger = trigger            # trigger (badge): gets the focus back after an action from a submenu
        self.state = MenuState()
        self.query = ""
        self.collapsed: set[str] = set()
        # no-parent-event: only `show()` opens the menu (it refreshes branches first), not Quasar's click on the badge
        with ui.menu().props("no-parent-event max-height=70vh").classes("aw-bm").mark("branch-menu") as self.menu:
            self.search = ui.input(placeholder=t("git.branch_menu.search"),
                                   on_change=lambda e: self._on_query(e.value)) \
                .props("dense outlined autofocus clearable") \
                .classes("aw-bm-search").mark("branch-menu-search")
            theme.attrs(self.search, {"aria-label": t("git.branch_menu.search")})
            with self.search.add_slot("prepend"):
                ui.icon("search").classes("aw-bm-ic")
            self.body = ui.element("div").classes("aw-bm-list")
        keyboard_nav(self.menu)

    def show(self, s: MenuState) -> None:
        self.state = s
        # as in JetBrains: remote branches are collapsed until the user opens them
        self.collapsed = {"remote"}
        self.query = ""
        self.search.set_value("")
        self._render()
        self.menu.open()

    def _on_query(self, value: str | None) -> None:
        self.query = value or ""
        self._render()

    def _toggle(self, group: str) -> None:
        self.collapsed ^= {group}
        self._render()

    async def _close_sub(self, sub: ui.menu) -> None:
        """Closes the submenu and the top menu and returns the focus to the trigger before the action opens a window (it
        remembers the focus for Esc). On closing the top menu Quasar returns the focus to the trigger, but a still open
        submenu grabs it back and disappears with it (focus → body). The message goes after the updates, so the focus
        comes after both close."""
        sub.close()
        self.menu.close()
        if self.trigger is not None:
            with contextlib.suppress(TimeoutError):
                await ui.run_javascript(f"getHtmlElement({self.trigger.id}).focus()")

    def _render(self) -> None:
        s, q = self.state, self.query.strip()       # a space alone is not a search
        self.body.clear()
        with self.body:
            shown = False
            ops = operation_actions(s)
            if ops and not q:
                ui.label(t("git.branch_menu.op_head", title=s.operation.title, n=s.unresolved)).classes("aw-bm-op") \
                    .mark("branch-menu-operation")
                render_actions(ops, None, self.on_action, "branch-menu", self.menu.close, icons=True)
                shown = True
            general = [a for a in general_actions(s) if matches(a.label, q)]
            for part in ([a for a in general if not branch_group(a)], [a for a in general if branch_group(a)]):
                if not part:
                    continue
                if shown:
                    ui.separator()
                # icons even when no action in this part has one (search): the labels stay in the same column
                render_actions(part, None, self.on_action, "branch-menu", self.menu.close, icons=True)
                shown = True
            # the group id goes into marks; the visible title comes from the catalog
            for remote, title, label in ((False, "local", t("git.panel.local")),
                                         (True, "remote", t("git.panel.remote"))):
                group = [b for b in s.branches if b.is_remote is remote]
                items, hidden = visible_branches(group, q)
                if not items:
                    continue
                if shown:
                    ui.separator()
                shown = True
                expanded = bool(q) or title not in self.collapsed
                with ui.menu_item(on_click=lambda _e=None, t=title: self._toggle(t), auto_close=False) \
                        .classes("aw-bm-item aw-bm-group").props(f"aria-expanded={str(expanded).lower()}") \
                        .mark(f"branch-menu-group:{title}"):
                    ui.icon("expand_more" if expanded else "chevron_right").classes("aw-bm-ic")
                    ui.label(label).classes("aw-bm-name")
                    ui.label(str(len(items) + hidden if q else len(group))).classes("aw-count")
                if expanded:
                    for b in items:
                        self._branch_row(b)
                    if hidden:
                        more = (t("git.branch_menu.more_matches", n=hidden) if q else
                                t("git.branch_menu.more_recent", shown=len(items), total=len(group)))
                        ui.label(more).classes("aw-bm-more").mark(f"branch-menu-more:{title}")
            if not shown:
                ui.label(t("git.branch_menu.no_matches")).classes("aw-bm-empty").mark("branch-menu-empty")

    def _branch_row(self, b: Branch) -> None:
        s = self.state
        with ui.menu_item(auto_close=False).classes("aw-bm-item aw-bm-branch") \
                .props("aria-haspopup=menu").mark(f"branch-menu-branch:{b.name}") as row:
            if b.current:
                row.props("aria-current=true")      # the icon is decorative: the attribute tells the state
            # current branch: a badge (as in JetBrains) and a bold name; others: a branch icon
            ui.icon("sell" if b.current else "fork_right").props("aria-hidden=true") \
                .classes("aw-bm-ic" + (" aw-bm-ic--cur" if b.current else ""))
            name = ui.label(b.name).classes("aw-mono aw-bm-name" + (" aw-bm-name--cur" if b.current else ""))
            truncated_tooltip(name, t("git.branch_menu.current", name=b.name) if b.current else b.name)
            if b.ahead or b.behind:
                ui.label(f"↑{b.ahead} ↓{b.behind}").classes("aw-mono aw-bm-ab")
            if b.upstream:
                ui.label(b.upstream).classes("aw-mono aw-bm-up")
            ui.icon("chevron_right").classes("aw-bm-ic")
        subs: list[ui.menu] = []

        def build() -> None:
            with row:
                with ui.menu().props(_SUBMENU).classes("aw-bm aw-bm-sub") as sub:
                    render_actions(branch_actions(b, s), b.name, self.on_action, f"branch-menu-branch:{b.name}",
                                   lambda: self._close_sub(sub))
                keyboard_nav(sub)
                sub.on("keydown.left", sub.close)
            subs.append(sub)

        ensure = on_approach(row, build, ((row, "click", lambda: subs[0].open()),))
        row.on("keydown.right", lambda: (ensure(), subs[0].open()), [])
