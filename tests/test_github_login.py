"""GitHub sign-in in the app: token store, device flow, REST, the account facade and the token for Git's network
commands. The tests touch neither the network nor the real Credential Manager (`conftest._data_dir`)."""
import base64
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlmodel import select

from agenticworkspace import db, models, settings
from agenticworkspace.core import proc
from agenticworkspace.core.env import WSL_SCRIPT, WindowsEnv, WslEnv
from agenticworkspace.git import clone as gitclone
from agenticworkspace.git import credentials
from agenticworkspace.git.runner import GitRunner
from agenticworkspace.github import access, api, http, oauth, token_store
from agenticworkspace.github.account import NOT_CONNECTED, Account
from agenticworkspace.github.gh import GhError
from agenticworkspace.i18n import t
from agenticworkspace.projects.service import ProjectContext
from test_github import FakeGh, _repo, cli_env  # noqa: F401 (pytest finds the fixture by name)

TOKEN = "gho_" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2"       # made up, assembled: not a real token
CID = "Iv1.0123456789abcdef"


class FakeTransport:
    """Fake transport: responses in order (or a function), records the requests."""

    def __init__(self, *responses, fn=None) -> None:
        self.responses, self.fn = list(responses), fn
        self.sent: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def __call__(self, method, url, headers, data, timeout):
        self.sent.append((method, url, headers, data))
        if self.fn is not None:
            return self.fn(method, url, headers, data)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _json(status: int, data) -> http.Response:
    return http.Response(status, json.dumps(data).encode())


def _github(login: str = "ana", repos=None):
    """A transport that behaves like GitHub REST for TOKEN; rejects other tokens with 401."""
    def fn(method, url, headers, data):
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return _json(401, {"message": "Bad credentials"})
        if url == "https://api.github.com/user":
            return _json(200, {"login": login})
        if url.startswith("https://api.github.com/user/repos"):
            return _json(200, repos or [])
        return _json(404, {})
    return FakeTransport(fn=fn)


# --- token store ---
def test_store_format_and_cache() -> None:
    class Counting(token_store.MemoryBackend):
        reads = 0

        def get(self):
            self.reads += 1
            return super().get()

    backend = Counting()
    token_store.use(backend)
    assert token_store.load() is None and token_store.load() is None and backend.reads == 1
    for bad in ("", "kratek", TOKEN + " x", TOKEN + "\nx", "a b" * 10, TOKEN + "-", "é" * 30):
        assert not token_store.valid(bad)
        with pytest.raises(token_store.TokenStoreError):
            token_store.save(bad)
    assert backend.token is None
    token_store.save(f"  {TOKEN}\n")                     # pasted with spaces: stored clean
    assert backend.token == TOKEN and token_store.load() == TOKEN and backend.reads == 1
    token_store.clear()
    assert backend.token is None and token_store.load() is None


def test_store_corrupt_value_and_unreachable_store() -> None:
    token_store.use(token_store.MemoryBackend("ni žeton\nvrstica"))
    assert token_store.load() is None                    # a corrupt value does not reach Git

    class Failing(token_store.MemoryBackend):
        failing = True

        def get(self):
            if self.failing:
                raise token_store.TokenStoreError("hramba ni dosegljiva")
            return super().get()

    backend = Failing(TOKEN)
    token_store.use(backend)
    assert token_store.load() is None                    # the app goes on without sign-in
    backend.failing = False
    assert token_store.load() == TOKEN                   # the error is not cached


# --- network ---
def test_http_only_github_urls() -> None:
    transport = FakeTransport(fn=lambda *a: http.Response(200, b"{}"))
    http.use(transport)
    for bad in ("http://github.com/x", "https://github.com.evil.example/x", "https://api.github.com.evil.example/",
                 "https://evil.example/https://github.com/", "file:///c:/x", "https://github.com"):
        with pytest.raises(http.HttpError):
            http.request("GET", bad)
    assert transport.sent == []
    assert http.request("GET", "https://api.github.com/user").status == 200
    assert http.Response(200, b"ni json").json() is None


