"""The application window on Windows: opacity of the whole window (layered window, `SetLayeredWindowAttributes`).

pywebview `transparent=True` does not show the desktop on Windows (Studio test 2026-10-29: the window stays one
solid color) — so the see-through background is made with window opacity. The text is see-through too: bold font,
good contrast. The NiceGUI window runs in a subprocess, so it is found by its title (`ui.run(title=DISPLAY_NAME)`)."""
from __future__ import annotations

import sys
from typing import Any

from agenticworkspace import DISPLAY_NAME

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x2
MIN_PERCENT = 10                 # a fully transparent window would "get lost"


def _user32() -> Any:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
    return user32


def set_opacity(percent: int, *, title: str = DISPLAY_NAME, user32: Any | None = None) -> bool:
    """Opacity of window `title` in percent (10–100; 100 = opaque). False = the window is not there (yet) or not
    Windows — call it when the window is open (e.g. from `app.timer` or when shown)."""
    if user32 is None:
        if sys.platform != "win32":
            return False
        user32 = _user32()
    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False
    alpha = round(255 * max(MIN_PERCENT, min(100, int(percent))) / 100)
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
    return bool(user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA))
