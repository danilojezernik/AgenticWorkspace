"""The left "GitHub" panel (modelled on the Git panel): the account row (avatar, name, ⟳, ⋯ menu), the access state as
two rows (API · Git push/pull — success only when both are checked), the repository list with search (the open
project's repository on top), cloning and opening in the browser. Sign-in: in the browser (OAuth "device flow" if a
Client ID is set), with a token or — optionally — with the gh tool in a real terminal. `account.Account` keeps the
token (the system credential store); the panel writes it nowhere. All GitHub and gh tool calls go through
`run.io_bound`."""
from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime

from nicegui import background_tasks, run, ui

from agenticworkspace import events, settings
from agenticworkspace.core.env import Environment
from agenticworkspace.github import access as ghaccess
from agenticworkspace.github import oauth
from agenticworkspace.github.account import NOT_CONNECTED, Account
from agenticworkspace.github.gh import GhError, GhStatus, Repo, filter_repos
from agenticworkspace.github.token_store import TokenStoreError
from agenticworkspace.i18n import t
from agenticworkspace.terminal.agents import Launch
from agenticworkspace.ui.components import browser, clone_dialog, dialogs, git_dialogs, theme, toast
from agenticworkspace.ui.components.git_log import fmt_date, fmt_short
from agenticworkspace.ui.components.git_panel import short_url

MAX_SHOWN = 200
NEW_TOKEN_URL = "https://github.com/settings/tokens/new?scopes=repo&description=Agentic%20Workspace"  # noqa: S105


def repo_time(iso: str) -> int:
    """`2026-11-20T10:00:00Z` → Unix time (0 if missing or unreadable)."""
    if not iso:
        return 0
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


async def _open_verify(url: str) -> None:
    """The browser opens only a GitHub URL (the confirmation URL comes from the server's response)."""
    if oauth.verify_ok(url):
        await browser.open_url(url)


def split_name(full: str) -> tuple[str, str]:
    """`owner/name` → (`owner`, `name`); without an owner (`name`) → (`""`, `name`)."""
    owner, sep, name = full.partition("/")
    return (owner, name) if sep else ("", full)


def project_first(repos: list[Repo], project_urls: set[str]) -> list[Repo]:
    """The open project's repositories (matching the remotes) on top; otherwise GitHub's order (last push)."""
    if not project_urls:
        return repos
    return sorted(repos, key=lambda r: short_url(r.web_url).lower() not in project_urls)