def test_http_protocol_error_is_httperror(monkeypatch) -> None:
    """A broken response (BadStatusLine, IncompleteRead …) must not escape as a bare exception."""
    from http.client import BadStatusLine

    def failing(req, timeout=None):
        raise BadStatusLine("ni http")

    http.use(None)                                       # the real transport, but with a replaced opener: no network
    monkeypatch.setattr(http._opener, "open", failing)
    with pytest.raises(http.HttpError):
        http.request("GET", "https://api.github.com/user")


def test_http_does_not_follow_redirects() -> None:
    """The Authorization header must not go to another address: 30x is returned to the caller."""
    assert http._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None


# --- device flow ---
def test_client_id_from_setting_or_environment(monkeypatch) -> None:
    monkeypatch.delenv(oauth.ENV_CLIENT_ID, raising=False)
    assert oauth.client_id() == ""
    monkeypatch.setenv(oauth.ENV_CLIENT_ID, f" {CID} ")
    assert oauth.client_id() == CID
    settings.set("github.oauth_client_id", "Ov23liABCDEFGHIJKLMN")
    assert oauth.client_id() == "Ov23liABCDEFGHIJKLMN"   # the setting takes precedence
    settings.set("github.oauth_client_id", "ni veljaven id!")
    assert oauth.client_id() == ""


def _device_code(**kw) -> dict:
    return {"device_code": "naprava-123", "user_code": "WDJB-MJHT", "verification_uri": "https://github.com/login/device",
            "expires_in": 900, "interval": 5} | kw


def test_oauth_start_and_rejected_url() -> None:
    transport = FakeTransport(_json(200, _device_code()))
    http.use(transport)
    code = oauth.start(CID)
    assert code.user_code == "WDJB-MJHT" and code.interval == 5 and code.expires_in == 900
    method, url, headers, data = transport.sent[0]
    assert (method, url) == ("POST", oauth.DEVICE_URL) and b"client_id=Iv1.0123456789abcdef" in data
    assert b"scope=repo" in data and "Authorization" not in headers

    http.use(FakeTransport(_json(200, _device_code(verification_uri="https://github.com.evil.example/login/device"))))
    with pytest.raises(oauth.OAuthError, match="nepričakovan naslov"):
        oauth.start(CID)
    for bad in ("https://github.com/login/device evil", "https://github.com/login/device\"", "https://github.com/a\nb",
                 "https://github.com:8443/login/device", "https://x" + "@github.com/login/device", "http://github.com/x"):
        http.use(FakeTransport(_json(200, _device_code(verification_uri=bad))))
        with pytest.raises(oauth.OAuthError, match="nepričakovan naslov"):
            oauth.start(CID)
        assert not oauth.verify_ok(bad)
    assert oauth.verify_ok("https://github.com/login/device?user_code=WDJB-MJHT")
    for bad_code in ("<b>WDJB</b>", "AB", "WDJB MJHT", "A" * 17):
        http.use(FakeTransport(_json(200, _device_code(user_code=bad_code))))
        with pytest.raises(oauth.OAuthError, match="neveljavna koda") as exc:
            oauth.start(CID)
        assert exc.value.kind == "bad_response"
    http.use(FakeTransport(_json(200, {"error": "device_flow_disabled"})))
    with pytest.raises(oauth.OAuthError, match="Enable Device Flow") as exc:
        oauth.start(CID)
    assert exc.value.kind == "device_flow_disabled"
    http.use(FakeTransport(http.Response(404, b"Not Found")))
    with pytest.raises(oauth.OAuthError) as exc:
        oauth.start(CID)
    assert exc.value.kind == "bad_client"
    http.use(FakeTransport(http.HttpError("ni povezave")))
    with pytest.raises(oauth.OAuthError) as exc:
        oauth.start(CID)
    assert exc.value.kind == "network"
    with pytest.raises(oauth.OAuthError) as exc:          # without a valid ID it does not even call the network
        oauth.start("")
    assert exc.value.kind == "no_client"


