"""Tests run in a temporary data folder — never in the real `%APPDATA%`.

CI on GitHub (windows-latest) is ~3× slower than your computer: a UI test that passes locally does not wait long
enough there for the change after `run.io_bound` (database, registry). So `should_see`/`should_not_see` wait longer,
and for state (database, settings) use `wait_until(lambda: …)` — it returns as soon as the condition holds."""
import asyncio
import contextlib
import subprocess
import time
import warnings

import pytest

from agenticworkspace import autostart, db, i18n, paths
from agenticworkspace.chat import backend as chat_backend
from agenticworkspace.core import proc
from agenticworkspace.git import oplog
from agenticworkspace.github import http as ghhttp
from agenticworkspace.github import token_store
from chat_fakes import FakeBackend, fake_factory


class FakeRegistry:
    """A fake registry: tests never touch the real HKCU."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


class EmptyRunner:
    """The default Runner in tests: no tool is available, no real processes start."""

    def run(self, argv, **kw):
        return proc.Result(argv, 127, b"", b"", False)

    def stream(self, argv, **kw):
        return self.run(argv)


def _no_network(method, url, headers, data, timeout):
    raise AssertionError(f"test je poskusil doseči omrežje: {method} {url}")


@pytest.fixture(autouse=True, scope="session")
def _no_global_git_config(tmp_path_factory):
    """As on CI: Git does not read the user's global configuration (identity, filters …). A test that depends on it
    fails already locally; a repo in which the application makes a commit needs its own `user.name`/`user.email`."""
    empty = tmp_path_factory.mktemp("git") / "gitconfig"
    empty.write_text("", encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GIT_CONFIG_GLOBAL", str(empty))
        yield


@pytest.fixture(autouse=True)
def _data_dir(tmp_path):
    i18n.init("sl")                  # tests compare the visible Slovenian texts
    paths.use(tmp_path / "podatki")
    db.reset()
    # Claude Code settings (permissions, trust) only in a temporary folder — never the real `~/.claude`.
    # Own MonkeyPatch (not the `monkeypatch` fixture): that one would be undone only after the cleanup below, while the
    # test's replacements (e.g. `manager.get`) are still active.
    env_patch = pytest.MonkeyPatch()
    env_patch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    # the simulated startup (`app.main`) picks the language itself: on an English Windows (CI) it would pick English
    env_patch.setenv(i18n.ENV_VAR, "sl")
    # per-project state lives in the module (project switch); a new database reuses id 1
    from agenticworkspace.ui.components import changes_panel, file_tree
    from agenticworkspace.ui.workspace import memory
    changes_panel._SELECTION.clear()
    file_tree.CLIPBOARD.clear()
    memory.OPEN_FILES.clear()
    memory.LAYOUT.clear()
    memory.CONFLICT_SEEN.clear()
    memory.FOCUS_SESSION.clear()
    oplog.reset()                    # the "Git operations" log is keyed by project id, too
    proc.use(EmptyRunner())
    autostart.use_registry(FakeRegistry())
    token_store.use(token_store.MemoryBackend())       # tests never touch the real Credential Manager
    ghhttp.use(_no_network)
    chat_backend.set_factory(fake_factory(FakeBackend()))    # a chat never starts the real claude
    yield
    from agenticworkspace.chat import session as chats
    chats.get().reset()
    from agenticworkspace.terminal import manager
    alive = [s for s in manager.get()._sessions.values() if s.active]
    manager.reset()
    for s in alive:        # the reader thread writes the session end: wait, or it writes to the next test's database
        wait_until_sync(lambda s=s: not s.active, timeout=15.0)     # under load (CI) 4 s was not enough
    proc.close_log()
    proc.use(None)
    autostart.use_registry(None)
    token_store.use(None)
    ghhttp.use(None)
    chat_backend.set_factory(None)
    db.reset()
    paths.use(None)
    env_patch.undo()


@pytest.fixture(autouse=True)
def _clean_events():
    """In the NiceGUI simulation `client.on_disconnect` does not run: workspace and dock subscribers would stay in
    `events._handlers` and build into the clients of earlier tests (and into their closed loop). Yields `detach()`,
    which restores the state before the test; `user` calls it before the simulation stops, otherwise this fixture does
    after the test."""
    from agenticworkspace import events

    with events._lock:
        before = {topic: list(h) for topic, h in events._handlers.items()}

    def detach() -> None:
        with events._lock:
            events._handlers.clear()
            events._handlers.update({topic: list(h) for topic, h in before.items()})
        events.set_loop(None)

    yield detach
    detach()


@pytest.fixture
async def user(user, _clean_events):
    """Detaches the event bus before the NiceGUI simulation stops. Otherwise the terminal reader thread
    (`session.state`) triggers `run_javascript` while the loop is closing (`asyncio.Runner.close` waits for the
    `run.io_bound` threads) → a task that never runs stays in `background_tasks.running_tasks` and the next test's
    `teardown()` waits for it forever (a hang; formatting the traceback in CPython 3.12.4 sometimes crashes the
    process)."""
    yield user
    _clean_events()


@pytest.fixture(autouse=True)
def _drop_tasks_of_closed_loops():
    """A safeguard for the above: removes a NiceGUI task from the previous test's closed loop before this test's
    `teardown()` waits for it forever — and warns, because it means something published into the loop while it was
    closing again. The private `running_tasks`/`lazy_tasks_running` are from NiceGUI 3.x (checked on 3.19)."""
    from nicegui import background_tasks

    closed = [t for t in [*background_tasks.running_tasks, *background_tasks.lazy_tasks_running.values()]
              if t.get_loop().is_closed()]
    for task in closed:
        background_tasks.running_tasks.discard(task)
        for name, t in list(background_tasks.lazy_tasks_running.items()):
            if t is task:
                del background_tasks.lazy_tasks_running[name]
        with contextlib.suppress(Exception):
            task._log_destroy_pending = False       # no loop to run it — no "Task was destroyed"
            task.get_coro().close()
    if closed:
        warnings.warn(f"Opravila NiceGUI iz zaprte zanke prejšnjega testa: {[t.get_name() for t in closed]}",
                      stacklevel=1)
    yield


@pytest.fixture(autouse=True)
def _patient_user(monkeypatch):
    """NiceGUI `should_see`/`should_not_see` check only 3× in ~0.3 s by default — too little on a slow CI. The
    condition stays the same, it only waits longer (up to ~5 s / ~2 s) and returns as soon as it holds."""
    from nicegui.testing import User

    original_see, original_not_see = User.should_see, User.should_not_see

    async def should_see(self, *args, retries: int = 50, **kwargs):
        return await original_see(self, *args, retries=max(retries, 50), **kwargs)

    async def should_not_see(self, *args, retries: int = 40, **kwargs):
        return await original_not_see(self, *args, retries=max(retries, 40), **kwargs)

    monkeypatch.setattr(User, "should_see", should_see)
    monkeypatch.setattr(User, "should_not_see", should_not_see)


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    """A manual path to a (fake) `claude.exe` for Windows: `find_cli` finds it even where Claude Code is not installed
    (CI). The real program never starts — chats in tests use a fake backend. The project folder counts as trusted, as if
    Claude Code had trusted it already (the chat trust tests check the trust question); the user's real
    configuration (`~/.claude.json`) is never read."""
    from agenticworkspace import settings
    from agenticworkspace.chat import trust

    exe = tmp_path / "claude-lazni" / "claude.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    settings.set("env.claude.path", str(exe), env_key="windows")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-lazni"))
    monkeypatch.setattr(trust, "claude_trusts", lambda _path: True)
    return str(exe)


async def wait_until(condition, timeout: float = 5.0, step: float = 0.02) -> None:
    """Polls `condition()` until it is true; fails after `timeout` s. An AssertionError and a `git_cmd` error count as
    "not yet": the condition reads a repository the application is changing (HEAD is locked for a moment during a
    switch)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            if condition():
                return
        except (AssertionError, subprocess.CalledProcessError):
            pass
        if time.monotonic() >= deadline:
            raise AssertionError(f"Pogoj ni postal resničen v {timeout} s.")
        await asyncio.sleep(step)