class GitHubPanel:
    def __init__(self, env: Environment, start_terminal: Callable[[Launch, str], None]) -> None:
        self.account = Account(env)
        self.env = env
        self.start_terminal = start_terminal
        self.status: GhStatus | None = None
        self.repos: list[Repo] = []
        self.repo_error: str | None = None
        self.selected: Repo | None = None
        self.access: ghaccess.Access | None = None
        self.access_repo: str | None = None     # the repository Git access was checked on
        self.checking = False
        self.loading = False
        self._again = False                     # a new request came during loading (sign-in, sign-out): repeat
        self.query = ""
        self.project_urls: set[str] = set()
        self.body = ui.column().classes("w-full gap-0 aw-gh")
        self.access_box: ui.column | None = None
        self.list_box: ui.column | None = None
        self.rows: dict[str, ui.element] = {}

    # --- data ---
    async def refresh(self) -> None:
        if self.loading:
            self._again = True          # the state may have changed after loading started: load once more
            return
        self.loading = True
        try:
            while True:
                self._again = False
                await self._load()
                if not self._again:
                    break
        finally:
            self.loading = False
        self.render()

    async def _load(self) -> None:
        try:
            self.status = await run.io_bound(self.account.status)
        except Exception as exc:  # noqa: BLE001 — the panel must not hang on the skeleton
            self.status = GhStatus(True, False, None, problem=t("start.github.failed", error=exc))
        else:
            events.publish("github.changed", status=self.status)      # the start screen takes over the sign-in
        self.repos, self.repo_error = [], None
        if self.status is not None and self.status.logged_in:
            try:
                self.repos = await run.io_bound(self.account.list_repos)
            except GhError as exc:
                self.repo_error = str(exc)
        self.access, self.access_repo = None, None
        if self.selected and all(r.name != self.selected.name for r in self.repos):
            self.selected = None

    async def check_access(self) -> None:
        if self.status is None or self.checking:
            return
        self.checking = True
        self._fill_access()
        repo = self.selected
        url = repo.clone_url(str(settings.get("github.clone_protocol"))) if repo else None
        try:
            access = await run.io_bound(ghaccess.check, self.env, self.status, url)
        except Exception as exc:  # noqa: BLE001 — show, do not swallow
            toast.notify(t("github.panel.access_failed", error=exc), type="negative", multi_line=True)
            access = None
        finally:
            self.checking = False
        if access is not None:
            now = self.selected.name if self.selected else None
            if repo is not None and now != repo.name:       # another row was selected during the check
                access = ghaccess.Access(access.api, None, access.api_note, "")
            self.access, self.access_repo = access, (repo.name if access.git is not None and repo else None)
        self._fill_access()

    def set_remotes(self, remotes: dict[str, str]) -> None:
        """Remotes of the open project: its repository shows on top of the list with a "This project" badge."""
        urls = {short_url(u).lower() for u in remotes.values() if u}
        if urls != self.project_urls:
            self.project_urls = urls
            self._fill_list()

    # --- actions (started only by the user) ---
    def login(self) -> None:
        """Sign-in with the gh tool (optional path) in a real terminal."""
        try:
            launch = self.account.gh.login_launch(str(settings.get("github.clone_protocol")))
        except GhError as exc:
            toast.notify(str(exc), type="warning", multi_line=True)
            return
        self.start_terminal(launch, t("github.panel.login_tab"))
        toast.notify(t("github.panel.login_hint"), type="info")

    async def _signed_in(self, login: str) -> None:
        toast.notify(t("github.panel.signed_in", login=login), type="positive")
        await self.refresh()

    async def login_token(self) -> None:
        """The token entry window: the token is first checked with GitHub and only then stored in the credential
        store."""
        dialog, card = dialogs.dialog_card(t("github.panel.sign_in_token"))
        busy = {"on": False}
        with dialog, card:
            ui.label(t("github.panel.token_intro")).classes("aw-note")
            ui.button(t("github.panel.token_create"), icon="open_in_new", color=None,
                      on_click=lambda: browser.open_url(NEW_TOKEN_URL)) \
                .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps").mark("github-token-create")
            field = ui.input(t("github.panel.token_label"), password=True) \
                .props("outlined dense autofocus autocomplete=off spellcheck=false").classes("w-full aw-input--mono") \
                .mark("github-token")
            err = ui.label().classes("aw-error-text").props("role=alert").mark("github-token-error")
            ok = dialogs.dialog_buttons(dialog, t("github.panel.sign_in"), "github-token-confirm")

            async def submit() -> None:
                if busy["on"]:
                    return
                token = (field.value or "").strip()
                if not token:
                    err.set_text(t("github.panel.token_empty"))
                    return
                busy["on"] = True
                buttons = [b for b in dialog.descendants() if isinstance(b, ui.button)]
                for b in buttons:
                    b.disable()
                dialog.props(add="persistent")
                try:
                    login = await run.io_bound(self.account.sign_in, token)
                except (GhError, TokenStoreError) as exc:
                    err.set_text(str(exc))
                    return
                except Exception as exc:  # noqa: BLE001 — the window must not stay without a message (error name, no content)
                    err.set_text(t("github.panel.token_failed", kind=type(exc).__name__))
                    return
                finally:
                    busy["on"] = False
                    dialog.props(remove="persistent")
                    for b in buttons:
                        b.enable()
                field.value = ""              # the token should not stay in the field of a closed window
                dialog.submit(login)

            ok.on_click(submit)
            field.on("keydown.enter", submit)
        login = await dialog
        field.value = ""
        if login:
            await self._signed_in(str(login))

    async def login_oauth(self) -> None:
        """Browser sign-in: the app shows a code, the user confirms it on github.com, the app waits for the token.
        Closing the window or "Cancel" stops the wait."""
        cid = oauth.client_id()
        if not cid:
            toast.notify(t("github.oauth.no_client"), type="warning")
            return
        try:
            code = await run.io_bound(oauth.start, cid)
        except oauth.OAuthError as exc:
            toast.notify(str(exc), type="negative", multi_line=True)
            return
        if code is None:                      # the app is closing
            return
        cancel = threading.Event()
        dialog, card = dialogs.dialog_card(t("github.panel.sign_in_github"))
        with dialog, card:
            ui.label(t("github.panel.oauth_intro")).classes("aw-note")
            shown = ui.label(code.user_code).classes("aw-ghcode aw-mono").mark("github-code")
            theme.attrs(shown, {"aria-label": t("github.panel.code_aria", code=" ".join(code.user_code))})
            with ui.row().classes("aw-ghcode-acts"):
                def copy() -> None:
                    ui.clipboard.write(code.user_code)
                    toast.notify(t("github.panel.code_copied"), type="info")
                ui.button(t("github.panel.code_copy"), icon="content_copy", color=None, on_click=copy) \
                    .classes("aw-btn aw-btn--sm").props("no-caps").mark("github-code-copy")
                ui.button(t("github.panel.open_github"), icon="open_in_new", color=None,
                          on_click=lambda: _open_verify(code.verification_uri)) \
                    .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps").mark("github-code-open")
            with ui.row().classes("aw-gcur-line items-center").props('aria-live="polite"') as waiting:
                ui.spinner(size="14px")
                ui.label(t("github.panel.waiting"))
            err = ui.label().classes("aw-error-text").props("role=alert").mark("github-oauth-error")
            dialogs.dialog_buttons(dialog, None, "")
        dialog.on("hide", cancel.set)
        client = ui.context.client
        client.on_disconnect(cancel.set)      # page closed/refreshed: the wait ends, the token is not stored silently
        client.on_delete(cancel.set)

        async def wait() -> None:
            try:
                token = await run.io_bound(oauth.poll, cid, code, cancel)
                if not token or cancel.is_set():
                    return
                login = await run.io_bound(self.account.sign_in, token)
            except oauth.OAuthError as exc:
                if exc.kind == "cancelled":
                    if dialog.is_deleted or not dialog.value:     # window closed or page gone: nobody to tell
                        return
                    problem = t("github.panel.oauth_interrupted")
                else:
                    problem = str(exc)
            except (GhError, TokenStoreError) as exc:
                problem = str(exc)
            except Exception as exc:  # noqa: BLE001 — the spinner must not stay forever (error name, no content)
                problem = t("github.panel.oauth_failed", kind=type(exc).__name__)
            else:
                if cancel.is_set():           # the window was closed while storing: the token is stored, show it
                    await self.refresh()
                else:
                    dialog.submit(login)
                return
            waiting.set_visibility(False)
            err.set_text(problem)

        dialog.open()
        background_tasks.create(wait(), name="github-oauth")
        await _open_verify(code.verification_uri)
        login = await dialog
        cancel.set()
        if login:
            await self._signed_in(str(login))

    async def logout(self) -> None:
        if self.status is not None and self.status.source == "token":
            await self._forget_token()
            return
        ok = await git_dialogs.confirm(t("github.panel.sign_out_title"), t("github.panel.sign_out_gh"),
                                       t("github.panel.sign_out"))
        if not ok:
            return
        try:
            launch = self.account.gh.logout_launch()
        except GhError as exc:
            toast.notify(str(exc), type="warning", multi_line=True)
            return
        self.start_terminal(launch, t("github.panel.logout_tab"))

    async def _forget_token(self) -> None:
        ok = await git_dialogs.confirm(t("github.panel.sign_out_title"), t("github.panel.sign_out_token"),
                                       t("github.panel.sign_out"))
        if not ok:
            return
        try:
            await run.io_bound(self.account.sign_out)
        except TokenStoreError as exc:
            toast.notify(str(exc), type="negative", multi_line=True)
            return
        await self.refresh()

    def clone(self, repo: Repo) -> None:
        clone_dialog.clone_dialog(repo.clone_url(str(settings.get("github.clone_protocol"))))

    @staticmethod
    async def open_browser(repo: Repo) -> None:
        if repo.web_url.startswith("https://"):
            await browser.open_url(repo.web_url)

    def select(self, repo: Repo) -> None:
        """Selection without rebuilding the list (focus and scrollbar stay); Git's access state is "not checked" from
        now on, because it applies to another repository."""
        if self.selected is not None and self.selected.name == repo.name:
            return
        old = self.rows.get(self.selected.name) if self.selected else None
        if old is not None:
            old.classes(remove="aw-row--on")
            theme.attrs(old, {"aria-current": "false"})
        self.selected = repo
        new = self.rows.get(repo.name)
        if new is not None:
            new.classes(add="aw-row--on")
            theme.attrs(new, {"aria-current": "true"})
        if self.access is not None and self.access.git is not None:
            self.access = ghaccess.Access(self.access.api, None, self.access.api_note, "")
            self.access_repo = None
        self._fill_access()

    # --- display ---
    def render(self) -> None:
        self.body.clear()
        self.access_box = self.list_box = None
        self.rows = {}
        with self.body:
            st = self.status
            if st is None:
                self._skeleton()
            elif not st.logged_in:
                self._logged_out(st)
            else:
                self._account(st)
                self.access_box = ui.column().classes("aw-ghacc gap-0").props('aria-live="polite"') \
                    .mark("github-access")
                self._fill_access()
                self._repos_block()

    @staticmethod
    def _skeleton() -> None:
        box = ui.column().classes("aw-ghskel gap-2").props('aria-busy="true"')
        theme.attrs(box, {"aria-label": t("github.panel.loading")})
        with box:
            with ui.row().classes("no-wrap items-center gap-3 w-full"):
                ui.element("div").classes("aw-skel aw-ghskel-av")
                ui.element("div").classes("aw-skel aw-ghskel-line")
            for _ in range(3):
                ui.element("div").classes("aw-skel aw-ghskel-row")

    def _refresh_button(self) -> None:
        btn = ui.button(icon="refresh", color=None, on_click=self.refresh) \
            .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat") \
            .tooltip(t("github.panel.refresh")).mark("github-refresh")
        theme.attrs(btn, {"aria-label": t("github.panel.refresh_aria")})

    @staticmethod
    def _clone_url_button() -> None:
        ui.button(t("github.panel.clone_url"), icon="download", color=None,
                  on_click=lambda: clone_dialog.clone_dialog()) \
            .classes("aw-btn aw-btn--sm").props("no-caps").mark("github-clone-url")

    def _logged_out(self, st: GhStatus) -> None:
        """Sign-in options in order: browser (only with a Client ID set) · token · gh tool (only if installed). The main
        button is the first available one. A stored token GitHub rejected (`st.rejected`) must be replaced or removed,
        so gh sign-in is not offered here. On a transient error (no network, 5xx) the token may be valid: only the error
        and ⟳ are shown, removal is not offered."""
        stale = st.rejected
        browser = bool(oauth.client_id())
        with ui.column().classes("aw-ghout"):
            ui.icon("account_circle").classes("aw-ghout-ic")
            ui.label(st.problem or t(NOT_CONNECTED)).classes("aw-ghout-title").mark("github-disconnected")
            ui.label(t("github.panel.why_sign_in")).classes("aw-note")
            with ui.row().classes("aw-ghout-acts"):
                if browser:
                    ui.button(t("github.panel.sign_in_github"), icon="login", color=None, on_click=self.login_oauth) \
                        .classes("aw-btn aw-btn--pri aw-btn--sm").props("no-caps").mark("github-sign-in-oauth")
                ui.button(t("github.panel.sign_in_token"), icon="key", color=None, on_click=self.login_token) \
                    .classes("aw-btn aw-btn--sm" + ("" if browser else " aw-btn--pri")).props("no-caps") \
                    .mark("github-sign-in-token")
                if st.installed and not stale:
                    ui.button(t("github.panel.sign_in_gh"), icon="terminal", color=None, on_click=self.login) \
                        .classes("aw-btn aw-btn--sm").props("no-caps").mark("github-sign-in")
            with ui.row().classes("aw-ghout-acts"):
                if stale:
                    ui.button(t("github.panel.token_forget"), icon="delete_outline", color=None,
                              on_click=self._forget_token) \
                        .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps").mark("github-forget")
                self._clone_url_button()
                self._refresh_button()
            ui.label(t("github.panel.no_sign_in_needed")).classes("aw-note aw-ghout-foot")

    def _account(self, st: GhStatus) -> None:
        user = st.user or t("start.github.unknown_user")
        with ui.row().classes("aw-ghacct no-wrap"):
            ui.label(theme.initials(st.user or "?")) \
                .classes(f"aw-avatar aw-avatar--sm aw-avatar--{theme.avatar_color(user)}").props("aria-hidden=true")
            with ui.column().classes("gap-0 min-w-0 flex-1"):
                name = ui.label(user).classes("aw-ghacct-name aw-name").mark("github-user")
                theme.attrs(name, {"title": t("start.github.dialog_connected", user=user)})
                ui.label(st.host).classes("aw-ghacct-host aw-name")
            self._refresh_button()
            more = ui.button(icon="more_horiz", color=None).classes("aw-btn aw-btn--ghost aw-btn--icon") \
                .props("flat aria-haspopup=menu").mark("github-menu")
            theme.attrs(more, {"aria-label": t("github.panel.account_menu")})
            with more:
                theme.menu_tip(t("chrome.more"))
                with ui.menu().classes("aw-bm aw-bm-sub"):
                    ui.menu_item(t("github.panel.check_access"), on_click=self.check_access).mark("github-menu-check")
                    ui.menu_item(t("github.panel.clone_url_more"), on_click=lambda: clone_dialog.clone_dialog())
                    ui.separator()
                    ui.menu_item(t("github.panel.sign_out_more"), on_click=self.logout).mark("github-sign-out")

    def _fill_access(self) -> None:
        box = self.access_box
        if box is None:
            return
        box.clear()
        a = self.access
        with box:
            self._access_line("API", a.api if a else None, a.api_note if a else "", t("github.panel.api_tip"))
            git_note = a.git_note if a else ""
            if a is not None and a.git is not None and self.access_repo:
                git_note = git_note or split_name(self.access_repo)[1]
            self._access_line("Git", a.git if a else None, git_note, t("github.panel.git_tip"))
            if self.checking:
                with ui.row().classes("aw-gcur-line aw-ghacc-act items-center"):
                    ui.spinner(size="14px")
                    ui.label(t("github.panel.checking"))
            elif a is None or not a.ok:
                with ui.row().classes("aw-ghacc-act"):
                    text = (t("github.panel.check_access_to", name=split_name(self.selected.name)[1])
                            if self.selected else t("github.panel.check_access"))
                    btn = ui.button(text, icon="verified_user", color=None,
                                    on_click=self.check_access) \
                        .classes("aw-btn aw-btn--ghost aw-btn--sm").props("flat no-caps").mark("github-check")
                    theme.attrs(btn, {"title": t("github.panel.check_tip")})

    @staticmethod
    def _access_line(key: str, value: bool | None, note: str, tip: str) -> None:
        if value is None:
            icon, cls, text = "radio_button_unchecked", "aw-mute", t("github.access.unchecked")
        elif value:
            icon, cls, text = "check_circle", "aw-ok-ic", t("github.access.works")
        else:
            icon, cls, text = "error_outline", "aw-warn-ic", t("github.access.fails")
        full = f"{text} · {note}" if note else text
        with ui.row().classes("aw-gcur-line items-center"):
            ui.icon(icon).classes(cls)
            ui.label(key).classes("aw-gcur-key aw-ghacc-key")
            label = ui.label(full).classes("aw-name" + (" aw-gcur-val" if value is not None else ""))
            theme.attrs(label, {"title": f"{tip}\n{key}: {full}"})

    def _repos_block(self) -> None:
        with ui.row().classes("aw-gsec"):
            ui.label(t("github.panel.repos")).classes("aw-name")
            ui.label(str(len(self.repos))).classes("aw-count").mark("github-count")
            ui.element("div").classes("flex-1")
            clone = ui.button(icon="download", color=None, on_click=lambda: clone_dialog.clone_dialog()) \
                .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat") \
                .tooltip(t("github.panel.clone_url_more")).mark("github-clone-url")
            theme.attrs(clone, {"aria-label": t("github.panel.clone_url")})
        if len(self.repos) > 1:
            search = ui.input(placeholder=t("github.panel.search"), value=self.query) \
                .props("outlined dense clearable").classes("aw-field aw-ghsearch").mark("github-search")
            theme.attrs(search, {"aria-label": t("github.panel.search")})
            search.on_value_change(lambda e: self._set_query(e.value or ""))
        else:
            self.query = ""         # without a visible search no invisible filter may stay
        self.list_box = theme.attrs(ui.column().classes("aw-ghlist gap-0").props("role=list"),
                                    {"aria-label": t("github.panel.repos")})
        self._fill_list()

    def _set_query(self, value: str) -> None:
        self.query = value
        self._fill_list()

    def _fill_list(self) -> None:
        if self.list_box is None:
            return
        self.list_box.clear()
        self.rows = {}
        with self.list_box:
            if self.repo_error:
                with ui.element("div").classes("aw-banner aw-banner--warn aw-ghbanner").props("role=alert"):
                    ui.icon("warning_amber").classes("aw-warn-ic")
                    ui.label(self.repo_error).classes("flex-1 min-w-0")
                return
            shown = project_first(filter_repos(self.repos, self.query), self.project_urls)
            if not shown:
                theme.empty("search_off", t("github.panel.no_match") if self.repos else t("github.panel.no_repos"))
                return
            for repo in shown[:MAX_SHOWN]:
                self._repo_row(repo)
            if len(shown) > MAX_SHOWN:
                ui.label(t("github.panel.shown_first", shown=MAX_SHOWN, total=len(shown))) \
                    .classes("aw-note aw-ghpad")

    def _repo_row(self, repo: Repo) -> None:
        owner, name = split_name(repo.name)
        mine = self.status is not None and bool(self.status.user) and owner.lower() == self.status.user.lower()
        here = short_url(repo.web_url).lower() in self.project_urls
        on = self.selected is not None and self.selected.name == repo.name
        ts = repo_time(repo.updated)
        with ui.element("div").classes("aw-ghrepo" + (" aw-row--on" if on else "")) \
                .props("role=listitem tabindex=0").mark(f"repo:{repo.name}") as row:
            kind = t("github.panel.private") if repo.private else t("github.panel.public")
            tip = f"{repo.name} ({kind})" + (f"\n{repo.description}" if repo.description else "")
            theme.attrs(row, {"title": tip, "aria-label": t("github.panel.repo_aria", name=repo.name, kind=kind),
                              "aria-current": "true" if on else "false"})
            ui.icon("lock" if repo.private else "public").classes("aw-ghrepo-ic")
            with ui.column().classes("aw-ghrepo-text gap-0"):
                with ui.row().classes("aw-ghrepo-top no-wrap"):
                    if owner and not mine:
                        ui.label(owner + "/").classes("aw-ghrepo-owner")
                    ui.label(name).classes("aw-ghrepo-name aw-name")
                    if here:
                        theme.tag(t("github.panel.this_project"), "done").classes("aw-ghrepo-here") \
                            .mark("github-this-project")
                if repo.description:
                    ui.label(repo.description).classes("aw-ghrepo-desc aw-name")
            with ui.element("div").classes("aw-ghrepo-end"):
                when = ui.label(fmt_short(ts) if ts else "").classes("aw-ghrepo-when aw-num")
                if ts:
                    pushed = datetime.fromtimestamp(ts)
                    theme.attrs(when, {"title": t("github.panel.last_push", when=f"{fmt_date(pushed)} {pushed:%H:%M}")})
                with ui.row().classes("aw-ghrepo-acts no-wrap"):
                    clone = ui.button(icon="download", color=None, on_click=lambda _e, r=repo: self.clone(r)) \
                        .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat") \
                        .on("click.stop", lambda: None).tooltip(t("github.panel.clone_more")).mark(f"clone:{repo.name}")
                    theme.attrs(clone, {"aria-label": t("github.panel.clone_aria", name=repo.name)})
                    web = ui.button(icon="open_in_new", color=None, on_click=lambda _e, r=repo: self.open_browser(r)) \
                        .classes("aw-btn aw-btn--ghost aw-btn--icon").props("flat") \
                        .on("click.stop", lambda: None).tooltip(t("github.panel.open_browser")) \
                        .mark(f"web:{repo.name}")
                    theme.attrs(web, {"aria-label": t("github.panel.open_browser_aria", name=repo.name)})
        row.on("click", lambda _e, r=repo: self.select(r))
        row.on("keydown.enter.self", lambda _e, r=repo: self.select(r))
        self.rows[repo.name] = row