def _poll_with(code: oauth.DeviceCode, *responses, cancel: threading.Event | None = None, clock=None):
    transport = FakeTransport(*responses)
    http.use(transport)
    waits: list[float] = []

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        return False

    kw = {"clock": clock} if clock else {}
    return transport, waits, lambda: oauth.poll(CID, code, cancel or threading.Event(), wait=wait, **kw)


def test_oauth_wait_for_token() -> None:
    code = oauth.DeviceCode("naprava-123", "WDJB-MJHT", "https://github.com/login/device", 900, 5)
    transport, waits, poll = _poll_with(code, _json(200, {"error": "authorization_pending"}),
                                   http.HttpError("prehodna napaka"),
                                   http.Response(502, b"<html>Bad Gateway</html>"),     # transient, not JSON
                                   _json(200, {"error": "slow_down", "interval": 10}),
                                   _json(200, {"access_token": TOKEN, "token_type": "bearer"}))
    assert poll() == TOKEN
    assert waits == [5, 5, 5, 5, 10]                   # slow_down lengthens the interval
    assert all(url == oauth.TOKEN_URL and b"device_code=naprava-123" in data for _m, url, _h, data in transport.sent)


def test_oauth_cancel_expiry_and_denial() -> None:
    code = oauth.DeviceCode("naprava-123", "WDJB-MJHT", "https://github.com/login/device", 900, 5)
    cancel = threading.Event()
    cancel.set()
    transport, _c, poll = _poll_with(code, cancel=cancel)
    with pytest.raises(oauth.OAuthError) as exc:
        poll()
    assert exc.value.kind == "cancelled" and transport.sent == []

    times = iter([0.0, 1000.0])
    _p, _c, poll = _poll_with(code, clock=lambda: next(times))
    with pytest.raises(oauth.OAuthError, match="potekla") as exc:
        poll()
    assert exc.value.kind == "expired_token"

    _p, _c, poll = _poll_with(code, _json(200, {"error": "access_denied"}))
    with pytest.raises(oauth.OAuthError, match="zavrnjena") as exc:
        poll()
    assert exc.value.kind == "access_denied"


# --- REST ---
def test_api_user_and_paged_list() -> None:
    page1 = [_repo(f"ana/r{i}") for i in range(100)]
    transport = FakeTransport(_json(200, {"login": "ana"}), _json(200, page1),
                              _json(200, [_repo("org/zadnji", "opis", True)]))
    http.use(transport)
    assert api.user(TOKEN) == "ana"
    repos = api.list_repos(TOKEN)
    assert len(repos) == 101 and repos[-1].name == "org/zadnji" and repos[-1].private
    for _m, url, headers, _d in transport.sent:
        assert url.startswith("https://api.github.com/") and TOKEN not in url     # the token only in the header
        assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert "page=2" in transport.sent[2][1]


def test_api_errors_without_token_in_message() -> None:
    http.use(FakeTransport(_json(401, {"message": "Bad credentials"})))
    with pytest.raises(api.Unauthorized) as exc:
        api.user(TOKEN)
    assert str(exc.value) == t(api.INVALID)
    http.use(FakeTransport(_json(403, {"message": "rate limit"})))
    with pytest.raises(GhError, match="Dovoljenja") as exc:
        api.list_repos(TOKEN)
    assert TOKEN not in str(exc.value)
    http.use(FakeTransport(http.HttpError("ni povezave")))
    with pytest.raises(GhError, match="ni bilo mogoče doseči") as exc:
        api.user(TOKEN)
    assert TOKEN not in str(exc.value)
    http.use(FakeTransport(_json(500, {})))
    with pytest.raises(GhError, match="HTTP 500"):
        api.list_repos(TOKEN)


