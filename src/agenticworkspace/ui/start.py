"""Start screen `/` (DESIGN §4.6, modelled on JetBrains Welcome): a header with actions, recent projects with search on
the left, the actual state of the environment (tools, GitHub) and shortcuts on the right. Slow detections run in the
background and are cached briefly, so the screen draws at once."""
from __future__ import annotations

import json
import time
from datetime import datetime

from nicegui import Client, run, ui
from starlette.responses import RedirectResponse

from agenticworkspace import DISPLAY_NAME, events, launch, migrations, settings
from agenticworkspace.core import env as coreenv
from agenticworkspace.core import proc, tools
from agenticworkspace.github.account import Account
from agenticworkspace.github.gh import GhStatus
from agenticworkspace.i18n import t
from agenticworkspace.projects import service
from agenticworkspace.ui.components import clone_dialog, dialogs, theme, toast
from agenticworkspace.ui.components.branch_menu import truncated_tooltip
from agenticworkspace.ui.components.git_log import fmt_short
from agenticworkspace.ui.components.new_project_dialog import new_project_dialog
from agenticworkspace.ui.components.theme import avatar_color, initials

CACHE_S = 300.0
_cache: dict[str, tuple[int, float, object]] = {}      # key → (runner id, time, value)
SHORTCUTS = (("Ctrl+J", "start.shortcut.terminal"), ("Ctrl+Shift+B", "start.shortcut.branches"),   # (keys, label key)
             ("Ctrl+K", "start.shortcut.commit"), ("Ctrl+Shift+K", "start.shortcut.push"),
             ("Ctrl+T", "start.shortcut.pull"), ("Alt+9", "start.shortcut.git_window"),
             ("Ctrl+Alt+S", "start.shortcut.settings"))


def _cached(key: str, fn, *, force: bool = False):
    runner_id = id(proc.get_runner())
    hit = _cache.get(key)
    if not force and hit and hit[0] == runner_id and time.monotonic() - hit[1] < CACHE_S:
        return hit[2]
    value = fn()
    _cache[key] = (runner_id, time.monotonic(), value)
    return value


def _on_github_changed(status: GhStatus) -> None:
    """The GitHub panel read a fresh sign-in (e.g. after signing in or out): the start screen takes it over."""
    _cache["github"] = (id(proc.get_runner()), time.monotonic(), status)


def _on_setting(key: str) -> None:
    if not key.startswith("ui."):       # tool paths, a reset …: detection should run again
        _cache.clear()


def _tools(force: bool = False) -> list[tools.ToolInfo]:
    return _cached("tools", lambda: tools.detect(coreenv.WindowsEnv(), proc.get_runner()), force=force)


def _gh_status(force: bool = False) -> GhStatus:
    return _cached("github", lambda: Account(coreenv.WindowsEnv()).status(), force=force)


def register() -> None:
    events.subscribe("github.changed", _on_github_changed)       # register() runs once per app start
    events.subscribe("settings.changed", _on_setting)

    @ui.page("/")
    async def start(settings_dialog: str | None = None):
        if not settings.get("app.first_run_done"):
            return RedirectResponse("/tools")
        pending = launch.take_pending()         # folder from the command line: open it (once)
        if pending is not None:
            return RedirectResponse(dialogs.open_url(pending))
        _follow_open_requests(ui.context.client)
        with theme.frame("start") as open_settings:
            with ui.element("div").classes("aw-start"):
                _hero()
                with ui.element("div").classes("aw-start-grid"):
                    with ui.column().classes("aw-start-col gap-0"):
                        await _recent()
                    with ui.column().classes("aw-start-col aw-start-side gap-0"):
                        _environment()
                        _github()
                        _shortcuts()
        if settings_dialog:
            open_settings()
        if migrations.last_error:           # once per start: the next start tries the migration again
            migrations.last_error = None
            toast.notify(t("migration.failed"), type="warning", multi_line=True)


