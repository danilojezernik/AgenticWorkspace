"""The branch column in the bottom "Git" window (modelled on the Git window in JetBrains IDEs): the conflict list
during an operation, the current branch (upstream, ↑/↓, remotes, last fetch) and the branch tree (Local · Remote →
remote; the ⋯ button and a right click open the branch's submenu). A click on a branch selects it (`on_select`) — the
Git window filters the log by it."""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime

from nicegui import ui

from agenticworkspace.core import proc
from agenticworkspace.git.branches import Branch
from agenticworkspace.git.conflicts import ConflictFile
from agenticworkspace.git.operation import Operation
from agenticworkspace.git.status import RepoStatus
from agenticworkspace.i18n import t, tn
from agenticworkspace.ui.components import conflict_list, theme
from agenticworkspace.ui.components.branch_menu import (
    SHORTCUTS,
    MenuState,
    OnAction,
    branch_actions,
    keyboard_nav,
    on_approach,
    render_actions,
)
from agenticworkspace.ui.components.git_log import fmt_date, fmt_short

DEFAULT_BRANCHES = ("main", "master", "trunk")
# click / Enter on a branch row selects the branch — except on the ⋯ button and in its (context) menu
_ROW_CLICK_JS = "(e) => { if (!e.target.closest('.aw-gtree-more, .q-menu')) emit(); }"
# role=button: space like Enter, without scrolling the column (the ⋯ button keeps its own)
_ROW_SPACE_JS = "(e) => { if (!e.target.closest('.aw-gtree-more, .q-menu')) { e.preventDefault(); emit(); } }"


@dataclass(frozen=True)
class GitData:
    status: RepoStatus
    branches: list[Branch] = field(default_factory=list)
    remotes: dict[str, str] = field(default_factory=dict)
    last_fetch: datetime | None = None
    operation: Operation | None = None
    conflicts: tuple[ConflictFile, ...] = ()
    tasks: tuple[tuple[str, int, str], ...] = ()     # parallel tasks: (branch, task id, name) — `MenuState.tasks`


def short_url(url: str) -> str:
    """`https://github.com/a/b.git` → `github.com/a/b`; `git@github.com:a/b.git` → `github.com/a/b`."""
    # `git remote -v` does not mask credentials: redact first (tokens, `?token=`), then everything up to the LAST `@`
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", proc.redact(url.strip()), flags=re.I)
    u = re.sub(r"^[^/\s]*@", "", u)
    u = re.sub(r"^([^/:]+):(?!\d)", r"\1/", u)         # scp form git@host:path
    return re.sub(r"\.git/?$", "", u).rstrip("/")


def split_remote(name: str, remotes: list[str]) -> tuple[str, str]:
    """`origin/feature/x` → (`origin`, `feature/x`); a remote name can contain `/` (longest match)."""
    for r in sorted(remotes, key=len, reverse=True):
        if name.startswith(r + "/"):
            return r, name[len(r) + 1:]
    head, _, rest = name.partition("/")
    return head, rest or name


