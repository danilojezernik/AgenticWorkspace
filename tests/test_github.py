import json

import pytest
from sqlmodel import select

from agenticworkspace import db, models
from agenticworkspace.core import proc
from agenticworkspace.core.env import WindowsEnv
from agenticworkspace.git import clone as gitclone
from agenticworkspace.github import access
from agenticworkspace.github.gh import GhClient, GhError, filter_repos
from conftest import git_cmd

TOKEN = "gho_" + "A1b2C3d4E5f6G7h8"
LS_REMOTE = "ls-remote"


class FakeGh:
    """Stand-in responses of the GitHub tool (CLI); records the commands."""

    def __init__(self, *, logged_in=True, repos=None, api_code=0, api_err=""):
        self.logged_in, self.repos, self.api_code, self.api_err = logged_in, repos or [], api_code, api_err
        self.calls: list[list[str]] = []

    def run(self, argv, **kw):
        self.calls.append(argv)
        if "auth" in argv:
            if not self.logged_in:
                return proc.Result(argv, 1, b"", b"You are not logged into any GitHub hosts. Run gh auth login")
            return proc.Result(argv, 0, f"Logged in as ana\nToken: {TOKEN}\n".encode())
        if argv[1:3] == ["api", "user"]:
            return proc.Result(argv, 0, b"ana\n")
        if "user/repos" in argv:
            if self.api_code:
                return proc.Result(argv, self.api_code, b"", self.api_err.encode())
            return proc.Result(argv, 0, json.dumps(self.repos).encode())
        return proc.Result(argv, 1)

    def stream(self, argv, **kw):
        return self.run(argv)


def _repo(name, desc="", private=False):
    return {"full_name": name, "description": desc, "private": private, "clone_url": f"https://github.com/{name}.git",
            "ssh_url": f"git@github.com:{name}.git", "html_url": f"https://github.com/{name}",
            "permissions": {"push": True}}


@pytest.fixture
def cli_env(monkeypatch):
    monkeypatch.setattr(WindowsEnv, "which", lambda self, name, runner: "gh.exe" if name == "gh" else None)


def test_connected_status_list_and_filter(cli_env):
    runner = FakeGh(repos=[_repo("ana/alfa", "prvi"), _repo("org/beta", "drugi", True)])
    client = GhClient(WindowsEnv(), runner)
    st = client.status()
    assert st.installed and st.logged_in and st.user == "ana"
    repos = client.list_repos()
    assert [r.name for r in repos] == ["ana/alfa", "org/beta"] and repos[1].private
    assert [r.name for r in filter_repos(repos, "BET")] == ["org/beta"]
    assert [r.name for r in filter_repos(repos, "prvi")] == ["ana/alfa"]
    assert repos[0].clone_url("ssh") == "git@github.com:ana/alfa.git"
    assert repos[0].clone_url("https").startswith("https://")


def test_disconnected_and_without_tool(cli_env, monkeypatch):
    st = GhClient(WindowsEnv(), FakeGh(logged_in=False)).status()
    assert st.installed and not st.logged_in and "ni povezan" in st.problem
    monkeypatch.setattr(WindowsEnv, "which", lambda self, name, runner: None)
    st = GhClient(WindowsEnv(), FakeGh()).status()
    assert not st.installed and "winget" in st.problem
    with pytest.raises(GhError):
        GhClient(WindowsEnv(), FakeGh()).list_repos()
    with pytest.raises(GhError):
        GhClient(WindowsEnv(), FakeGh()).login_launch()


def test_list_errors(cli_env):
    with pytest.raises(GhError, match="organizacije"):
        GhClient(WindowsEnv(), FakeGh(api_code=1, api_err="HTTP 403: SAML enforcement")).list_repos()
    with pytest.raises(GhError, match="potekla"):
        GhClient(WindowsEnv(), FakeGh(api_code=1, api_err="HTTP 401")).list_repos()


def test_sign_in_sign_out_are_terminal_commands(cli_env):
    client = GhClient(WindowsEnv(), FakeGh())
    assert client.login_launch("ssh").argv[:3] == ["gh.exe", "auth", "login"]
    assert "ssh" in client.login_launch("ssh").argv
    assert client.logout_launch().argv[:3] == ["gh.exe", "auth", "logout"]


