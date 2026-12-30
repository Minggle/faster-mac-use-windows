# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Backward-compatible shim for the macOS Accessibility engine and stop-control exports."""

from __future__ import annotations

import subprocess

from fmu.platform.macos.desktop import (
    DEFAULT_SOCK,
    LIVE_SOCK,
    PKG_DIR,
    ROOT,
    MacNativeEngine,
    _atomic_copy_binary,
    _menubar_socket_path,
    _pid_alive,
    _pkill_daemon_pattern,
    _read_lock_pid,
    _resolve_ax_binary,
    _terminate_and_wait_pid,
    parse_menubar_ax_trusted,
    parse_menubar_fields,
    parse_menubar_pid,
    parse_menubar_screen_capture,
    request_accessibility_permission,
    request_screen_capture_permission,
)
from fmu.platform.macos.status import _send_status_update_persistent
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
    reap_process_in_background,
)
from fmu.telemetry import record_perf_event

DEFAULT_STOP_FILE = "/tmp/fmu-stop.json"

__all__ = [
    "DEFAULT_SOCK",
    "DEFAULT_STOP_FILE",
    "LIVE_SOCK",
    "PKG_DIR",
    "ROOT",
    "USER_STOPPED_ERROR",
    "MacNativeEngine",
    "_atomic_copy_binary",
    "_menubar_socket_path",
    "_pid_alive",
    "_pkill_daemon_pattern",
    "_read_lock_pid",
    "_resolve_ax_binary",
    "_send_status_update_persistent",
    "_terminate_and_wait_pid",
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
    "parse_menubar_ax_trusted",
    "parse_menubar_fields",
    "parse_menubar_pid",
    "parse_menubar_screen_capture",
    "reap_process_in_background",
    "record_perf_event",
    "request_accessibility_permission",
    "request_screen_capture_permission",
    "subprocess",
]
