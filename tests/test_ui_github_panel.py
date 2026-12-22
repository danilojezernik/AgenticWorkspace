"""GitHub panel (DESIGN §4.1): account row, API · Git access as two rows, repositories without overflow, the open
project's repository on top, selection without rebuilding the list."""
import asyncio
import threading
import webbrowser
from datetime import datetime

from nicegui import ui
from nicegui.testing import User

from agenticworkspace import settings
from agenticworkspace.core.env import WindowsEnv
from agenticworkspace.github import access as ghaccess
from agenticworkspace.github import http, oauth, token_store
from agenticworkspace.github.account import Account
from agenticworkspace.github.gh import GhClient, Repo
from agenticworkspace.ui.components import theme
from agenticworkspace.ui.components.github_panel import GitHubPanel, project_first, repo_time, split_name
from conftest import wait_until
from test_github import FakeGh, _repo, cli_env  # noqa: F401 (pytest finds the fixture by name)
from test_github_login import CID, TOKEN, _github, _json


def _r(name: str, url: str | None = None) -> Repo:
    web = url or f"https://github.com/{name}"
    return Repo(name, "", False, web + ".git", f"git@github.com:{name}.git", web)


def test_helpers() -> None:
    assert repo_time("2026-11-20T10:00:00Z") == int(datetime.fromisoformat("2026-11-20T10:00:00+00:00").timestamp())
    assert repo_time("") == 0 and repo_time("ni datum") == 0
    assert split_name("ana/alfa") == ("ana", "alfa") and split_name("alfa") == ("", "alfa")
    repos = [_r("ana/a"), _r("ana/b"), _r("org/c")]
    assert [r.name for r in project_first(repos, {"github.com/org/c"})] == ["org/c", "ana/a", "ana/b"]
    assert project_first(repos, set()) is repos


def test_account_tile() -> None:
    assert theme.initials("agent-api") == "AA" and theme.initials("trgovina") == "TR" and theme.initials("") == "?"
    assert theme.avatar_color("ana") == theme.avatar_color("ana") and 0 <= theme.avatar_color("x") < 8


async def _panel(user: User, runner: FakeGh) -> GitHubPanel:
    panels: list[GitHubPanel] = []

    @ui.page("/_test_github_panel")
    def page() -> None:
        panel = GitHubPanel(WindowsEnv(), lambda launch, title: None)
        panel.account = Account(WindowsEnv(), runner)
        panel.render()
        panels.append(panel)

    await user.open("/_test_github_panel")
    await panels[0].refresh()
    return panels[0]


async def test_signed_in_account_access_and_list(user: User, cli_env) -> None:  # noqa: F811
    runner = FakeGh(repos=[_repo("ana/alfa", "prvi") | {"pushed_at": "2026-11-20T10:00:00Z"},
                            _repo("org/beta", "drugi", True)])
    panel = await _panel(user, runner)
    await user.should_see(marker="github-user")
    await user.should_see("ana")
    await user.should_see("ni preverjeno")                               # API and Git not checked yet
    await user.should_see(marker="github-check")
    await user.should_see(marker="repo:ana/alfa")
    await user.should_see(marker="repo:org/beta")
    await user.should_see("org/")                                       # a foreign owner is shown muted
    assert panel.repos[0].updated == "2026-11-20T10:00:00Z"
    await user.should_see(marker="github-search")


async def test_project_repository_on_top_with_badge(user: User, cli_env) -> None:  # noqa: F811
    panel = await _panel(user, FakeGh(repos=[_repo("ana/alfa"), _repo("org/beta")]))
    panel.set_remotes({"origin": "git@github.com:org/beta.git"})
    await user.should_see(marker="github-this-project")
    order = [m for el in panel.list_box.descendants() for m in el._markers if m.startswith("repo:")]
    assert order == ["repo:org/beta", "repo:ana/alfa"]


