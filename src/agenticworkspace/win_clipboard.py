"""Reading text from the Windows clipboard (editor menu → Paste).

The browser's `navigator.clipboard.readText` is not reliable in WebView2 (it asks for permission or refuses), so the
server reads the clipboard itself through the Windows API."""
from __future__ import annotations

import ctypes
import sys
import time

CF_UNICODETEXT = 13
_TRIES = 5                  # another program may have the clipboard open for a moment
_PAUSE = 0.02


def _default_api():
    # private instances: `argtypes`/`restype` on the shared `ctypes.windll` would change other modules' calls
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    # 64-bit handles: without this ctypes cuts the returned value to 32 bits
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    return user32, kernel32


def read_text(user32=None, kernel32=None) -> str | None:
    """Text from the clipboard; `""` = no text on the clipboard, `None` = the clipboard is not available (not Windows,
    busy, API error). `user32`/`kernel32` are for tests."""
    if user32 is None or kernel32 is None:
        if sys.platform != "win32":
            return None
        try:
            user32, kernel32 = _default_api()
        except (AttributeError, OSError):
            return None
    try:
        for attempt in range(_TRIES):
            if user32.OpenClipboard(None):
                break
            if attempt < _TRIES - 1:
                time.sleep(_PAUSE)
        else:
            return None
        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return ""
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except OSError:
        return None
