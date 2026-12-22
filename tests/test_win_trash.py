"""Windows Recycle Bin (tree menu → Delete): fake shell32/kernel32, the real Recycle Bin is untouched."""
from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from agenticworkspace import win_trash
from agenticworkspace.win_trash import SHFILEOPSTRUCTW


def _shell32(code: int = 0, aborted: bool = False):
    seen: dict = {}

    def operation(ptr) -> int:
        op = ctypes.cast(ptr, ctypes.POINTER(SHFILEOPSTRUCTW)).contents
        seen.update(func=op.wFunc, flags=op.fFlags, raw=ctypes.wstring_at(op.pFrom, len(seen["path"]) + 2),
                    to=op.pTo)
        if aborted:
            op.fAnyOperationsAborted = 1
        return code

    return SimpleNamespace(SHFileOperationW=operation), seen


def test_send_builds_structure() -> None:
    shell32, seen = _shell32()
    seen["path"] = r"C:\projekt\čšž a.txt"
    win_trash.send(seen["path"], shell32)
    # 0x4000 FOF_WANTNUKEWARNING: item too large or Recycle Bin off → Windows asks, never silently deletes for good
    assert seen["func"] == 3 and seen["flags"] == 0x4454 and not seen["to"]
    assert seen["raw"] == seen["path"] + "\0\0"


def test_send_error_and_abort() -> None:
    shell32, seen = _shell32(code=2)
    seen["path"] = r"C:\a"
    with pytest.raises(OSError, match=r"^Koš ni sprejel datoteke \(koda 0x2\)\.$"):
        win_trash.send(seen["path"], shell32)
    shell32, seen = _shell32(aborted=True)
    seen["path"] = r"C:\a"
    with pytest.raises(OSError, match="^Brisanje v Koš je bilo prekinjeno.$"):
        win_trash.send(seen["path"], shell32)


def test_available() -> None:
    calls: list[str] = []

    def kernel32(tip: int):
        return SimpleNamespace(GetDriveTypeW=lambda root: calls.append(root) or tip)

    assert win_trash.available(r"C:\projekt\a.txt", kernel32(3)) is True
    assert calls == ["C:\\"]
    assert win_trash.available(r"Z:\a", kernel32(4)) is False
    assert win_trash.available(r"E:\a", kernel32(2)) is False
    calls.clear()
    assert win_trash.available(r"\\strežnik\deljeno\a", kernel32(3)) is False
    assert win_trash.available(r"\\wsl.localhost\Ubuntu\home\a", kernel32(3)) is False
    assert calls == []


def test_outside_windows(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert win_trash.available(r"C:\a") is False
    with pytest.raises(OSError):
        win_trash.send(r"C:\a")
