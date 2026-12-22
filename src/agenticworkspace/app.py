"""Application: screens, window and startup (NiceGUI for the interface, pywebview for the window)."""
from __future__ import annotations

import argparse
import contextlib
import multiprocessing
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from nicegui import app, background_tasks, helpers, native, run, ui

from agenticworkspace import DISPLAY_NAME, db, i18n, launch, paths, settings, single_instance, splash, window_process
from agenticworkspace import ui as screens
from agenticworkspace._studio import update
from agenticworkspace.chat import session as chats
from agenticworkspace.identity import APP_ID, APP_NAME
from agenticworkspace.terminal import manager as term_manager
from agenticworkspace.terminal import paste
from agenticworkspace.ui.components import terminal_tab, theme

WINDOW_SIZE = (1280, 800)
SMOKE_TIMEOUT_S = 60        # the smoke run (Studio gate) ends on its own, even if the page does not answer
# How long the server waits for the window to come back (window frozen in the background, computer asleep). NiceGUI's
# default of 3 s is too little for a desktop window: after a drop the page reloaded ("Connection lost") and unsaved
# work was lost. NiceGUI also derives the ping (0.8×) and the ping timeout (0.4×) from it.
RECONNECT_S = 30.0


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver", "test"}


class LocalHostOnly:
    """ASGI: rejects requests with a foreign `Host` (protection against DNS rebinding of the local server)."""

    def __init__(self, app_) -> None:
        self.app = app_

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] in ("http", "websocket"):
            raw = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").strip().lower()
            host = raw.rsplit(":", 1)[0] if not raw.endswith("]") and ":" in raw else raw
            if host not in LOCAL_HOSTS:
                if scope["type"] == "http":
                    body = b"Zavrnjeno: nedovoljen Host."
                    await send({"type": "http.response.start", "status": 421,
                                "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                            (b"content-length", str(len(body)).encode())]})
                    await send({"type": "http.response.body", "body": body})
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


def _install_host_guard() -> None:
    if any(m.cls is LocalHostOnly for m in app.user_middleware):
        return
    with contextlib.suppress(RuntimeError):
        app.add_middleware(LocalHostOnly)


def register_pages() -> None:
    """Screens from `ui/` (each module with a `register()` function); static assets `/assets` first."""
    _install_host_guard()
    theme.mount_static()
    screens.register_all()


def _args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=APP_NAME)
    parser.add_argument("--smoke", action="store_true", help="smoke run without a window (Studio check)")
    parser.add_argument("--data-dir", type=Path, help="alternative data folder (instead of %%APPDATA%%)")
    parser.add_argument("folder", nargs="?", help="project folder to open (launch.py)")
    return parser.parse_known_args(argv)[0]


def _defer_to_running(folder: str | None) -> bool:
    """True = another instance is already running: it shows its window (and opens `folder`), this launch ends. Checked
    before anything is written to the shared database — the running instance's sessions are not interrupted."""
    if single_instance.acquire(APP_ID):
        single_instance.take_show_request(paths.data_dir())     # left by an instance that ended before reading it
        return False
    single_instance.request_show(paths.data_dir(), folder or "")
    return True


async def _show_if_requested() -> None:
    """A second launch asked for the window (single_instance) — show the first instance's window; with a folder, add
    it as a project and ask the open page to switch to it (launch.request_open)."""
    request = single_instance.take_show_request(paths.data_dir())
    if request is None:
        return
    window = app.native.main_window
    if window is not None:
        window.show()
        window.restore()
    if request:
        project_id = await run.io_bound(launch.open_folder, request)
        if project_id is not None:
            launch.request_open(project_id)


def _status(url: str) -> int:
    """HTTP status of the page; the server is still starting → a few retries."""
    for _ in range(40):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except OSError:
            time.sleep(0.25)
    return 0


def _smoke() -> int:
    """Server without a window or browser, request `/`, done: 0 = the page answers 200."""
    os.environ.pop("PYTEST_CURRENT_TEST", None)     # started from a test: NiceGUI would wait for the test port
    port = native.find_open_port()
    result = {"ok": False}
    guard = threading.Timer(SMOKE_TIMEOUT_S, lambda: os._exit(1))
    guard.daemon = True
    guard.start()

    async def check() -> None:
        try:
            result["ok"] = await run.io_bound(_status, f"http://127.0.0.1:{port}/") == 200
        finally:
            app.shutdown()

    app.on_startup(lambda: background_tasks.create(check()))     # after startup, not during it
    ui.run(native=False, show=False, reload=False, host="127.0.0.1", port=port, title=DISPLAY_NAME,
           reconnect_timeout=RECONNECT_S, language=i18n.quasar_language())
    guard.cancel()
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    if multiprocessing.current_process().name != "MainProcess":
        return 0                             # the window subprocess (pywebview) does not start the application again
    args = _args([] if helpers.is_user_simulation() else argv)
    if args.smoke and args.data_dir is None:     # Studio gate: never into the user's real data folder
        args.data_dir = Path(tempfile.mkdtemp(prefix="smoke-"))
    if args.data_dir is not None:
        paths.use(args.data_dir)
    folder = None if args.smoke else launch.absolute(args.folder)
    if not args.smoke and not helpers.is_user_simulation() and _defer_to_running(folder):
        return 0
    db.init()
    language = i18n.startup_language(settings.get("ui.language"))
    i18n.init(language)                          # before any page is built
    os.environ[i18n.ENV_VAR] = language          # the window process inherits it (window_process.init_language)
    db.mark_interrupted_sessions()
    paste.prune_old()                      # pasted images older than 7 days (also without a new paste)
    app.native.window_args["min_size"] = (900, 600)
    register_pages()
    update.start(app)
    if args.smoke:
        return _smoke()
    if folder is not None:
        launch.remember(launch.open_folder(folder))     # the start screen opens it
    if not helpers.is_user_simulation():
        app.timer(1.0, _show_if_requested)
    # Closing the window: the application itself asks (list of sessions and unsaved files), not a system dialog.
    # Own title bar (title_bar.py): the system one is hidden, the window buttons are in the page's top bar.
    # `window_process.install` runs in the window subprocess; a module-level function, because `start_args` are pickled.
    app.native.start_args["func"] = window_process.install
    # Dropping a file on the terminal: in window mode NiceGUI listens to "drop" and reports full paths (one listener)
    app.native.on("drop", terminal_tab.on_native_drop)
    app.native.window_args["background_color"] = splash.BACKGROUND     # no white flash before the first page
    app.on_connect(lambda: splash.close())       # first page connection = the window is open, the splash closes
    app.on_shutdown(lambda: term_manager.get().terminate_all())    # PTY processes end on exit
    app.on_shutdown(lambda: chats.get().close_all())               # chats: write to the database, end Claude Code
    ui.run(native=True, reload=False, port=native.find_open_port(), title=DISPLAY_NAME, window_size=WINDOW_SIZE,
           reconnect_timeout=RECONNECT_S, language=i18n.quasar_language())
    return 0