def git_cmd(cwd, *args: str) -> str:
    """Real Git for temporary repositories in tests (independent of `EmptyRunner`)."""
    done = subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                           "-c", "core.autocrlf=false", *args], cwd=cwd, capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


def non_utf8_in_index(root) -> str:
    """Adds to the index a path that is not valid UTF-8 (Latin-1 "café.txt", as from a repository from Linux; NTFS
    does not allow such a name, so there is no file on disk). Returns the path as status shows it ("caf�.txt")."""
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=root, input=b"x\n", capture_output=True,
                          check=True).stdout.decode().strip()
    subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=root, check=True,
                   input=f"100644 {blob} 0\t".encode() + b"caf\xe9.txt\0")
    return "caf�.txt"


@pytest.fixture
def real_git():
    """Uses real Git (SystemRunner) in the test instead of `EmptyRunner`."""
    proc.use(proc.SystemRunner())
    yield
    proc.use(EmptyRunner())


def wait_until_sync(condition, timeout: float = 5.0, step: float = 0.01) -> None:
    """Like `wait_until`, for synchronous tests."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"Pogoj ni postal resničen v {timeout} s.")
        time.sleep(step)


@pytest.fixture
def git_project(tmp_path, real_git):
    """main ← a second branch (one commit, no conflict) and a conflicting branch (changes a.txt unlike main)."""
    from agenticworkspace import settings
    from agenticworkspace.projects import service

    settings.set("app.first_run_done", True)
    root = tmp_path / "Git projekt"
    root.mkdir()
    git_cmd(root, "init", "-q", "-b", "main")
    git_cmd(root, "config", "user.name", "Test")
    git_cmd(root, "config", "user.email", "test@example.com")
    (root / "a.txt").write_text("ena\n")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-qm", "začetek")
    git_cmd(root, "switch", "-qc", "druga")
    (root / "d.txt").write_text("d\n")
    git_cmd(root, "add", "-A")
    git_cmd(root, "commit", "-qm", "na drugi")
    git_cmd(root, "switch", "-q", "-c", "konflikt", "main")
    (root / "a.txt").write_text("konflikt\n")
    git_cmd(root, "commit", "-qam", "konflikt")
    git_cmd(root, "switch", "-q", "main")
    (root / "a.txt").write_text("main\n")
    git_cmd(root, "commit", "-qam", "main")
    return service.open_project(str(root))