def _follow_open_requests(client: Client) -> None:
    """A second launch with a folder (launch.OPEN_REQUEST): the start screen in the window switches to that project."""
    def open_project(project_id: int, **_kw) -> None:
        if client.has_socket_connection and launch.claim(project_id):
            with client:
                ui.navigate.to(dialogs.open_url(project_id))

    client.on_delete(events.subscribe(launch.OPEN_REQUEST, open_project))


def _hero() -> None:
    with ui.element("div").classes("aw-start-hero"):
        with ui.element("div").classes("aw-start-logo").props("aria-hidden=true"):
            ui.html(theme.logo_svg())
        with ui.column().classes("gap-1 min-w-0"):
            ui.label(DISPLAY_NAME).classes("aw-h1").props('role="heading" aria-level="1"')
            ui.label(t("start.tagline")).classes("aw-note")
    with ui.row().classes("aw-page-actions aw-start-actions"):
        ui.button(t("start.open_project"), icon="folder_open", color=None, on_click=dialogs.open_project_dialog) \
            .classes("aw-btn aw-btn--lg aw-btn--pri").props("no-caps").mark("start-open")
        ui.button(t("start.new_project"), icon="add", color=None, on_click=new_project_dialog) \
            .classes("aw-btn aw-btn--lg").props("no-caps").mark("start-new")
        ui.button(t("start.clone"), icon="download", color=None,
                  on_click=lambda: clone_dialog.clone_dialog()) \
            .classes("aw-btn aw-btn--lg").props("no-caps").mark("start-clone")
        ui.button(t("start.connect_github"), icon="link", color=None, on_click=_github_dialog) \
            .classes("aw-btn aw-btn--lg aw-btn--ghost").props("flat no-caps").mark("start-github")


# --- recent projects ---------------------------------------------------------------------------------------------
async def _recent() -> None:
    card = ui.column().classes("aw-card aw-start-card aw-recent gap-0").mark("start-recent")
    if not settings.get("ui.show_recent"):
        with card:
            with ui.element("div").classes("aw-card-head"):
                ui.label(t("start.recent.title"))
            ui.label(t("start.recent.hidden")).classes("aw-note aw-start-pad")
        return
    state = {"query": "", "projects": []}

    with card:
        with ui.element("div").classes("aw-card-head"):
            ui.label(t("start.recent.title"))
            count = ui.label("").classes("aw-count")
            ui.element("div").classes("flex-1")
            search = ui.input(placeholder=t("start.recent.search"), on_change=lambda e: filter_(e.value or "")) \
                .props("dense outlined clearable").classes("aw-input aw-start-search").mark("start-search")
            theme.attrs(search, {"aria-label": t("start.recent.search_aria")})
            with search.add_slot("prepend"):
                ui.icon("search")
        body = ui.column().classes("aw-recent-list gap-0").props("role=list")

    def filter_(value: str) -> None:
        state["query"] = value.strip().lower()
        draw()

    def draw() -> None:
        projects = state["projects"]
        if len(projects) <= 1 and state["query"]:      # a hidden search must not keep filtering
            state["query"] = ""
            search.set_value("")
        q = state["query"]
        shown = [p for p in projects if not q or q in p.name.lower() or q in p.path.lower()]
        count.set_text(str(len(projects)))
        count.set_visibility(bool(projects))
        search.set_visibility(len(projects) > 1)
        body.clear()
        with body:
            if not projects:
                theme.empty("history", t("start.recent.empty"),
                            action=(t("start.open_project"), "folder_open", dialogs.open_project_dialog))
            elif not shown:
                theme.empty("search_off", t("start.recent.no_results", query=state["query"]))
            for p in shown:
                _project_row(p, remove)

    async def reload() -> None:
        state["projects"] = await run.io_bound(service.recent)
        draw()

    async def remove(pid: int) -> None:
        await run.io_bound(service.remove_from_recent, pid)
        await reload()

    await reload()


