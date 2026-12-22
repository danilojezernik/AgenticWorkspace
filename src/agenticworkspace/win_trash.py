"""Windows Recycle Bin (tree menu → Delete): `SHFileOperationW` with `FOF_ALLOWUNDO`, and whether the Recycle Bin is
available for a path.

Private DLL instances (`ctypes.WinDLL`), so the `argtypes`/`restype` settings do not affect other modules."""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

from agenticworkspace.i18n import t

FO_DELETE = 3
FOF_SILENT = 0x4
FOF_NOCONFIRMATION = 0x10
FOF_ALLOWUNDO = 0x40
FOF_NOERRORUI = 0x400
FOF_WANTNUKEWARNING = 0x4000    # item too large or Recycle Bin off: Windows asks, never silently deletes for good
FLAGS = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
DRIVE_FIXED = 3


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", ctypes.c_void_p),         # list of paths, each with a NUL, plus one more NUL at the end
        ("pTo", ctypes.c_void_p),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _shell32():
    dll = ctypes.WinDLL("shell32")
    dll.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    dll.SHFileOperationW.restype = ctypes.c_int
    return dll


def _kernel32():
    dll = ctypes.WinDLL("kernel32")
    dll.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    dll.GetDriveTypeW.restype = wintypes.UINT
    return dll


def available(path: str, kernel32=None) -> bool:
    """The Recycle Bin exists only on a local fixed drive; network drives, USB and UNC paths (WSL too) have none."""
    if path.startswith(("\\\\", "//")):
        return False
    if kernel32 is None:
        if sys.platform != "win32":
            return False
        try:
            kernel32 = _kernel32()
        except (AttributeError, OSError):
            return False
    drive = os.path.splitdrive(path)[0]
    return bool(drive) and kernel32.GetDriveTypeW(drive + "\\") == DRIVE_FIXED


def send(path: str, shell32=None) -> None:
    """Moves a file or folder (absolute path) to the Recycle Bin without Explorer windows; failure → `OSError`."""
    if shell32 is None:
        if sys.platform != "win32":
            raise OSError(t("trash.unavailable"))
        shell32 = _shell32()
    paths = ctypes.create_unicode_buffer(path + "\0")       # the buffer adds the last NUL
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.addressof(paths)
    op.fFlags = FLAGS
    code = shell32.SHFileOperationW(ctypes.pointer(op))
    if code:
        raise OSError(t("trash.refused", code=f"{code:#x}"))
    if op.fAnyOperationsAborted:
        raise OSError(t("trash.aborted"))
