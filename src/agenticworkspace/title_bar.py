"""Own window title bar (Windows, after JetBrains): the system bar is hidden, its role is taken over by the page's top
bar (`.aw-title`) with buttons — ☐ ✕.

Runs in the window subprocess (like `close_guard`) and imports nothing heavy. Three parts:
1. WebView2 `IsNonClientRegionSupportEnabled`: CSS `app-region: drag` on the top bar works like a real title bar
   (dragging, double click = maximize, snapping to a screen edge). The setting applies from the NEXT navigation, so
   `WebView2Patch` turns it on in the pywebview handler right before the first page. Navigating again after turning
   it on would interrupt loading the first page (NiceGUI: "Vue failed to load", sometimes an empty page) — so it
   does not.
2. Window procedure: `WM_NCCALCSIZE` cuts off only the system bar — the sizing borders (left, right, bottom), the
   shadow and the rounded corners stay. The top edge is a thin strip in the page that calls `aw_titlebar_edge`
   (`WM_NCLBUTTONDOWN`).
3. The buttons in the page call exposed functions; × goes through `close_guard` (`window.destroy` triggers "closing").

If any step fails (not Windows, older WebView2, the window was created before the pywebview patch), the window does
not change: the system bar stays, the functions are not exposed and the page does not show the buttons
(`assets/windows.js`) — the window is never left without buttons to close it."""
from __future__ import annotations

import contextlib
import importlib
import json
import logging
import queue
import threading
from collections.abc import Callable
from typing import Any, Protocol

log = logging.getLogger(__name__)

EDGES = {"top": 12, "top-left": 13, "top-right": 14}   # HTTOP, HTTOPLEFT, HTTOPRIGHT
READY_JS = "window.awTitleBar && window.awTitleBar.check()"
STATE_JS = "window.awTitleBar && window.awTitleBar.state({})"
ACTIVE_JS = "window.awTitleBar && window.awTitleBar.active({})"
INIT_WAIT_S = 20.0               # this long WebView2 has to initialize, otherwise the system bar stays

WM_ACTIVATE = 0x0006
WM_WINDOWPOSCHANGING = 0x0046
WM_WINDOWPOSCHANGED = 0x0047
WM_NCCALCSIZE = 0x0083
WM_NCLBUTTONDOWN = 0x00A1
GWLP_WNDPROC = -4
SWP_NOSIZE = 0x0001
SWP_REFRAME = 0x0020 | 0x0002 | 0x0001 | 0x0004   # SWP_FRAMECHANGED | NOMOVE | NOSIZE | NOZORDER
SM_CYSIZEFRAME = 33
SM_CXPADDEDBORDER = 92


class Native(Protocol):
    on_active: Callable[[bool], None] | None

    def prepare(self, window: Any) -> bool: ...
    def is_zoomed(self) -> bool: ...
    def is_active(self) -> bool: ...
    def start_resize(self, hit: int) -> None: ...


class TitleBar:
    def __init__(self, window: Any, native: Native) -> None:
        self.window = window
        self.native = native
        self._zoomed: bool | None = None
        self._lock = threading.Lock()

    def install(self) -> bool:
        """True = the system bar is hidden and the page gets the `aw_titlebar_*` functions."""
        self.native.on_active = self.on_active
        if not self.native.prepare(self.window):
            self.native.on_active = None
            return False

        def aw_titlebar_minimize() -> None:
            self.window.minimize()

        def aw_titlebar_maximize() -> bool:
            if self.native.is_zoomed():
                self.window.restore()
                return False
            self.window.maximize()
            return True

        def aw_titlebar_state() -> dict:
            return {"maximized": self.native.is_zoomed(), "active": self.native.is_active()}

        def aw_titlebar_edge(edge: str) -> None:
            hit = EDGES.get(edge)
            if hit is not None and not self.native.is_zoomed():
                self.native.start_resize(hit)

        def aw_titlebar_close() -> None:
            self.window.destroy()                # triggers "closing" → close_guard asks the page

        self.window.expose(aw_titlebar_minimize, aw_titlebar_maximize, aw_titlebar_state, aw_titlebar_edge,
                           aw_titlebar_close)
        self.window.events.resized += self.on_resized
        self._send(READY_JS)                     # a page loaded before exposing shows the buttons
        return True

    def on_resized(self, *_size: Any) -> None:
        """Maximized ↔ restored also without the button (double click, snap, Win+↑): the ☐ icon changes."""
        with self._lock:                         # each "resized" has its own thread: reading and sending in order
            zoomed = self.native.is_zoomed()
            if zoomed == self._zoomed:
                return
            self._zoomed = zoomed
            self._send(STATE_JS.format(json.dumps({"maximized": zoomed})))

    def on_active(self, active: bool) -> None:
        """Window in the background: the bar is paler, like the system one (`WM_ACTIVATE`, not the page's `blur` — that
        also fires on a click on the drag bar)."""
        self._send(ACTIVE_JS.format(json.dumps(active)))

    def _send(self, js: str) -> None:
        # `run_js` does not wait for the result: `evaluate_js` could hang during navigation with no deadline
        run = getattr(self.window, "run_js", None) or self.window.evaluate_js
        with contextlib.suppress(Exception):     # the page is not loaded or the window is going away
            run(js)