async def test_selection_does_not_rebuild_list_and_resets_git(user: User, cli_env) -> None:  # noqa: F811
    panel = await _panel(user, FakeGh(repos=[_repo("ana/alfa"), _repo("ana/beta")]))
    row = panel.rows["ana/alfa"]
    panel.access = ghaccess.Access(True, True, "uporabnik ana", "")
    panel.access_repo = "ana/beta"
    user.find(marker="repo:ana/alfa").click()
    await wait_until(lambda: panel.selected is not None and panel.selected.name == "ana/alfa")
    assert panel.rows["ana/alfa"] is row and "aw-row--on" in row.classes
    assert panel.access.api is True and panel.access.git is None       # Git applies to another repository
    user.find(marker="repo:ana/beta").click()
    await wait_until(lambda: "aw-row--on" in panel.rows["ana/beta"].classes)
    assert "aw-row--on" not in row.classes


async def test_signed_out_shows_sign_in_and_clone_by_url(user: User, cli_env) -> None:  # noqa: F811
    await _panel(user, FakeGh(logged_in=False))
    await user.should_see(marker="github-disconnected")
    await user.should_see(marker="github-sign-in")
    await user.should_see(marker="github-sign-in-token")
    await user.should_see(marker="github-clone-url")
    await user.should_not_see(marker="github-user")
    await user.should_not_see(marker="github-sign-in-oauth")              # no browser sign-in without a Client ID
    await user.should_not_see(marker="github-forget")


async def test_without_gh_tool_token_sign_in_remains(user: User, monkeypatch) -> None:
    """The gh tool is optional: without it there is no warning, only token sign-in and clone by URL."""
    monkeypatch.setattr(WindowsEnv, "which", lambda self, name, runner: None)
    await _panel(user, FakeGh())
    await user.should_see(marker="github-disconnected")
    await user.should_see(marker="github-sign-in-token")
    await user.should_see(marker="github-clone-url")
    await user.should_not_see(marker="github-sign-in")
    await user.should_not_see(marker="github-sign-in-oauth")


async def test_client_id_shows_browser_sign_in(user: User, cli_env) -> None:  # noqa: F811
    settings.set("github.oauth_client_id", CID)
    await _panel(user, FakeGh(logged_in=False))
    await user.should_see(marker="github-sign-in-oauth")
    await user.should_see(marker="github-sign-in-token")


async def test_no_browser_notice_with_url(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    """`webbrowser.open` returns False: the panel does not go silent, a notice gives the URL to open by hand."""
    from agenticworkspace.ui.components.github_panel import NEW_TOKEN_URL
    attempts: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **kw: attempts.append(url) or False)
    await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-token").click()
    await user.should_see(marker="github-token-create")
    user.find(marker="github-token-create").click()
    await user.should_see(marker="toast-action", retries=40)
    o = next(iter(user.find(marker="toast-action").elements)).props["options"]
    assert attempts == [NEW_TOKEN_URL] and o["message"] == "Brskalnika ni bilo mogoče odpreti."
    assert NEW_TOKEN_URL in o["caption"]


async def test_token_sign_in_saves_token_and_shows_account(user: User, cli_env) -> None:  # noqa: F811
    http.use(_github(repos=[_repo("ana/alfa")]))
    panel = await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-token").click()
    await user.should_see(marker="github-token")
    user.find(marker="github-token").type(TOKEN)
    user.find(marker="github-token-confirm").click()
    await wait_until(lambda: panel.status is not None and panel.status.logged_in)
    await user.should_see(marker="github-user")
    await user.should_see(marker="repo:ana/alfa")
    assert token_store.load() == TOKEN and panel.status.source == "token"
    assert all(TOKEN not in str(el._props) and TOKEN not in str(getattr(el, "text", ""))  # token not kept in the UI
               for el in user.client.elements.values())


