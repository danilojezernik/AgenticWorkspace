"""The bottom "Git" tool window (modelled on the Git window in JetBrains IDEs): from left to right the branch column
(`GitPanel`), the log with the graph and the changed files with details of the selected commit (`GitLogView`).

The window shares the bottom space with the Terminal (`PanelLayout.bottom_view`); the history is first read only when
the window is open. A click on a branch filters the log to that branch, another click removes the filter."""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from nicegui import ui

from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.branch_menu import OnAction
from agenticworkspace.ui.components.git_log import GitLogView
from agenticworkspace.ui.components.git_panel import GitData, GitPanel
from agenticworkspace.ui.components.layout import RAIL, PanelLayout

BRANCHES_MIN = 900                  # width of the bottom panel (px) under which the branch column hides by itself
BRANCHES_W, BRANCHES_LIMITS = 240, [160, 480]
DETAIL_W, DETAIL_LIMITS = 380, [260, 640]


def branches_fit(width: int) -> bool:
    """Whether the bottom panel (across the whole window width except the left edge) has room for the branch column."""
    return width - RAIL >= BRANCHES_MIN


class GitWindow:
    def __init__(self, ctx: ProjectContext, layout: PanelLayout, *, on_action: OnAction,
                 on_open_conflict: Callable[[str], object], on_continue: Callable[[], Awaitable[None]],
                 on_abort: Callable[[], Awaitable[None]], reason: Callable[[str], str]) -> None:
        self.ctx, self.layout = ctx, layout
        self.panel: GitPanel | None = None
        self.log: GitLogView | None = None
        # branch column: the user's choice in a wide panel; in a narrow one (below the threshold) hidden by default, a
        # button opens it
        self.branches_on = True
        self._narrow_open = False
        self._branches_w = BRANCHES_W
        self._applied: bool | None = None
        self._cols: ui.splitter | None = None
        self._branches_col: ui.element | None = None
        self._branches_btn: ui.button | None = None
        with ui.element("div").classes("aw-pane aw-gitwin h-full").props("tabindex=-1").mark("git-window") as self.root:
            with ui.element("div").classes("aw-dock-head aw-gitwin-head"):
                ui.label("Git").classes("aw-gitwin-title")
                if ctx.is_git:
                    self._branches_btn = theme.attrs(
                        ui.button(icon="view_sidebar", color=None, on_click=self._toggle_branches)
                        .classes("aw-btn aw-btn--icon").props("flat").mark("git-branches-toggle")
                        .tooltip(t("git.window.branches_tip")), {"aria-label": t("git.window.branches")})
                    theme.attrs(ui.button(icon="refresh", color=None, on_click=self.refresh)
                                .classes("aw-btn aw-btn--icon").props("flat")
                                .tooltip(t("git.window.refresh")).mark("git-refresh"),
                                {"aria-label": t("git.window.refresh")})
                ui.element("div").classes("flex-1")
                self._max_btn = ui.button(icon="open_in_full", color=None, on_click=self._toggle_max) \
                    .classes("aw-btn aw-btn--icon").props("flat").mark("git-maximize")
                theme.attrs(self._max_btn, {"aria-label": t("window.maximize")})
                with self._max_btn:
                    self._max_tip = ui.tooltip(t("window.maximize"))
                theme.attrs(ui.button(icon="expand_more", color=None, on_click=self._hide)
                            .classes("aw-btn aw-btn--icon").props("flat").mark("git-hide")
                            .tooltip(t("git.window.hide")), {"aria-label": t("git.window.hide")})
            if not ctx.is_git:
                with ui.element("div").classes("aw-gitwin-body"):
                    theme.empty("folder_off", t("git.error.no_repo"))
            else:
                self.log = GitLogView(ctx, on_action=on_action, reason=reason, on_ref=self._ref_changed)
                self._cols = ui.splitter(value=BRANCHES_W, limits=BRANCHES_LIMITS,
                                         on_change=lambda e: self._remember(e.value)) \
                    .classes("aw-split aw-gitwin-body").props("unit=px")
                with self._cols.before:
                    with ui.column().classes("aw-pbody aw-gitwin-branches") as self._branches_col:
                        self.panel = GitPanel(on_action, on_open_conflict, on_continue, on_abort,
                                              on_select=self._select_branch)
                with self._cols.after:
                    inner = ui.splitter(value=DETAIL_W, limits=DETAIL_LIMITS, reverse=True) \
                        .classes("aw-split").props("unit=px")
                    with inner.before:
                        self.log.render_list()
                    with inner.after:
                        self.log.render_detail()
        self.sync()

    # --- data ---------------------------------------------------------------------------------------------------------
    def show_data(self, data: GitData | None, error: str | None = None) -> None:
        if self.panel is not None:
            self.panel.show(data, error)

    async def ensure_loaded(self) -> None:
        """First opening of the window: the history is read (before that the Git window does not read)."""
        if self.log is not None and not self.log.loaded:
            await self.log.load(keep=False)

    async def open(self, sha: str | None = None) -> None:
        """Opening from the menu or by a click on a commit: the history is read or refreshed and `sha` selected if
        needed."""
        if self.log is None:
            return
        await self.log.load(keep=self.log.loaded)
        if sha:
            await self.log.select(sha)

    async def refresh(self) -> None:
        if self.log is not None:
            await self.log.load(keep=True)

    async def changed(self, signature: object) -> None:
        """Branches or HEAD changed (also from outside): an open history refreshes; an unopened one is not read, but the
        signature is saved as the baseline, so that the first change after opening the window already refreshes the
        history."""
        if self.log is None:
            return
        if self.log.loaded:
            await self.log.maybe_reload(signature)
        else:
            self.log.signature = signature

    def dispose(self) -> None:
        if self.log is not None:
            self.log.dispose()

    # --- branches -----------------------------------------------------------------------------------------------------
    async def _select_branch(self, name: str) -> None:
        if self.log is not None:
            await self.log.set_ref(None if name == self.log.ref_name else name)

    def _ref_changed(self, ref: str | None) -> None:
        if self.panel is not None:
            self.panel.set_selected(ref)

    # --- layout -------------------------------------------------------------------------------------------------------
    def branches_shown(self) -> bool:
        return self.branches_on if branches_fit(self.layout.width) else self._narrow_open

    def _toggle_branches(self) -> None:
        if branches_fit(self.layout.width):
            self.branches_on = not self.branches_on
        else:
            self._narrow_open = not self._narrow_open
        self.sync()

    def _toggle_max(self) -> None:
        self.layout.set_bottom_max(not self.layout.bottom_max)
        self.sync()

    def _hide(self) -> None:
        self.layout.toggle("bottom")
        self.sync()

    def _remember(self, value: object) -> None:
        """Dragging the branch column handle (the width holds until the end of the session)."""
        try:
            width = int(value)          # type: ignore[arg-type]
        except (TypeError, ValueError):
            return
        if self._applied and width >= BRANCHES_LIMITS[0]:
            self._branches_w = width

    def sync(self) -> None:
        """Header buttons and the branch column by the layout state (maximised, window width, the user's choice)."""
        maxed = self.layout.bottom_max
        label = t("window.restore" if maxed else "window.maximize")
        self._max_btn.props(f"icon={'close_fullscreen' if maxed else 'open_in_full'}")
        theme.attrs(self._max_btn, {"aria-label": label}).update()
        self._max_tip.set_text(label)
        if self._cols is None or self._branches_col is None or self._branches_btn is None:
            return
        show = self.branches_shown()
        self._branches_btn.props(f"aria-pressed={'true' if show else 'false'}")
        self._branches_btn.classes(add="aw-btn--pressed" if show else "", remove="" if show else "aw-btn--pressed")
        if show == self._applied:
            return
        self._applied = show
        self._branches_col.set_visibility(show)
        self._cols.props["limits"] = BRANCHES_LIMITS if show else [0, 0]
        self._cols.set_value(self._branches_w if show else 0)
        self._cols.classes(add="" if show else "aw-collapsed", remove="aw-collapsed" if show else "")
        self._cols.update()