class GitPanel:
    def __init__(self, on_action: OnAction, on_open_conflict: Callable[[str], object],
                 on_continue: Callable[[], Awaitable[None]], on_abort: Callable[[], Awaitable[None]], *,
                 on_select: Callable[[str], object] | None = None) -> None:
        self.on_action = on_action
        self.on_open_conflict, self.on_continue, self.on_abort = on_open_conflict, on_continue, on_abort
        self.on_select = on_select
        self.selected: str | None = None          # the branch the log is filtered by (highlighted in the tree)
        self.filter = "all"
        self.collapsed: set[str] = set()          # collapsed groups of the branch tree (kept on rebuild)
        self._shown: tuple[GitData | None, str | None] = (None, None)
        self.last: object = None
        self._rows: dict[str, ui.element] = {}
        self.body = ui.column().classes("w-full gap-0 aw-git")

    def show(self, data: GitData | None, error: str | None = None) -> None:
        # The panel does not show changed/new files; they change all the time while an agent works and a rebuild would
        # close an open ⋯/context menu of a row.
        shown = replace(data, status=replace(data.status, unstaged=[], untracked=[])) if data else None
        if (shown, error) == self.last:
            return
        self.last = (shown, error)
        self._shown = (data, error)
        self._rebuild()

    def set_selected(self, name: str | None) -> None:
        """Highlights the selected branch without a rebuild (an open ⋯/context menu stays open)."""
        self.selected = name
        for key, row in self._rows.items():
            self._mark(row, key == name)

    @staticmethod
    def _mark(row: ui.element, on: bool) -> None:
        row.classes(add="aw-row--on aw-gtree--sel" if on else "", remove="" if on else "aw-row--on aw-gtree--sel")
        row.props(f"aria-pressed={'true' if on else 'false'}")

    def _rebuild(self) -> None:
        data, error = self._shown
        self.body.clear()
        self._rows = {}
        with self.body:
            if error:
                theme.empty("error", error)
            elif data is None or not data.status.is_repo:
                theme.empty("folder_off", t("git.error.no_repo"))
            else:
                self._render(data)

    def _set_filter(self, value: str) -> None:
        self.filter = value
        self._rebuild()

    def _toggle(self, key: str) -> None:
        self.collapsed.symmetric_difference_update({key})
        self._rebuild()

    # --- drawing --------------------------------------------------------------------------------------------------
    def _render(self, d: GitData) -> None:
        conflict_list.render(d.operation, d.conflicts, self.filter, on_open=self.on_open_conflict,
                             on_filter=self._set_filter, on_continue=self.on_continue, on_abort=self.on_abort)
        self._current(d)
        self._branches(d)

    def _current(self, d: GitData) -> None:
        """The current branch (JetBrains "HEAD (Current Branch)"): the name with ↑/↓, below it the upstream, remotes and
        last fetch — without a card, aligned with the tree below."""
        st = d.status
        with ui.element("div").classes("aw-gcur").mark("git-current"):
            with ui.row().classes("aw-gcur-top"):
                ui.icon("sell" if st.branch else "commit").classes("aw-gic aw-gic--cur")
                name = st.branch or (t("git.status.detached_at", head=st.head) if st.head
                                     else t("git.status.detached"))
                theme.attrs(ui.label(name), {"title": t("git.panel.current", name=name) if st.branch else name}) \
                    .classes("aw-gcur-name aw-name").mark("git-current-branch")
                if st.upstream:
                    ahead, behind = st.ahead or 0, st.behind or 0
                    with ui.row().classes("aw-sync no-wrap").mark("git-ahead-behind"):
                        self._chip(f"↑{ahead}", "out", "push" if ahead else None, "git-ahead",
                                   tn("git.sync.ahead_tip", ahead, upstream=st.upstream, key=SHORTCUTS["push"])
                                   if ahead else t("git.panel.nothing_to_push"))
                        self._chip(f"↓{behind}", "in", "pull" if behind else None, "git-behind",
                                   tn("git.sync.behind_remote_tip", behind, key=SHORTCUTS["pull"])
                                   if behind else t("git.panel.nothing_to_pull"))
            if st.upstream:
                self._line("cloud_queue", st.upstream, title=t("git.panel.upstream_tip"))
            elif d.remotes:
                self._line("cloud_off", t("git.panel.no_upstream"))
            else:
                self._line("cloud_off", t("git.panel.no_remote"))
            for rname, url in d.remotes.items():
                self._line("link", short_url(url), key=rname, title=f"{rname}: {proc.redact(url)}")
            if d.remotes:
                if d.last_fetch:
                    when = fmt_short(int(d.last_fetch.timestamp()))
                    at = f"{fmt_date(d.last_fetch)} {d.last_fetch:%H:%M}"
                    self._line("schedule", f"fetch {when}", title=t("git.panel.last_fetch_tip", when=at))
                else:
                    self._line("schedule", t("git.panel.no_fetch"), title=t("git.panel.no_fetch_tip"))

    def _chip(self, text: str, kind: str, action: str | None, marker: str, tip: str) -> None:
        """Badge ↑N / ↓M: with an action (N > 0) a button that opens push or runs pull; without an action just a
        label."""
        cls = "aw-sync-chip" + (f" aw-sync-chip--{kind}" if action else "")
        if action is None:
            ui.label(text).classes(cls).tooltip(tip)
            return
        btn = ui.button(text, color=None, on_click=lambda: self.on_action(action, None)) \
            .classes(cls + " aw-sync-chip--btn").props("flat dense no-caps").tooltip(tip).mark(marker)
        theme.attrs(btn, {"aria-label": tip})           # the upstream name can contain a quote

    @staticmethod
    def _line(icon: str, text: str, *, key: str | None = None, title: str | None = None) -> None:
        with ui.row().classes("aw-gcur-line items-center"):
            ui.icon(icon)
            if key:
                ui.label(key).classes("aw-gcur-key")
            label = ui.label(text).classes("aw-name")
            if title:
                theme.attrs(label, {"title": title})

    @staticmethod
    def _section(label: str, count: str | None = None) -> ui.row:
        """Section header (Branches, Recent commits): name, counter, actions on the right (the caller puts them in
        `with`)."""
        with ui.row().classes("aw-gsec") as row:
            ui.label(label).classes("aw-name")
            if count is not None:
                ui.label(count).classes("aw-count")
            ui.element("div").classes("flex-1")
        return row

    def _branches(self, d: GitData) -> None:
        st = d.status
        with self._section(t("git.window.branches"), str(len(d.branches))):
            theme.attrs(ui.button(icon="add", color=None, on_click=lambda: self.on_action("new", None))
                        .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat")
                        .tooltip(t("chrome.new_branch")).mark("git-new-branch"),
                        {"aria-label": t("git.dialog.new_branch.title")})
        s = MenuState(tuple(d.branches), st.branch, d.operation, len(conflict_list.remaining(d.conflicts)),
                      False, len(st.staged), tasks=d.tasks)    # `branch_action` refuses a parallel action
        local = [b for b in d.branches if not b.is_remote]
        remote = [b for b in d.branches if b.is_remote]
        if local and self._group("local", t("git.panel.local"), len(local), None, 0):
            for b in local:
                self._branch_row(b, s, b.name, 1)
        if remote and self._group("remote", t("git.panel.remote"), len(remote), None, 0):
            groups: dict[str, list[tuple[Branch, str]]] = {}
            for b in remote:
                r, short = split_remote(b.name, list(d.remotes))
                groups.setdefault(r, []).append((b, short))
            for r, items in groups.items():
                if self._group(f"remote:{r}", r, len(items), "folder", 1):
                    for b, short in items:
                        self._branch_row(b, s, short, 2)

    def _group(self, key: str, label: str, count: int, icon: str | None, depth: int) -> bool:
        """A collapsible group of the tree; returns whether it is expanded."""
        open_ = key not in self.collapsed
        with ui.element("div").classes(f"aw-row aw-gtree aw-gtree--grp aw-gtree--d{depth}") \
                .props(f"tabindex=0 role=button aria-expanded={'true' if open_ else 'false'}") \
                .mark(f"git-group:{key}") as row:
            ui.icon("expand_more" if open_ else "chevron_right").classes("aw-gtree-chev")
            if icon:
                ui.icon(icon).classes("aw-gic")
            theme.attrs(ui.label(label), {"title": label}).classes("aw-name")
            ui.label(str(count)).classes("aw-gtree-n")
            row.on("click", lambda _e, k=key: self._toggle(k))
            row.on("keydown.enter", lambda _e, k=key: self._toggle(k))
            row.on("keydown.space", lambda _e, k=key: self._toggle(k), [], js_handler=_ROW_SPACE_JS)
        return open_

    def _branch_row(self, b: Branch, s: MenuState, label: str, depth: int) -> None:
        # tabindex=0: the row gets focus, Shift+F10 (the browser fires `contextmenu`) opens the same submenu
        # w-full: the column aligns left — else a long name is not shortened and the ⋯ button falls out of the panel
        short = label.rsplit("/", 1)[-1] if b.is_remote else label
        with ui.element("div").classes(f"aw-row aw-gtree aw-gtree--d{depth} w-full" +
                                       (" aw-gtree--cur" if b.current else "")) \
                .props("tabindex=0 role=button").mark(f"branch:{b.name}") as row:
            title = t("git.panel.current", name=b.name) if b.current else b.name
            theme.attrs(row, {"title": t("git.panel.select_tip", title=title) if self.on_select else title})
            ui.element("span").classes("aw-gtree-sp").props("aria-hidden=true")
            if b.current:
                ui.icon("sell").classes("aw-gic aw-gic--cur")
            elif short in DEFAULT_BRANCHES:
                ui.icon("star").classes("aw-gic aw-gic--star")
            else:
                ui.icon("fork_right").classes("aw-gic")
            ui.label(label).classes("aw-name")
            if b.ahead:
                ui.label(f"↑{b.ahead}").classes("aw-sync-chip aw-sync-chip--out") \
                    .tooltip(t("git.panel.to_push", n=b.ahead))
            if b.behind:
                ui.label(f"↓{b.behind}").classes("aw-sync-chip aw-sync-chip--in") \
                    .tooltip(t("git.panel.to_pull", n=b.behind))
            ui.element("div").classes("flex-1")
            with ui.button(icon="more_horiz", color=None).classes("aw-btn aw-btn--ghost aw-btn--sm aw-gtree-more") \
                    .props("flat aria-haspopup=menu") \
                    .mark(f"panel-branch:{b.name}") as more:
                theme.attrs(more, {"aria-label": t("git.panel.branch_actions", name=b.name)})
                theme.menu_tip(t("git.panel.branch_actions", name=b.name))
        self._rows[b.name] = row
        self._mark(row, b.name == self.selected)
        if self.on_select is not None:
            select = self.on_select
            row.on("click", lambda _e, n=b.name: select(n), [], js_handler=_ROW_CLICK_JS)
            row.on("keydown.enter", lambda _e, n=b.name: select(n), [], js_handler=_ROW_CLICK_JS)
            row.on("keydown.space", lambda _e, n=b.name: select(n), [], js_handler=_ROW_SPACE_JS)
        menus: list[ui.menu] = []
        ctx_menus: list[ui.context_menu] = []

        def build() -> None:            # ⋯ and the context menu only when the row is approached (`on_approach`)
            actions = branch_actions(b, s)
            with more:
                with ui.menu().classes("aw-bm aw-bm-sub") as menu:
                    render_actions(actions, b.name, self.on_action, f"panel-branch:{b.name}", menu.close)
                keyboard_nav(menu)
            with row:
                with ui.context_menu().classes("aw-bm aw-bm-sub") as ctx_menu:
                    render_actions(actions, b.name, self.on_action, f"panel-branch-ctx:{b.name}", ctx_menu.close)
                keyboard_nav(ctx_menu)
            menus.append(menu)
            ctx_menus.append(ctx_menu)

        on_approach(row, build, ((more, "click", lambda: menus[0].open()),
                                 (row, "contextmenu", lambda: ctx_menus[0].open())))