async def test_rejected_token_shows_error_and_is_not_saved(user: User, cli_env) -> None:  # noqa: F811
    http.use(_github())
    panel = await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-token").click()
    await user.should_see(marker="github-token")
    user.find(marker="github-token-confirm").click()
    await user.should_see("Prilepite žeton.")
    user.find(marker="github-token").type("gho_" + "Napacen0Napacen0Napacen0")
    user.find(marker="github-token-confirm").click()
    await user.should_see("GitHub je žeton zavrnil. Preverite, da je cel in da ni potekel.")
    await user.should_see(marker="github-token")                          # the dialog stays open for a fix
    assert token_store.load() is None and not panel.status.logged_in


async def test_sign_out_with_token_deletes_token(user: User, cli_env) -> None:  # noqa: F811
    token_store.save(TOKEN)
    http.use(_github())
    panel = await _panel(user, FakeGh(logged_in=False))
    await user.should_see(marker="github-user")
    user.find(marker="github-menu").click()
    user.find(marker="github-sign-out").click()
    await user.should_see(marker="confirm")
    user.find(marker="confirm").click()
    await wait_until(lambda: token_store.load() is None)
    await wait_until(lambda: panel.status is not None and not panel.status.logged_in)
    await user.should_see(marker="github-disconnected")
    await user.should_see(marker="github-sign-in")                        # gh is offered again


async def test_invalid_stored_token_offers_removal(user: User, cli_env) -> None:  # noqa: F811
    token_store.save(TOKEN)
    http.use(lambda method, url, headers, data, timeout: _json(401, {"message": "Bad credentials"}))
    await _panel(user, FakeGh())                                         # gh is signed in, but the token wins
    await user.should_see("Shranjeni žeton ni več veljaven")
    await user.should_see(marker="github-forget")
    await user.should_see(marker="github-sign-in-token")
    await user.should_not_see(marker="github-sign-in")
    await user.should_not_see(marker="github-user")
    user.find(marker="github-forget").click()
    await user.should_see(marker="confirm")
    user.find(marker="confirm").click()
    await wait_until(lambda: token_store.load() is None)
    await user.should_see(marker="github-user")                      # without a token the gh tool's sign-in applies


async def test_transient_error_with_stored_token_offers_no_removal(user: User, cli_env) -> None:  # noqa: F811
    token_store.save(TOKEN)

    def offline(method, url, headers, data, timeout):
        raise http.HttpError("ni povezave")

    http.use(offline)
    await _panel(user, FakeGh())
    await user.should_see("GitHuba ni bilo mogoče doseči: ni povezave")
    await user.should_see(marker="github-refresh")
    await user.should_not_see(marker="github-forget")                     # the token may be valid
    assert token_store.load() == TOKEN and not token_store.rejected()


async def test_refresh_while_loading_repeats(user: User, cli_env) -> None:  # noqa: F811
    """Sign-in/sign-out while loading: the panel must not stay on a state read before the change."""
    panel = await _panel(user, FakeGh(logged_in=False))
    await user.should_see(marker="github-disconnected")
    real, calls, release = panel.account.status, [], threading.Event()

    def slow():
        calls.append(1)
        st = real()
        if len(calls) == 1:
            release.wait(5)
        return st

    panel.account.status = slow
    first = asyncio.create_task(panel.refresh())
    await wait_until(lambda: len(calls) == 1)
    http.use(_github())
    token_store.save(TOKEN)                    # the state changes after reading
    await panel.refresh()                      # while loading: not dropped, but repeated
    release.set()
    await first
    assert len(calls) == 2 and panel.status.logged_in
    await user.should_see(marker="github-user")


def _device_code() -> oauth.DeviceCode:
    return oauth.DeviceCode("naprava-123", "ABCD-1234", "https://github.com/login/device", 900, 5)