def _project_row(p, remove) -> None:
    when = fmt_short(int(p.last_opened.timestamp())) if isinstance(p.last_opened, datetime) else ""
    with ui.element("div").classes("aw-recent-row").props("role=listitem tabindex=0") \
            .mark(f"recent:{p.name}") as row:
        theme.attrs(row, {"aria-label": t("start.recent.open_aria", name=p.name)})
        ui.label(initials(p.name)).classes(f"aw-avatar aw-avatar--{avatar_color(p.name)}") \
            .props("aria-hidden=true")
        with ui.column().classes("aw-recent-text gap-0"):
            with ui.row().classes("no-wrap items-center gap-2 min-w-0"):
                ui.label(p.name).classes("aw-recent-name aw-name")
                if p.env_kind == "wsl":
                    theme.tag(f"WSL: {p.wsl_distro}" if p.wsl_distro else "WSL")
            # shortened at the end (the name is above); the full path in a tooltip, only when shortened
            truncated_tooltip(ui.label(p.path).classes("aw-path aw-recent-path"), p.path)
        ui.label(when).classes("aw-recent-when aw-num")
        with ui.button(icon="more_horiz", color=None).classes("aw-btn aw-btn--ghost aw-btn--sm aw-recent-more") \
                .props("flat aria-haspopup=menu").on("click.stop", lambda: None) as more:
            theme.attrs(more, {"aria-label": t("start.recent.actions_aria", name=p.name)})
            theme.menu_tip(t("start.recent.more"))
            with ui.menu().classes("aw-bm aw-bm-sub"):
                ui.menu_item(t("start.recent.open"), on_click=lambda p=p: dialogs.open_recent(p))
                ui.menu_item(t("start.recent.copy_path"), on_click=lambda p=p: _copy(p.path))
                ui.separator()
                ui.menu_item(t("start.recent.remove"), on_click=lambda pid=p.id: remove(pid)) \
                    .mark(f"remove:{p.name}").tooltip(t("start.recent.remove_tooltip"))
    row.on("click", lambda _e, p=p: dialogs.open_recent(p))
    row.on("keydown.enter.self", lambda _e, p=p: dialogs.open_recent(p))      # not on Enter on the ⋯ button


async def _copy(text: str) -> None:
    try:
        ok = await ui.run_javascript(
            f"navigator.clipboard.writeText({json.dumps(text)}).then(() => true, () => false)")
    except TimeoutError:
        ok = False
    if ok:
        toast.notify(t("start.copied"), type="positive")
    else:
        toast.notify(t("start.copy_failed"), type="warning")


# --- right column: environment, GitHub, shortcuts --------------------------------------------------------------
def _environment() -> None:
    with ui.column().classes("aw-card aw-start-card gap-0").mark("start-env"):
        with ui.element("div").classes("aw-card-head"):
            ui.label(t("start.env.title"))
            ui.label("Windows").classes("aw-note")
            ui.element("div").classes("flex-1")
            refresh = ui.button(icon="refresh", color=None).classes("aw-btn aw-btn--ghost aw-btn--icon") \
                .props("flat").tooltip(t("start.refresh"))
            theme.attrs(refresh, {"aria-label": t("start.env.refresh_aria")})
        body = ui.column().classes("aw-start-list gap-0").props('aria-live="polite"')
        with ui.element("div").classes("aw-start-foot"):
            ui.link(t("start.env.overview"), "/tools").classes("aw-link")

    def skeleton() -> None:
        body.clear()
        with body:
            for _ in range(4):
                ui.element("div").classes("aw-skel aw-start-skel")

    async def load(force: bool = False) -> None:
        skeleton()
        try:
            found = await run.io_bound(_tools, force)
        except Exception as exc:  # noqa: BLE001 — the card must not hang on the skeleton
            body.clear()
            with body, ui.element("div").classes("aw-start-pad"):
                _failed(t("start.env.failed", error=exc),
                        "start-env-error")
            return
        body.clear()
        with body:
            for tool in found:
                with ui.row().classes("aw-start-tool no-wrap").mark(f"tool:{tool.id}"):
                    if tool.found:
                        ui.icon("check_circle").classes("aw-ok-ic")
                    else:
                        ui.icon("remove_circle_outline" if tool.optional else "error_outline") \
                            .classes("aw-mute" if tool.optional else "aw-warn-ic")
                    ui.label(tool.name).classes("aw-name flex-1")
                    text = (tool.version or t("start.env.available")) if tool.found else \
                        t("start.env.not_installed" if tool.optional else "start.env.not_found")
                    label = ui.label(text).classes("aw-start-ver aw-name" + (" aw-mono" if tool.version else ""))
                    if tool.problem and not tool.found:
                        theme.attrs(label, {"title": tool.problem + (f" {tool.hint}" if tool.hint else "")})

    refresh.on("click", lambda: load(True))
    skeleton()
    ui.timer(0.05, load, once=True)