# --- account ---
def test_account_token_takes_precedence_over_gh(cli_env) -> None:  # noqa: F811
    gh = FakeGh(repos=[_repo("gh/iz-orodja")])
    account = Account(WindowsEnv(), gh)
    st = account.status()
    assert st.logged_in and st.user == "ana" and st.source == "gh"         # without a token: the gh tool
    assert [r.name for r in account.list_repos()] == ["gh/iz-orodja"]

    http.use(_github("zeton-uporabnik", [_repo("zeton/repo")]))
    token_store.save(TOKEN)
    gh.calls.clear()
    st = account.status()
    assert st.logged_in and st.user == "zeton-uporabnik" and st.source == "token"
    assert [r.name for r in account.list_repos()] == ["zeton/repo"] and gh.calls == []
    assert access.api_access(st) == (True, "uporabnik zeton-uporabnik")


def test_account_without_token_and_gh_is_just_disconnected(monkeypatch) -> None:
    monkeypatch.setattr(WindowsEnv, "which", lambda self, name, runner: None)
    account = Account(WindowsEnv(), FakeGh())
    st = account.status()
    assert not st.logged_in and not st.installed and st.problem == t(NOT_CONNECTED) and not account.gh_installed()
    assert access.api_access(st) == (False, "ni prijave")


def test_account_invalid_stored_token(cli_env) -> None:  # noqa: F811
    token_store.save(TOKEN)
    http.use(FakeTransport(fn=lambda *a: _json(401, {})))
    gh = FakeGh()
    st = Account(WindowsEnv(), gh).status()
    assert not st.logged_in and st.source == "token" and st.problem == t(api.INVALID) and st.rejected
    assert gh.calls == [] and token_store.load() == TOKEN   # the token stays until the user replaces/removes it
    assert token_store.rejected()
    assert credentials.env_for(WindowsEnv(), "push") == {}  # a rejected token does not go to Git (Git asks the system)
    token_store.save(TOKEN)                                  # a new sign-in clears the flag
    assert not token_store.rejected() and credentials.env_for(WindowsEnv(), "push")[credentials.TOKEN_VAR] == TOKEN


def test_account_transient_error_is_not_rejected_token(cli_env) -> None:  # noqa: F811
    """No network or 5xx: the token may be valid — not `rejected`, Git keeps getting it."""
    token_store.save(TOKEN)
    for response in (http.HttpError("ni povezave"), _json(503, {"message": "Unavailable"})):
        http.use(FakeTransport(response))
        st = Account(WindowsEnv(), FakeGh()).status()
        assert not st.logged_in and st.source == "token" and st.problem and not st.rejected
        assert not token_store.rejected()
        assert credentials.env_for(WindowsEnv(), "push")[credentials.TOKEN_VAR] == TOKEN
    token_store.mark_rejected("gho_" + "drug0drug0drug0drug0drug0")  # rejecting another token does not affect this one
    assert not token_store.rejected()
    token_store.mark_rejected(TOKEN)
    assert token_store.rejected()
    token_store.clear()
    assert not token_store.rejected()


def test_account_sign_in_checks_before_storing(cli_env) -> None:  # noqa: F811
    account = Account(WindowsEnv(), FakeGh())
    transport = _github()
    http.use(transport)
    with pytest.raises(GhError, match="veljavne oblike"):
        account.sign_in("ni žeton")
    assert transport.sent == []                              # a wrong format does not go to the network
    with pytest.raises(GhError, match="zavrnil") as exc:
        account.sign_in("gho_" + "napacen0napacen0napacen0")
    assert "napacen0" not in str(exc.value) and token_store.load() is None
    assert account.sign_in(f" {TOKEN} ") == "ana" and token_store.load() == TOKEN
    account.sign_out()
    assert token_store.load() is None


