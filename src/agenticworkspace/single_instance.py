"""One instance of the application. Windows: a named mutex `Local\\<APP_ID>` (the installer uses the same name to wait
for the application to close on update). A second launch asks the first one to show its window (a file in the data
folder), and can pass a project folder to open with it."""
from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path

ERROR_ALREADY_EXISTS = 183
SHOW_REQUEST = "show-window.request"
# A running instance of a version before the English names watches only this empty file (until it is restarted).
LEGACY_SHOW_REQUEST = "pokazi-okno.zahteva"  # sl-ok: old file name
MAX_REQUEST = 32_768                # a path; anything longer is not one
RETRIES = 5                         # request_show: the file is busy for a moment (Windows)
RETRY_S = 0.05

_held: dict[str, int] = {}          # mutex name -> handle (lives until the process ends)


def mutex_name(app_id: str) -> str:
    return f"Local\\{app_id}"


def acquire(app_id: str) -> bool:
    """True = this process is the only instance; False = the application is already running. The same process again →
    True."""
    name = mutex_name(app_id)
    if name in _held or sys.platform != "win32":
        return True
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:                  # the mutex cannot be created: run without protection against a double launch
        return True
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _held[name] = handle
    return True


def is_running(app_id: str) -> bool:
    """Whether an instance of the application is already running — only looks (does not create or take over the mutex).
    For early decisions at startup (splash); `acquire` decides who the only instance is."""
    if sys.platform != "win32" or mutex_name(app_id) in _held:
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenMutexW(0x00100000, False, mutex_name(app_id))      # SYNCHRONIZE
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def request_show(data_dir: Path, folder: str = "") -> bool:
    """Second launch: the first instance should show its window and, with `folder`, open it as a project. Written
    whole (a temporary file and a rename), so the first instance never reads half a path; a newer request wins.
    Windows denies the rename while the first instance (or an antivirus) has the file open: a few retries, then False
    (the second launch ends without a window — never with an error). An older first instance gets its own request
    (`LEGACY_SHOW_REQUEST`, without the folder)."""
    target = Path(data_dir) / SHOW_REQUEST
    temporary = target.with_name(f"{SHOW_REQUEST}.{os.getpid()}.tmp")
    try:
        temporary.write_text(folder, encoding="utf-8")
        for attempt in range(RETRIES):
            try:
                os.replace(temporary, target)
                with contextlib.suppress(OSError):
                    target.with_name(LEGACY_SHOW_REQUEST).touch()
                return True
            except PermissionError:
                if attempt < RETRIES - 1:
                    time.sleep(RETRY_S)
        return False
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def take_show_request(data_dir: Path) -> str | None:
    """First instance (timer): None = no request; "" = only show the window; otherwise the folder to open. The request
    is moved aside before it is read, so a second launch in between is not lost (it makes a new request). The request
    for an older instance goes too (it is the same request)."""
    target = Path(data_dir) / SHOW_REQUEST
    taken = target.with_name(f"{SHOW_REQUEST}.taken")
    with contextlib.suppress(OSError):
        target.with_name(LEGACY_SHOW_REQUEST).unlink(missing_ok=True)
    try:
        os.replace(target, taken)
    except OSError:
        return None
    try:
        return taken.read_text(encoding="utf-8", errors="replace")[:MAX_REQUEST].strip()
    except OSError:
        return ""
    finally:
        with contextlib.suppress(OSError):
            taken.unlink()
