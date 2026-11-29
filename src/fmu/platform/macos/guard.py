# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS IntrusionProbe using lazy CoreGraphics CGEvent + lsappinfo."""

from __future__ import annotations

import ctypes
from functools import lru_cache
import subprocess


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_kCGEventSourceStateHIDSystemState = 1
_kCGEventLeftMouseDown = 1
_kCGEventRightMouseDown = 3
_kCGEventMouseMoved = 5
_kCGEventLeftMouseDragged = 6
_kCGEventKeyDown = 10
_kCGEventFlagsChanged = 12


@lru_cache(maxsize=1)
def _cg_lib() -> ctypes.CDLL:
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cg.CGEventCreate.argtypes = [ctypes.c_void_p]
    cg.CGEventCreate.restype = ctypes.c_void_p
    cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
    cg.CGEventGetLocation.restype = _CGPoint
    cg.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CFRelease.restype = None
    cg.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    cg.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
    return cg


class MacIntrusionProbe:
    """macOS cursor, HID input idle time, and frontmost application probe."""

    def cursor_position(self) -> tuple[float, float] | None:
        cg = _cg_lib()
        ev = cg.CGEventCreate(None)
        if not ev:
            return None
        try:
            pt = cg.CGEventGetLocation(ev)
            return (float(pt.x), float(pt.y))
        finally:
            cg.CFRelease(ev)

    def seconds_since_last_pointer_input(self) -> float | None:
        cg = _cg_lib()
        t_move = float(cg.CGEventSourceSecondsSinceLastEventType(_kCGEventSourceStateHIDSystemState, _kCGEventMouseMoved))
        t_drag = float(cg.CGEventSourceSecondsSinceLastEventType(_kCGEventSourceStateHIDSystemState, _kCGEventLeftMouseDragged))
        return min(t_move, t_drag)

    def seconds_since_last_physical_input(self) -> float | None:
        cg = _cg_lib()
        events = (
            _kCGEventLeftMouseDown,
            _kCGEventRightMouseDown,
            _kCGEventMouseMoved,
            _kCGEventLeftMouseDragged,
            _kCGEventKeyDown,
            _kCGEventFlagsChanged,
        )
        return min(
            float(cg.CGEventSourceSecondsSinceLastEventType(_kCGEventSourceStateHIDSystemState, ev))
            for ev in events
        )

    def frontmost_app_identity(self) -> str | None:
        try:
            val = subprocess.check_output(["/usr/bin/lsappinfo", "front"], text=True, timeout=0.5).strip()
            return val or None
        except (subprocess.SubprocessError, OSError):
            return None
