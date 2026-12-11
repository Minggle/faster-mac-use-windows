# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Backward-compatible shim for the macOS Accessibility engine and stop-control exports."""

from __future__ import annotations

import subprocess
import threading
from typing import Any

from fmu.platform.macos.desktop import (
    DEFAULT_SOCK,
    PKG_DIR,
    ROOT,
    MacNativeEngine,
    _resolve_ax_binary,
)
from fmu.stop_control import (
    USER_STOPPED_ERROR,
    clear_user_stop,
    engage_user_stop,
    get_menubar_status,
    get_stop_file,
    highlight_target_window,
    interruptible_sleep,
    is_standalone_stop_control_code,
    is_standalone_stop_control_request,
    is_user_stopped,
    notify_menubar_status,
)

DEFAULT_STOP_FILE = "/tmp/fmu-stop.json"


def reap_process_in_background(
    proc: subprocess.Popen[Any],
    *,
    name: str = "fmu-child-reaper",
) -> threading.Thread:
    """Reap a detached child process on exit via a daemon thread so it never becomes a zombie."""

    def _reaper() -> None:
        try:
            proc.wait()
        except OSError:
            pass

    t = threading.Thread(target=_reaper, name=name, daemon=True)
    t.start()
    return t


__all__ = [
    "DEFAULT_SOCK",
    "DEFAULT_STOP_FILE",
    "PKG_DIR",
    "ROOT",
    "USER_STOPPED_ERROR",
    "MacNativeEngine",
    "_resolve_ax_binary",
    "clear_user_stop",
    "engage_user_stop",
    "get_menubar_status",
    "get_stop_file",
    "highlight_target_window",
    "interruptible_sleep",
    "is_standalone_stop_control_code",
    "is_standalone_stop_control_request",
    "is_user_stopped",
    "notify_menubar_status",
    "reap_process_in_background",
    "subprocess",
]
