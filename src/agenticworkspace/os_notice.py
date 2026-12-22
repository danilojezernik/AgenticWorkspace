"""Windows notification when the agent is waiting for you — in the window subprocess (`window_process.install`).

The server sends the notification to the page (`ui/workspace/attention.py`), the page hands it to the window
(`aw_notice`, `assets/windows.js`). The window shows it only when it is not in the foreground: a system notification
(WinForms `NotifyIcon`, no new dependency) and a flashing taskbar button (`FlashWindowEx`). Clicking the notification
brings up the window and reports the session key to the page (`window.awNotice.click`), which the server shows. Known
limitation: without an AUMID the notification's source is the process name (Python).
The module imports nothing heavy — it loads on its own in the subprocess."""
from __future__ import annotations

import contextlib
import json
import logging
import threading
from collections.abc import Callable
from typing import Any, Protocol

log = logging.getLogger(__name__)

CLICK_JS = "window.awNotice && window.awNotice.click({})"
INIT_WAIT_S = 20.0               # this long the window has to show
TITLE_MAX = 63                   # NotifyIcon limits: BalloonTipTitle, BalloonTipText
TEXT_MAX = 255
SHOW_MS = 8000
HIDE_AFTER_MS = 4000             # the tray icon disappears this long after the notification shows
APP_NAME = "AgenticWorkspace"
FLASHW_TRAY = 0x2                # flashes the taskbar button …
FLASHW_TIMERNOFG = 0xC           # … until the window comes to the foreground
GA_ROOTOWNER = 3
SW_RESTORE = 9


class Native(Protocol):
    on_click: Callable[[str], None] | None

    def prepare(self, window: Any) -> bool: ...
    def foreground(self) -> bool: ...
    def show(self, title: str, text: str, key: str) -> None: ...
    def bring_front(self) -> None: ...


class Notices:
    def __init__(self, window: Any, native: Native) -> None:
        self.window = window
        self.native = native

    def install(self) -> bool:
        """True = the page gets `aw_notice`; without the environment (not Windows, the window never showed) there are no
        notices."""
        if not self.native.prepare(self.window):
            return False
        self.native.on_click = self.on_click

        def aw_notice(title: str, body: str, key: str) -> bool:
            """True = the notification was shown; a window in the foreground does not need it."""
            if self.native.foreground():
                return False
            self.native.show(str(title)[:TITLE_MAX], str(body)[:TEXT_MAX], str(key))
            return True

        self.window.expose(aw_notice)
        return True

    def on_click(self, key: str) -> None:
        """Not on the window thread: `evaluate_js` would hang there."""
        self.native.bring_front()
        # `run_js` does not wait for the result (like title_bar.TitleBar._send)
        run = getattr(self.window, "run_js", None) or self.window.evaluate_js
        with contextlib.suppress(Exception):     # the page is not loaded or the window is going away
            run(CLICK_JS.format(json.dumps(key)))


class Win32Notice:
    """NotifyIcon and FlashWindowEx; everything that touches the form runs on the window thread
    (`Invoke`/`BeginInvoke`)."""

    def __init__(self) -> None:
        self.on_click: Callable[[str], None] | None = None
        self.hwnd = 0
        self._form: Any = None
        self._icon: Any = None
        self._timer: Any = None
        self._key = ""
        self._user32: Any = None

    def prepare(self, window: Any) -> bool:
        import sys
        if sys.platform != "win32" or not window.events.shown.wait(INIT_WAIT_S):
            return False
        # pythonnet: already loaded in the window subprocess
        from System import Action

        form = window.native

        def on_ui() -> None:
            self.hwnd = int(form.Handle.ToInt64())
            form.FormClosed += self.dispose      # on the window thread: the icon leaves the tray with the window

        form.Invoke(Action(on_ui))
        self._form = form
        return bool(self.hwnd)

    def _on_ui(self, body: Callable[[], None]) -> None:
        """The body on the window thread; an exception there must not reach WinForms (a dialog or a crash)."""
        from System import Action

        def guarded() -> None:
            try:
                body()
            except Exception:
                log.exception("Windows notification failed")

        with contextlib.suppress(Exception):     # the window is closing
            self._form.BeginInvoke(Action(guarded))

    def _api(self) -> Any:
        if self._user32 is None:
            import ctypes
            from ctypes import wintypes

            u = ctypes.WinDLL("user32", use_last_error=True)
            u.GetForegroundWindow.restype = wintypes.HWND
            u.GetAncestor.restype = wintypes.HWND
            u.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            u.IsIconic.argtypes = [wintypes.HWND]
            u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            self._user32 = u
        return self._user32

    def foreground(self) -> bool:
        """It is in front also when its own dialog has the focus (folder picker …)."""
        u = self._api()
        fg = u.GetForegroundWindow()
        return bool(fg) and (u.GetAncestor(fg, GA_ROOTOWNER) or fg) == self.hwnd

    def show(self, title: str, text: str, key: str) -> None:
        def on_ui() -> None:
            from System.Windows.Forms import ToolTipIcon

            self._key = key
            icon = self._notify_icon()
            icon.Visible = True
            # NotifyIcon rejects empty text (ArgumentException)
            icon.ShowBalloonTip(SHOW_MS, title, text or title or APP_NAME, ToolTipIcon.Info)
            self._timer.Stop()                   # a new notification: the icon stays for the whole time it is shown
            self._timer.Start()
            self._flash()

        self._on_ui(on_ui)

    def _notify_icon(self) -> Any:
        if self._icon is None:
            from System.Drawing import SystemIcons
            from System.Windows.Forms import NotifyIcon, Timer

            icon = NotifyIcon()
            icon.Icon = self._form.Icon or SystemIcons.Application
            icon.Text = APP_NAME
            icon.BalloonTipClicked += self._clicked
            # tray icon only while the notification lives — a timer, not `BalloonTipClosed`: closing the
            # previous notification would hide the new one, and with notifications turned off it never comes
            timer = Timer()
            timer.Interval = SHOW_MS + HIDE_AFTER_MS
            timer.Tick += self._hide
            self._icon, self._timer = icon, timer
        return self._icon

    def _clicked(self, _sender: Any = None, _args: Any = None) -> None:
        self._hide()
        if self.on_click is not None and self._key:
            threading.Thread(target=self.on_click, args=(self._key,), daemon=True).start()

    def _hide(self, _sender: Any = None, _args: Any = None) -> None:
        with contextlib.suppress(Exception):
            self._timer.Stop()
            self._icon.Visible = False

    def _flash(self) -> None:
        import ctypes
        from ctypes import wintypes

        class FLASHWINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

        info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), self.hwnd, FLASHW_TRAY | FLASHW_TIMERNOFG, 0, 0)
        self._api().FlashWindowEx(ctypes.byref(info))

    def bring_front(self) -> None:
        def on_ui() -> None:
            u = self._api()
            if u.IsIconic(self.hwnd):
                u.ShowWindow(self.hwnd, SW_RESTORE)     # restores the previous state (also maximized)
            self._form.Activate()

        self._on_ui(on_ui)

    def dispose(self, *_args: Any) -> None:
        """On `FormClosed` (window thread)."""
        for part in (self._timer, self._icon):
            if part is not None:
                with contextlib.suppress(Exception):
                    part.Dispose()
        self._icon = self._timer = None


def install(window: Any) -> bool:
    try:
        return Notices(window, Win32Notice()).install()
    except Exception:
        log.exception("Windows notifications are not available")
        return False