def test_status_shows_no_success_if_only_one_checked(cli_env):
    st = GhClient(WindowsEnv(), FakeGh()).status()
    only_api = access.check(WindowsEnv(), st, None)
    assert only_api.api is True and only_api.git is None and not only_api.ok
    assert "ni preverjeno" in only_api.summary() and "ni potrjena" in only_api.summary()

    class Fails(FakeGh):
        def run(self, argv, **kw):
            if LS_REMOTE in argv:
                return proc.Result(argv, 128, b"", b"fatal: Authentication failed for 'x'")
            return super().run(argv, **kw)

    url = "https://github.com/ana/alfa.git"
    api_without_git = access.check(WindowsEnv(), st, url, Fails())
    assert api_without_git.api is True and api_without_git.git is False and not api_without_git.ok
    assert "ne deluje" in api_without_git.summary()

    class Succeeds(FakeGh):
        def run(self, argv, **kw):
            return proc.Result(argv, 0) if LS_REMOTE in argv else super().run(argv, **kw)

    assert access.check(WindowsEnv(), st, url, Succeeds()).ok
    assert "popolna" in access.check(WindowsEnv(), st, url, Succeeds()).summary()
    disconnected = GhClient(WindowsEnv(), FakeGh(logged_in=False)).status()
    git_without_api = access.check(WindowsEnv(), disconnected, url, Succeeds())
    assert git_without_api.git is True and git_without_api.api is False and not git_without_api.ok


def test_token_not_in_settings_or_log(cli_env, tmp_path):
    st = GhClient(WindowsEnv(), FakeGh()).status()
    assert TOKEN not in st.detail and "***" in st.detail
    proc.SystemRunner().run(["git", "--version", TOKEN])        # argv with a token → the log masks it
    proc.close_log()
    log = (tmp_path / "podatki" / "app.log").read_text(encoding="utf-8")
    assert TOKEN not in log and "***" in log
    with db.Session(db.init()) as s:
        assert all(TOKEN not in (r.value or "") for r in s.exec(select(models.Setting)))
    credentials = "uporabnik" + ":" + "nakljucna-vrednost"
    assert proc.redact(f"https://{credentials}@github.com/a/b.git") == "https://***@github.com/a/b.git"


# --- cloning ---
@pytest.fixture
def source(tmp_path, real_git):
    src = tmp_path / "izvor z presledki"
    src.mkdir()
    git_cmd(src, "init", "-q", "-b", "main")
    (src / "a.txt").write_text("1\n")
    git_cmd(src, "add", "-A")
    git_cmd(src, "commit", "-q", "-m", "x")
    return src


def test_clone_with_url_without_sign_in(tmp_path, source):
    lines: list[str] = []
    target = gitclone.clone(str(source), str(tmp_path / "cilj"), on_line=lines.append)
    assert (target / "a.txt").read_text() == "1\n"
    assert target.name == "izvor z presledki"
    assert gitclone.plan(str(source), str(tmp_path / "x")).source == str(source)


def test_clone_into_non_empty_folder_refused(tmp_path, source):
    dest = tmp_path / "cilj" / "izvor z presledki"
    dest.mkdir(parents=True)
    (dest / "moja.txt").write_text("moje\n")
    with pytest.raises(gitclone.CloneError) as exc:
        gitclone.clone(str(source), str(tmp_path / "cilj"))
    assert exc.value.kind == "target_not_empty"
    assert (dest / "moja.txt").read_text() == "moje\n" and [p.name for p in dest.iterdir()] == ["moja.txt"]


def test_clone_refuses_unsafe_input(tmp_path):
    for bad in ("", "--upload-pack=calc"):
        with pytest.raises(gitclone.CloneError):
            gitclone.plan(bad, str(tmp_path))
    with pytest.raises(gitclone.CloneError):
        gitclone.plan("https://x/y.git", " ")


def test_clone_error_and_names(tmp_path):
    with pytest.raises(gitclone.CloneError) as exc:
        gitclone.clone("https://example.org/a/b.git", str(tmp_path / "c"))       # EmptyRunner → code 127
    assert exc.value.kind == "missing"
    assert gitclone.repo_name("git@github.com:ana/alfa.git") == "alfa"
    assert gitclone.repo_name("https://github.com/ana/beta/") == "beta"