# --- token for Git ---
def test_git_env_only_for_network_commands(monkeypatch) -> None:
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    assert credentials.env_for(WindowsEnv(), "push") == {}           # nothing without a token
    token_store.save(TOKEN)
    for command in ("status", "commit", "log", "config", "remote", "credential"):
        assert credentials.env_for(WindowsEnv(), command) == {}
    for command in ("fetch", "pull", "push", "clone", "ls-remote", None):
        env = credentials.env_for(WindowsEnv(), command)
        assert env["GIT_CONFIG_COUNT"] == "2" and env[credentials.TOKEN_VAR] == TOKEN
        assert env["GIT_CONFIG_KEY_0"] == env["GIT_CONFIG_KEY_1"] == "credential.https://github.com.helper"
        assert env["GIT_CONFIG_VALUE_0"] == ""                       # clears the inherited helpers for github.com
        assert TOKEN not in env["GIT_CONFIG_VALUE_1"] and "$AW_GH_TOKEN" in env["GIT_CONFIG_VALUE_1"]
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")                      # the process's existing settings stay
    env = credentials.env_for(WindowsEnv(), "push")
    assert env["GIT_CONFIG_COUNT"] == "5" and "GIT_CONFIG_KEY_3" in env and "GIT_CONFIG_KEY_4" in env
    assert credentials.env_for(WslEnv("Ubuntu"), "push")["GIT_CONFIG_COUNT"] == "2"  # WSL does not inherit env
    monkeypatch.setenv("GIT_CONFIG_COUNT", "ni število")
    assert credentials.env_for(WindowsEnv(), "push")["GIT_CONFIG_COUNT"] == "2"


def test_git_env_only_for_github_https() -> None:
    """Clone and ls-remote know the URL: the token goes into the environment only for `https://github.com/…`."""
    token_store.save(TOKEN)
    for foreign in ("https://gitlab.com/ana/alfa.git", "https://github.com.evil.example/ana/alfa.git",
                "git@github.com:ana/alfa.git", "ssh://git@github.com/ana/alfa.git", "http://github.com/ana/alfa.git",
                "C:\\repozitoriji\\alfa", "https://[pokvarjen/x", ""):
        assert credentials.env_for(WindowsEnv(), "clone", foreign) == {}, foreign
    for own in ("https://github.com/ana/alfa.git", " HTTPS://GitHub.com/ana/alfa "):
        assert credentials.env_for(WindowsEnv(), "clone", own)[credentials.TOKEN_VAR] == TOKEN
    runner = Recorder()
    access.git_access(WindowsEnv(), "https://gitlab.com/ana/alfa.git", runner)
    assert credentials.TOKEN_VAR not in runner.calls[0][1] and "GIT_CONFIG_COUNT" not in runner.calls[0][1]


def _git_bash() -> str | None:
    """A real bash (not the WSL launcher from System32): on Windows the one from Git for Windows."""
    if sys.platform != "win32":
        return shutil.which("bash")
    git = shutil.which("git")
    path = Path(git).resolve().parents[1] / "usr" / "bin" / "bash.exe" if git else None
    return str(path) if path and path.is_file() else None


def test_wsl_token_not_in_argv_and_transfer_vars_removed(monkeypatch) -> None:
    monkeypatch.delenv("WSLENV", raising=False)
    token_store.save(TOKEN)
    extra = credentials.env_for(WslEnv("Ubuntu"), "push")
    command = ["sh", "-c", 'printf "%s|%s|%s|%s" "$AW_GH_TOKEN" "${AW_ARGV-ni}" "${AW_ENV-ni}" "$GIT_CONFIG_COUNT"']
    argv, cwd, environ = WslEnv("Ubuntu").wrap(command, None, extra)
    assert argv == ["wsl.exe", "-d", "Ubuntu", "--exec", "bash", "-lc", WSL_SCRIPT] and cwd is None
    assert TOKEN not in " ".join(argv) and TOKEN not in WSL_SCRIPT
    assert base64.b64decode(environ["AW_ARGV"]).split(b"\0")[:-1] == [a.encode() for a in command]  # without `env K=V`
    assert f"{credentials.TOKEN_VAR}={TOKEN}".encode() in base64.b64decode(environ["AW_ENV"]).split(b"\0")
    assert environ["WSLENV"] == "AW_ARGV:AW_ENV:AW_CWD"
    bash = _git_bash()
    if bash is None:
        pytest.skip("bash ni dosegljiv")
    path = os.pathsep.join([str(Path(bash).parent), os.environ.get("PATH", "")])
    r = subprocess.run([bash, "-c", WSL_SCRIPT], env=os.environ | environ | {"PATH": path}, capture_output=True,
                       timeout=60, check=False)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    assert r.stdout.decode() == f"{TOKEN}|ni|ni|2"       # the command sees the token, but not the transfer variables


