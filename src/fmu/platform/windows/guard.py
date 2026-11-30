# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows IntrusionProbe using lazy user32/kernel32 Win32 APIs."""

from __future__ import annotations

import ctypes
from pathlib import Path
import time

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class WindowsIntrusionProbe:
    """Win32 cursor, 32-bit wrap-safe input idle time, and foreground window probe."""

    def cursor_position(self) -> tuple[float, float] | None:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        # GetCursorPos is DPI-virtualized. UIA initializes per-monitor awareness
        # lazily, which otherwise looks like a physical jump on scaled displays.
        user32.GetPhysicalCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        user32.GetPhysicalCursorPos.restype = wt.BOOL
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            pt = wt.POINT()
            if not user32.GetPhysicalCursorPos(ctypes.byref(pt)):
                return None
            return (float(pt.x), float(pt.y))
        finally:
            if previous:
                user32.SetThreadDpiAwarenessContext(previous)

    def seconds_since_last_physical_input(self) -> float | None:
        import ctypes.wintypes as wt

        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        tick = int(kernel32.GetTickCount())
        idle_ms = (tick - int(lii.dwTime)) & 0xFFFFFFFF
        return idle_ms / 1000.0

    def frontmost_app_identity(self) -> str | None:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wt.HWND
        user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        user32.GetWindowThreadProcessId.restype = wt.DWORD
        kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel32.OpenProcess.restype = wt.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL

        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            time.sleep(0.005)
            hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return None

        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return f"hwnd:{hwnd}"

        exe_name = ""
        hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if hproc:
            try:
                buf_len = wt.DWORD(512)
                buf = ctypes.create_unicode_buffer(buf_len.value)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len)):
                    exe_name = Path(buf.value).name.lower()
            finally:
                kernel32.CloseHandle(hproc)
        return f"{pid.value}:{exe_name}:hwnd:{hwnd}" if exe_name else f"pid:{pid.value}:hwnd:{hwnd}"