async def test_browser_sign_in_shows_code_and_saves_token(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    settings.set("github.oauth_client_id", CID)
    http.use(_github())
    opened: list[str] = []
    release = threading.Event()

    def poll(cid, code, cancel, **kw):
        assert cid == CID and code.device_code == "naprava-123"
        release.wait(5)
        return TOKEN

    monkeypatch.setattr(oauth, "start", lambda cid: _device_code())
    monkeypatch.setattr(oauth, "poll", poll)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **kw: opened.append(url) or True)
    panel = await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-oauth").click()
    await user.should_see(marker="github-code")
    await user.should_see("ABCD-1234")
    await wait_until(lambda: opened == ["https://github.com/login/device"])   # the browser opens by itself
    release.set()
    await wait_until(lambda: panel.status is not None and panel.status.logged_in)
    await user.should_see(marker="github-user")
    assert token_store.load() == TOKEN


async def test_browser_sign_in_denied_shows_error(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    settings.set("github.oauth_client_id", CID)

    def poll(cid, code, cancel, **kw):
        raise oauth.OAuthError("access_denied", "Prijava je bila na GitHubu zavrnjena.")

    monkeypatch.setattr(oauth, "start", lambda cid: _device_code())
    monkeypatch.setattr(oauth, "poll", poll)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **kw: True)
    panel = await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-oauth").click()
    await user.should_see("Prijava je bila na GitHubu zavrnjena.")
    await user.should_not_see("Čakam na potrditev v brskalniku")
    assert token_store.load() is None and not panel.status.logged_in


async def test_browser_sign_in_unexpected_error_stops_spinner(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    settings.set("github.oauth_client_id", CID)

    def poll(cid, code, cancel, **kw):
        raise RuntimeError("nepričakovano " + TOKEN)

    monkeypatch.setattr(oauth, "start", lambda cid: _device_code())
    monkeypatch.setattr(oauth, "poll", poll)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **kw: True)
    await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-oauth").click()
    await user.should_see("Prijava ni uspela (RuntimeError)")
    await user.should_not_see("Čakam na potrditev v brskalniku")
    await user.should_not_see(TOKEN)                                      # the error content is not shown
    assert token_store.load() is None


async def test_closing_code_dialog_cancels_waiting(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    settings.set("github.oauth_client_id", CID)
    cancels: list[threading.Event] = []

    def poll(cid, code, cancel, **kw):
        cancels.append(cancel)
        cancel.wait(5)
        raise oauth.OAuthError("cancelled", "Prijava je bila preklicana.")

    monkeypatch.setattr(oauth, "start", lambda cid: _device_code())
    monkeypatch.setattr(oauth, "poll", poll)
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **kw: True)
    await _panel(user, FakeGh(logged_in=False))
    user.find(marker="github-sign-in-oauth").click()
    await user.should_see(marker="github-code")
    await wait_until(lambda: len(cancels) == 1)
    user.find("Prekliči").click()
    await wait_until(lambda: cancels[0].is_set())
    assert not any(d.value for d in user.find(kind=ui.dialog).elements)     # the dialog is closed
    assert token_store.load() is None


async def test_status_error_leaves_no_skeleton(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    def failing(_self):
        raise OSError("pokvarjeno")

    monkeypatch.setattr(GhClient, "status", failing)
    await _panel(user, FakeGh())
    await user.should_see(marker="github-disconnected")
    await user.should_see("Stanja GitHuba ni bilo mogoče preveriti: pokvarjeno")
    await user.should_see(marker="github-refresh")


async def test_stale_check_does_not_apply_to_new_selection(user: User, cli_env, monkeypatch) -> None:  # noqa: F811
    """The user picks another repository while access is being checked: the Git result for the previous one is
    dropped."""
    panel = await _panel(user, FakeGh(repos=[_repo("ana/alfa"), _repo("ana/beta")]))
    by_name = {r.name: r for r in panel.repos}
    panel.selected = by_name["ana/alfa"]

    def check(env, status, url, runner=None):
        panel.selected = by_name["ana/beta"]
        return ghaccess.Access(True, True, "uporabnik ana", "deluje")

    monkeypatch.setattr(ghaccess, "check", check)
    await panel.check_access()
    assert panel.access is not None and panel.access.api is True
    assert panel.access.git is None and panel.access_repo is None