class Recorder:
    """A runner that records argv and the environment."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def run(self, argv, *, cwd=None, env=None, stdin=None, timeout=60):
        self.calls.append((argv, dict(env or {})))
        return proc.Result(argv, 0)

    def stream(self, argv, *, cwd=None, env=None, on_line=None, timeout=None):
        return self.run(argv, env=env)


def test_token_goes_to_git_in_env_never_argv(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    token_store.save(TOKEN)
    runner = Recorder()
    git = GitRunner(ProjectContext(1, "p", tmp_path, WindowsEnv(), True, tmp_path), runner)
    git.run(["status", "--porcelain"])
    git.run(["push", "origin", "main"])
    git.run(["fetch", "--all"], env={"GIT_INDEX_FILE": "x"})
    access.git_access(WindowsEnv(), "https://github.com/ana/alfa.git", runner)
    gitclone.clone("https://github.com/ana/alfa.git", str(tmp_path / "kloni"), runner=runner)
    assert len(runner.calls) == 5
    assert all(TOKEN not in " ".join(argv) for argv, _e in runner.calls)
    status, *network = runner.calls
    assert credentials.TOKEN_VAR not in status[1] and "GIT_CONFIG_COUNT" not in status[1]
    assert all(env[credentials.TOKEN_VAR] == TOKEN and env["GIT_CONFIG_COUNT"] == "2" for _a, env in network)
    assert network[1][1]["GIT_INDEX_FILE"] == "x" and network[0][1]["GIT_TERMINAL_PROMPT"] == "0"


def test_token_not_in_log_or_database(tmp_path) -> None:
    http.use(_github())
    Account(WindowsEnv(), FakeGh()).sign_in(TOKEN)
    proc.SystemRunner().run(["git", "--version"], env=credentials.env_for(WindowsEnv(), "push"))
    proc.close_log()
    log = (tmp_path / "podatki" / "app.log").read_text(encoding="utf-8")
    assert "git" in log and TOKEN not in log
    with db.Session(db.init()) as s:
        assert all(TOKEN not in (r.value or "") for r in s.exec(select(models.Setting)))
    for path in (tmp_path / "podatki").rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


def _credential_fill(tmp_path: Path, host: str) -> subprocess.CompletedProcess:
    """A real `git credential fill` in an isolated environment: without system/global settings and without prompts, so
    that the user's Git Credential Manager never shows up."""
    empty = tmp_path / "prazen.gitconfig"
    empty.write_text("")
    environ = {k: v for k, v in os.environ.items() if not k.upper().startswith(("GIT_", "GCM_"))}
    environ |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(empty), "GIT_TERMINAL_PROMPT": "0",
               "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "never", "LC_ALL": "C"}
    environ |= credentials.env_for(WindowsEnv(), "fetch")
    return subprocess.run(["git", "credential", "fill"], input=f"protocol=https\nhost={host}\n\n".encode(),
                          cwd=tmp_path, env=environ, capture_output=True, timeout=30, check=False)


def test_real_git_gets_token_only_for_github_com(tmp_path, monkeypatch) -> None:
    if shutil.which("git") is None:
        pytest.skip("git ni dosegljiv")
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    token_store.save(TOKEN)
    own = _credential_fill(tmp_path, "github.com")
    output = own.stdout.decode()
    assert own.returncode == 0, own.stderr.decode()
    assert "username=x-access-token" in output.splitlines() and f"password={TOKEN}" in output.splitlines()
    for foreign in ("github.com.evil.example", "evil.example", "gist.github.com", "api.github.com"):
        other = _credential_fill(tmp_path, foreign)
        assert TOKEN.encode() not in other.stdout + other.stderr, foreign
        assert other.returncode != 0, foreign                     # no helper and no prompt: Git gives up