class WebView2Patch:
    """Turns on `IsNonClientRegionSupportEnabled` before the first page: wraps `EdgeChrome.on_webview_ready`
    (pywebview), which at the end of WebView2 initialization sets `Settings` and loads the page. The handler is bound in
    `EdgeChrome.__init__`, so `apply` must run before pywebview creates the window — `window_process.install` calls it
    first (pywebview `start` starts our thread right before `create_window`). `constructed` tells whether the window was
    created AFTER wrapping."""

    MODULE = "webview.platforms.edgechromium"

    def __init__(self) -> None:
        self.applied = False
        self.constructed = threading.Event()
        self.ready = threading.Event()
        self.enabled = False

    def apply(self) -> bool:
        """Never raises: an error (another engine, another pywebview version) keeps the system bar and must not stop the
        window thread before the close guard is installed."""
        if self.applied:
            return True
        try:
            return self._apply()
        except Exception:
            log.exception("WebView2 could not be prepared; keeping the system title bar")
            return False

    def _apply(self) -> bool:
        try:
            cls = importlib.import_module(self.MODULE).EdgeChrome
        except Exception:                        # another engine (CEF, MSHTML) or not Windows
            return False
        init, ready, patch = cls.__init__, cls.on_webview_ready, self

        def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
            init(self, *args, **kwargs)
            patch.constructed.set()

        def on_webview_ready(self: Any, sender: Any, args: Any) -> Any:
            try:
                if args.IsSuccess:
                    sender.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
                    patch.enabled = True
            except Exception:                    # WebView2 before 1.0.2420 (Edge 120) lacks the setting
                log.exception("WebView2 without drag regions; keeping the system title bar")
            finally:
                patch.ready.set()
            return ready(self, sender, args)     # pywebview then loads the first page

        # the handler first, then __init__: a window made between the two assignments is not "after wrapping"
        cls.on_webview_ready = on_webview_ready
        cls.__init__ = __init__
        self.applied = True
        return True


PATCH = WebView2Patch()


