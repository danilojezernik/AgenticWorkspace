"""Reading the Windows clipboard (editor menu → Paste): fake user32/kernel32, the real clipboard is untouched."""
from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from agenticworkspace import win_clipboard


def _api(text: str | None = "a\r\nb", open_ok: bool = True):
    """Fake user32/kernel32 and call counters; `text=None` = no text on the clipboard."""
    buf = ctypes.create_unicode_buffer(text or "")
    calls = {"open": 0, "close": 0, "unlock": 0}

    def open_clipboard(_hwnd) -> int:
        calls["open"] += 1
        return 1 if open_ok else 0

    def close_clipboard() -> int:
        calls["close"] += 1
        return 1

    def unlock(_handle) -> int:
        calls["unlock"] += 1
        return 1

    user32 = SimpleNamespace(OpenClipboard=open_clipboard, CloseClipboard=close_clipboard,
                             IsClipboardFormatAvailable=lambda fmt: int(text is not None and fmt == 13),
                             GetClipboardData=lambda _fmt: 1234)
    kernel32 = SimpleNamespace(GlobalLock=lambda _h: ctypes.addressof(buf), GlobalUnlock=unlock)
    return user32, kernel32, calls


def test_reads_text() -> None:
    user32, kernel32, calls = _api("a\r\nb")
    assert win_clipboard.read_text(user32, kernel32) == "a\r\nb"
    assert calls["close"] == 1 and calls["unlock"] == 1


def test_no_text_returns_empty() -> None:
    user32, kernel32, calls = _api(None)
    assert win_clipboard.read_text(user32, kernel32) == ""
    assert calls["close"] == 1


def test_busy_clipboard_returns_none(monkeypatch) -> None:
    monkeypatch.setattr(win_clipboard.time, "sleep", lambda _s: None)
    user32, kernel32, calls = _api(open_ok=False)
    assert win_clipboard.read_text(user32, kernel32) is None
    assert calls["open"] > 1 and calls["close"] == 0


@pytest.mark.skipif(sys.platform != "win32", reason="le Windows")
def test_default_api_does_not_change_shared_windll() -> None:
    """Private DLL instances: `argtypes`/`restype` on `ctypes.windll` would change other modules' calls."""
    user32, kernel32 = win_clipboard._default_api()
    assert user32 is not ctypes.windll.user32 and kernel32 is not ctypes.windll.kernel32
    assert user32.GetClipboardData.restype is ctypes.c_void_p


def test_outside_windows_returns_none(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert win_clipboard.read_text() is None
