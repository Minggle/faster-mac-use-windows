# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows platform backend bundle builder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fmu.platform import PlatformBackend
from fmu.platform.windows.desktop import WindowsDesktopBackend
from fmu.platform.windows.guard import WindowsIntrusionProbe
from fmu.platform.windows.ipc import LoopbackTcpIPC, WindowsFileLock, default_windows_runtime_addr
from fmu.platform.windows.ocr import WindowsOcrBackend
from fmu.platform.windows.paths import WindowsBrowserPaths
from fmu.platform.windows.process import WindowsProcessInspector
from fmu.platform.windows.status import WindowsStatusNotifier

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def _windows_detached_popen_kwargs() -> dict[str, Any]:
    # Use CREATE_NO_WINDOW rather than DETACHED_PROCESS: DETACHED_PROCESS leaves
    # the child without any console, causing Windows 11 (with Windows Terminal
    # as default terminal) to pop up a visible console window when the venv
    # python.exe launcher or Playwright spawns child console processes.
    return {
        "creationflags": _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
        "close_fds": True,
    }


def build_windows_backend() -> PlatformBackend:
    return PlatformBackend(
        name="windows",
        desktop=WindowsDesktopBackend(),
        runtime_ipc=LoopbackTcpIPC(),
        intrusion_probe=WindowsIntrusionProbe(),
        process_inspector=WindowsProcessInspector(),
        ocr=WindowsOcrBackend(),
        browser_paths=WindowsBrowserPaths(),
        status_notifier=WindowsStatusNotifier(),
        desktop_factory=WindowsDesktopBackend,
        ipc_factory=LoopbackTcpIPC,
        lock_factory=lambda lock_path: WindowsFileLock(Path(lock_path)),
        runtime_addr_resolver=default_windows_runtime_addr,
        popen_kwargs_factory=_windows_detached_popen_kwargs,
    )
