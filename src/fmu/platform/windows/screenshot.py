# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Occluded background window screenshot capture via PrintWindow(PW_RENDERFULLCONTENT) + GDI32."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
from typing import Any

_RESERVED_DOS_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_ILLEGAL_WIN_CHARS = set('<>:"|?*')
_PW_RENDERFULLCONTENT = 2
_BI_RGB = 0
_DIB_RGB_COLORS = 0


def validate_screenshot_path(requested_path: str | None, *, pid: int = 0) -> Path:
    """Validate and resolve a Windows screenshot destination path without creating missing parent dirs."""
    if requested_path is None or not str(requested_path).strip():
        return Path(tempfile.gettempdir()) / f"fmu-app-screenshot-{pid}-{int(time.time() * 1000)}.png"

    raw = str(requested_path).strip()
    if any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"Invalid control character in screenshot path: {requested_path!r}")

    has_drive = len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":"
    tail = raw[2:] if has_drive else raw
    if any(ch in _ILLEGAL_WIN_CHARS for ch in tail):
        raise ValueError(f"Illegal Windows character in screenshot path: {requested_path!r}")

    for seg in tail.replace("\\", "/").split("/"):
        if not seg or seg in (".", ".."):
            continue
        cleaned = seg.rstrip(" .")
        if not cleaned:
            raise ValueError(f"Invalid empty path segment in screenshot path: {requested_path!r}")
        stem = cleaned.partition(".")[0].strip().rstrip(" .").upper()
        if stem in _RESERVED_DOS_NAMES:
            raise ValueError(
                f"Invalid reserved Windows device name {stem!r} in screenshot path: {requested_path!r}"
            )

    if has_drive and os.name != "nt":
        raise FileNotFoundError(f"Screenshot parent directory does not exist: {requested_path!r}")

    dest = Path(raw).expanduser()
    if not dest.parent.is_dir():
        raise FileNotFoundError(f"Screenshot parent directory does not exist: {dest.parent}")
    if dest.exists() and dest.is_dir():
        raise IsADirectoryError(f"Screenshot destination is a directory: {dest}")
    return dest


def get_window_bounds(hwnd: int) -> tuple[int, int, int, int]:
    """Return the full PrintWindow frame in physical screen pixels."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL

    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            raise OSError(ctypes.get_last_error(), f"GetWindowRect failed for hwnd={hwnd}")
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)


def capture_window_png(
    hwnd: int,
    requested_path: str | None = None,
    *,
    pid: int = 0,
) -> tuple[str, int, int]:
    """Capture an occluded (non-minimized) window to an opaque 24-bit RGB PNG without stealing focus."""
    import ctypes
    from ctypes import wintypes
    from PIL import Image

    if not hwnd or int(hwnd) <= 0:
        raise RuntimeError(f"Invalid window handle: {hwnd!r}")

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)  # type: ignore[attr-defined]

    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.GdiFlush.argtypes = []
    gdi32.GdiFlush.restype = wintypes.BOOL

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]

    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP

    hwnd_ptr = wintypes.HWND(int(hwnd))
    if not user32.IsWindow(hwnd_ptr):
        raise RuntimeError(f"Target window hwnd={hwnd} no longer exists")
    if user32.IsIconic(hwnd_ptr):
        raise RuntimeError(
            "Target window is minimized (IsIconic=True); background PrintWindow screenshot requires a "
            "non-minimized window and never restores minimized windows."
        )

    dest = validate_screenshot_path(requested_path, pid=pid)
    _x, _y, w, h = get_window_bounds(int(hwnd))
    if w <= 0 or h <= 0:
        raise RuntimeError(f"Target window hwnd={hwnd} has invalid dimensions {w}x{h}")

    # WM_PRINT renders in the target's own logical units. A DPI-unaware
    # application at 150% draws 480 pixels for a 720-pixel screen frame.
    # Capture at its native size, then map back to the physical UIA geometry.
    physical_size = (w, h)
    user32.GetWindowDpiAwarenessContext.argtypes = [wintypes.HWND]
    user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    target_context = user32.GetWindowDpiAwarenessContext(hwnd_ptr)
    previous_context = user32.SetThreadDpiAwarenessContext(target_context) if target_context else None

    hdc_win: Any = None
    hdc_mem: Any = None
    hbmp: Any = None
    old_obj: Any = None
    tmp_path: Path | None = None

    try:
        native_rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd_ptr, ctypes.byref(native_rect)):
            raise OSError(ctypes.get_last_error(), f"GetWindowRect failed for hwnd={hwnd}")
        w, h = native_rect.right - native_rect.left, native_rect.bottom - native_rect.top
        hdc_win = user32.GetWindowDC(hwnd_ptr)
        if not hdc_win:
            raise OSError(ctypes.get_last_error(), f"GetWindowDC failed for hwnd={hwnd}")

        hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
        if not hdc_mem:
            raise OSError(ctypes.get_last_error(), f"CreateCompatibleDC failed for hwnd={hwnd}")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # Top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = _BI_RGB
        bmi.bmiHeader.biSizeImage = w * h * 4

        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(
            hdc_win,
            ctypes.byref(bmi),
            _DIB_RGB_COLORS,
            ctypes.byref(bits_ptr),
            None,
            0,
        )
        if not hbmp or not bits_ptr.value:
            raise OSError(ctypes.get_last_error(), f"CreateDIBSection failed for {w}x{h}")

        old_obj = gdi32.SelectObject(hdc_mem, hbmp)

        ok = bool(user32.PrintWindow(hwnd_ptr, hdc_mem, _PW_RENDERFULLCONTENT))
        if not ok:
            ok = bool(user32.PrintWindow(hwnd_ptr, hdc_mem, 0))
        if not ok:
            raise RuntimeError(f"PrintWindow failed for hwnd={hwnd} ({w}x{h})")

        gdi32.GdiFlush()
        buf = ctypes.string_at(bits_ptr.value, w * h * 4)
        img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")
        if img.size != physical_size:
            img = img.resize(physical_size, Image.Resampling.LANCZOS)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(dest.parent),
            prefix=".fmu-shot-",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        img.save(tmp_path, format="PNG")
        os.replace(tmp_path, dest)
        tmp_path = None
        return str(dest), physical_size[0], physical_size[1]
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        if previous_context:
            user32.SetThreadDpiAwarenessContext(previous_context)
        if old_obj and hdc_mem:
            try:
                gdi32.SelectObject(hdc_mem, old_obj)
            except Exception:
                pass
        if hbmp:
            try:
                gdi32.DeleteObject(hbmp)
            except Exception:
                pass
        if hdc_mem:
            try:
                gdi32.DeleteDC(hdc_mem)
            except Exception:
                pass
        if hdc_win:
            try:
                user32.ReleaseDC(hwnd_ptr, hdc_win)
            except Exception:
                pass