def _github() -> None:
    with ui.column().classes("aw-card aw-start-card gap-0").mark("start-github-card"):
        with ui.element("div").classes("aw-card-head"):
            ui.label("GitHub")
            ui.element("div").classes("flex-1")
            refresh = ui.button(icon="refresh", color=None).classes("aw-btn aw-btn--ghost aw-btn--icon") \
                .props("flat").tooltip(t("start.refresh")).mark("start-github-refresh")
            theme.attrs(refresh, {"aria-label": t("start.github.refresh_aria")})
        body = ui.column().classes("aw-start-pad gap-2").props('aria-live="polite"')

    def skeleton() -> None:
        body.clear()
        with body:
            ui.element("div").classes("aw-skel aw-start-skel")

    async def load(force: bool = False) -> None:
        skeleton()
        try:
            st = await run.io_bound(_gh_status, force)
        except Exception as exc:  # noqa: BLE001 — the card must not hang on the skeleton
            body.clear()
            with body:
                _failed(t("start.github.failed", error=exc),
                        "start-github-error")
            return
        body.clear()
        with body:
            with ui.row().classes("no-wrap items-center gap-2 min-w-0"):
                if st.logged_in:
                    ui.icon("check_circle").classes("aw-ok-ic")
                    text = t("start.github.connected_as", user=st.user) if st.user else t("start.github.connected")
                    ui.label(text).classes("aw-name").mark("start-github-state")
                else:
                    ui.icon("link_off").classes("aw-mute")
                    ui.label(t("start.github.not_connected")).classes("aw-name").mark("start-github-state")
            if not st.logged_in:
                ui.label(t("start.github.optional")).classes("aw-note")

    refresh.on("click", lambda: load(True))
    skeleton()
    ui.timer(0.05, load, once=True)


def _failed(text: str, mark: str) -> None:
    """Error state of a card (detection raised): text + ⟳ in the card header to retry."""
    with ui.row().classes("no-wrap items-start gap-2 min-w-0").props("role=alert"):
        ui.icon("error_outline").classes("aw-warn-ic")
        ui.label(text).classes("aw-note").mark(mark)


def _shortcuts() -> None:
    with ui.column().classes("aw-card aw-start-card gap-0").mark("start-shortcuts"):
        with ui.element("div").classes("aw-card-head"):
            ui.label(t("start.shortcuts.title"))
        with ui.element("div").classes("aw-start-keys"):
            for keys, label_key in SHORTCUTS:
                ui.label(t(label_key)).classes("aw-name")
                with ui.row().classes("aw-start-kbd no-wrap"):
                    for part in keys.split("+"):
                        ui.label(part).classes("aw-kbd")


async def _github_dialog() -> None:
    """Connection state; signing in happens in the GitHub panel of an open project (browser, token or the gh tool)."""
    status = await run.io_bound(_gh_status, True)
    dialog, card = dialogs.dialog_card(t("start.connect_github"))
    with dialog, card:
        if status.logged_in:
            user = status.user or t("start.github.unknown_user")
            ui.label(t("start.github.dialog_connected", user=user)).mark("start-github-state")
        else:
            ui.label(status.problem or t("start.github.dialog_not_connected")).classes("aw-note") \
                .mark("start-github-state")
        ui.label(t("start.github.dialog_help")).classes("aw-note")
        with ui.row().classes("aw-dialog-actions"):
            ui.button(t("common.close"), color=None, on_click=dialog.close).classes("aw-btn").props("no-caps")
    dialog.open()
