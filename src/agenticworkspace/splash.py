"""Splash: a small borderless window that shows right at startup — before the libraries and the server load.

Windows only and `ctypes` only (the module must not import anything heavy, or the image would be late). The window is a
system STATIC control with a PNG image (loaded by GDI+), runs in its own thread and closes with `close()` or by itself
after `MAX_S`. An error while showing it is silenced: the splash must never prevent the application from starting."""
from __future__ import annotations

import contextlib
import sys
import threading
import time
from pathlib import Path

BACKGROUND = "#26282c"           # frame of the Islands theme; the application window has the same until the page loads
MAX_S = 30.0                     # safeguard: the image does not stay on screen if startup gets stuck

_closed = threading.Event()
_thread: threading.Thread | None = None


def image_path() -> Path:
    """The image among the package resources — through `importlib.resources`, so it also works packaged (no path from
    `__file__`)."""
    from importlib.resources import files

    return Path(str(files("agenticworkspace") / "assets" / "splash.png"))


def show(image: Path | None = None) -> bool:
    """Shows the image (does not wait). False = not Windows, no image, or already shown."""
    global _thread
    if sys.platform != "win32" or _thread is not None:
        return False
    try:
        image = image or image_path()
    except Exception:            # package resources cannot be found: startup goes on without the image
        return False
    if not image.is_file():
        return False
    _closed.clear()
    _thread = threading.Thread(target=_run, args=(str(image),), name="splash", daemon=True)
    _thread.start()
    return True


def close() -> None:
    _closed.set()


def _run(path: str) -> None:
    with contextlib.suppress(Exception):     # without the image startup goes on normally
        _window(path)


def _window(path: str) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32")
    gdiplus = ctypes.WinDLL("gdiplus")

    class StartupInput(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint32), ("callback", ctypes.c_void_p),
                    ("no_thread", wintypes.BOOL), ("no_codecs", wintypes.BOOL)]

    gdiplus.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(StartupInput), ctypes.c_void_p]
    gdiplus.GdiplusShutdown.argtypes = [ctypes.c_size_t]
    gdiplus.GdipCreateBitmapFromFile.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    gdiplus.GdipGetImageWidth.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
    gdiplus.GdipGetImageHeight.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
    gdiplus.GdipCreateHBITMAPFromBitmap.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.HBITMAP), ctypes.c_uint32]
    gdiplus.GdipDisposeImage.argtypes = [ctypes.c_void_p]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UpdateWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                    wintypes.UINT]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]

    token = ctypes.c_size_t()
    if gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(StartupInput(1, None, False, False)), None) != 0:
        return
    hwnd = None
    bitmap_handle = wintypes.HBITMAP()
    try:
        image = ctypes.c_void_p()
        if gdiplus.GdipCreateBitmapFromFile(path, ctypes.byref(image)) != 0:
            return
        width, height = ctypes.c_uint(), ctypes.c_uint()
        gdiplus.GdipGetImageWidth(image, ctypes.byref(width))
        gdiplus.GdipGetImageHeight(image, ctypes.byref(height))
        argb = 0xFF000000 | int(BACKGROUND.lstrip("#"), 16)
        status = gdiplus.GdipCreateHBITMAPFromBitmap(image, ctypes.byref(bitmap_handle), argb)
        gdiplus.GdipDisposeImage(image)
        if status != 0:
            return
        x = max(0, (user32.GetSystemMetrics(0) - width.value) // 2)
        y = max(0, (user32.GetSystemMetrics(1) - height.value) // 2)
        ws_popup, ss_bitmap, ex_toolwindow, ex_topmost = 0x80000000, 0x0000000E, 0x00000080, 0x00000008
        hwnd = user32.CreateWindowExW(ex_toolwindow | ex_topmost, "STATIC", None, ws_popup | ss_bitmap,
                                      x, y, width.value, height.value, None, None, None, None)
        if not hwnd:
            return
        user32.SendMessageW(hwnd, 0x0172, 0, bitmap_handle.value or 0)        # STM_SETIMAGE, IMAGE_BITMAP
        try:                                                                  # Windows 11: rounded window corners
            corner = ctypes.c_int(2)
            ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(corner), 4)
        except (OSError, AttributeError):
            pass
        user32.ShowWindow(hwnd, 4)                                            # SW_SHOWNOACTIVATE: no focus stealing
        user32.UpdateWindow(hwnd)
        message = wintypes.MSG()
        deadline = time.monotonic() + MAX_S
        while not _closed.is_set() and time.monotonic() < deadline:
            while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):  # PM_REMOVE
                user32.DispatchMessageW(ctypes.byref(message))
            _closed.wait(0.03)
    finally:
        if hwnd:
            user32.DestroyWindow(hwnd)
        if bitmap_handle.value:
            gdi32.DeleteObject(bitmap_handle)
        gdiplus.GdiplusShutdown(token)