class Win32:
    """WinForms + WebView2 window (pywebview `edgechromium`)."""

    def __init__(self, patch: WebView2Patch = PATCH) -> None:
        self.patch = patch
        self.hwnd = 0
        self.on_active: Callable[[bool], None] | None = None
        self._activations: queue.SimpleQueue[bool] = queue.SimpleQueue()
        self._proc: Any = None                   # the ctypes callback must live as long as the window
        self._old: Any = None
        self._user32: Any = None

    def prepare(self, window: Any) -> bool:
        import sys
        if sys.platform != "win32" or not self.patch.applied:
            return False
        if not window.events.shown.wait(INIT_WAIT_S) or not self.patch.constructed.is_set():
            return False                         # the window was created before wrapping: the bar stays the system one
        # pythonnet: already loaded in the window subprocess
        from System import Action

        form = window.native

        def on_ui() -> None:                     # the hook and the window procedure only on the window thread
            self.hwnd = int(form.Handle.ToInt64())
            self._subclass()

        try:
            form.Invoke(Action(on_ui))           # right when shown, so the system bar does not flash for long
        except Exception:
            log.exception("custom title bar not possible; keeping the system one")
            return False
        if self.patch.ready.wait(INIT_WAIT_S) and self.patch.enabled:
            return True
        try:
            form.Invoke(Action(self._unsubclass))   # without drag regions the window could not be moved
        except Exception:
            log.exception("could not restore the system title bar")
        return False

    def _api(self) -> Any:
        if self._user32 is None:
            import ctypes
            from ctypes import wintypes

            u = ctypes.WinDLL("user32", use_last_error=True)
            u.GetWindowLongPtrW.restype = ctypes.c_void_p
            u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u.SetWindowLongPtrW.restype = ctypes.c_void_p
            u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
            u.CallWindowProcW.restype = ctypes.c_ssize_t
            u.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                          wintypes.LPARAM]
            u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, wintypes.UINT]
            u.IsZoomed.argtypes = [wintypes.HWND]
            u.IsIconic.argtypes = [wintypes.HWND]
            u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            u.GetDpiForWindow.argtypes = [wintypes.HWND]
            u.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]
            u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.GetForegroundWindow.restype = wintypes.HWND
            u.GetAsyncKeyState.restype = ctypes.c_short
            u.GetAsyncKeyState.argtypes = [ctypes.c_int]
            self._user32 = u
        return self._user32

    def _state(self, hwnd: int) -> str:
        u = self._api()
        return "zoomed" if u.IsZoomed(hwnd) else "iconic" if u.IsIconic(hwnd) else "normal"

    def _subclass(self) -> None:
        """On the window thread: cuts off the system bar, the sizing borders stay."""
        import ctypes
        from ctypes import wintypes

        u = self._api()
        hwnd = self.hwnd
        old = u.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)
        if not old:
            raise OSError("could not read the window procedure")
        proto = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        st: dict[str, Any] = {"prev": self._state(hwnd), "keep": None}

        class window_pos(ctypes.Structure):     # noqa: N801 — WINDOWPOS
            _fields_ = [("hwnd", wintypes.HWND), ("after", wintypes.HWND), ("x", ctypes.c_int), ("y", ctypes.c_int),
                        ("cx", ctypes.c_int), ("cy", ctypes.c_int), ("flags", wintypes.UINT)]

        def proc(h: int, msg: int, wp: int, lp: int) -> int:
            try:
                return handle(h, msg, wp, lp)
            except Exception:                    # ctypes callback: an error must not swallow the message
                log.exception("window procedure")
                return u.CallWindowProcW(old, h, msg, wp, lp)

        def handle(h: int, msg: int, wp: int, lp: int) -> int:
            if msg == WM_WINDOWPOSCHANGED:
                # On maximize/minimize WinForms stores the inner size and on restore turns it into a window WITH
                # the system bar (+31 px on every cycle). The size the window has just got from Windows stays while
                # this message is handled.
                now = self._state(h)
                if st["prev"] != "normal" and now == "normal":
                    r = wintypes.RECT()
                    u.GetWindowRect(h, ctypes.byref(r))
                    st["keep"] = (r.right - r.left, r.bottom - r.top)
                st["prev"] = now
                try:
                    return u.CallWindowProcW(old, h, msg, wp, lp)
                finally:
                    st["keep"] = None
            if msg == WM_WINDOWPOSCHANGING and st["keep"] is not None:
                pos = ctypes.cast(lp, ctypes.POINTER(window_pos)).contents
                if not pos.flags & SWP_NOSIZE:
                    pos.cx, pos.cy = st["keep"]
            if msg == WM_NCCALCSIZE and wp:
                rect = ctypes.cast(lp, ctypes.POINTER(wintypes.RECT)).contents
                top = rect.top
                res = u.CallWindowProcW(old, h, msg, wp, lp)
                rect.top = top                   # left, right, bottom keep the system frame
                if u.IsZoomed(h):                # a maximized window reaches past the screen by the frame thickness
                    dpi = u.GetDpiForWindow(h)
                    rect.top += u.GetSystemMetricsForDpi(SM_CYSIZEFRAME, dpi) + \
                        u.GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi)
                return res
            if msg == WM_ACTIVATE:
                self._activations.put(bool(wp & 0xFFFF))     # the window thread must not wait for the page
            return u.CallWindowProcW(old, h, msg, wp, lp)

        self._proc = proto(proc)
        if not u.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p)):
            raise OSError("could not replace the window procedure")
        self._old = old
        threading.Thread(target=self._forward_activations, daemon=True).start()
        u.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_REFRAME)

    def _unsubclass(self) -> None:
        if self._old:
            u = self._api()
            u.SetWindowLongPtrW(self.hwnd, GWLP_WNDPROC, self._old)
            u.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, SWP_REFRAME)
            self._old = None

    def _forward_activations(self) -> None:
        """Foreground / background in order, in one thread (the last state wins)."""
        while True:
            active = self._activations.get()
            if self.on_active is not None:
                with contextlib.suppress(Exception):
                    self.on_active(active)

    def is_zoomed(self) -> bool:
        return bool(self.hwnd) and bool(self._api().IsZoomed(self.hwnd))

    def is_active(self) -> bool:
        return not self.hwnd or self._api().GetForegroundWindow() == self.hwnd

    def start_resize(self, hit: int) -> None:
        """Resizing from the top edge: the system takes over the mouse as if the frame had been clicked. Only while the
        button is still pressed (the call from the page arrives with a delay) — otherwise resizing would "hang" until
        the next click."""
        import ctypes
        from ctypes import wintypes

        u = self._api()
        button = 0x02 if u.GetSystemMetrics(23) else 0x01     # SM_SWAPBUTTON: physical button for logical left
        if not u.GetAsyncKeyState(button) & 0x8000:
            return
        pt = wintypes.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.ReleaseCapture()
        u.PostMessageW(self.hwnd, WM_NCLBUTTONDOWN, hit, (pt.y & 0xFFFF) << 16 | (pt.x & 0xFFFF))


def install(window: Any) -> bool:
    try:
        return TitleBar(window, Win32()).install()
    except Exception:
        log.exception("custom title bar not possible; keeping the system one")
        return False
