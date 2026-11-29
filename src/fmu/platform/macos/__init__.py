# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS platform backend bundle builder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fmu.platform import PlatformBackend
from fmu.platform.macos.desktop import MacNativeEngine
from fmu.platform.macos.guard import MacIntrusionProbe
from fmu.platform.macos.ipc import FlockFileLock, UnixSocketIPC, default_macos_runtime_addr
from fmu.platform.macos.ocr import MacOcrBackend
from fmu.platform.macos.paths import MacBrowserPaths
from fmu.platform.macos.process import MacProcessInspector
from fmu.platform.macos.status import MacStatusNotifier


def _macos_detached_popen_kwargs() -> dict[str, Any]:
    return {"start_new_session": True, "close_fds": True}


def build_macos_backend() -> PlatformBackend:
    return PlatformBackend(
        name="macos",
        desktop=MacNativeEngine(),
        runtime_ipc=UnixSocketIPC(),
        intrusion_probe=MacIntrusionProbe(),
        process_inspector=MacProcessInspector(),
        ocr=MacOcrBackend(),
        browser_paths=MacBrowserPaths(),
        status_notifier=MacStatusNotifier(),
        desktop_factory=lambda *, in_daemon=False: MacNativeEngine(in_daemon=in_daemon),
        ipc_factory=lambda addr=None: UnixSocketIPC(addr),
        lock_factory=lambda lock_path: FlockFileLock(Path(lock_path)),
        runtime_addr_resolver=default_macos_runtime_addr,
        popen_kwargs_factory=_macos_detached_popen_kwargs,
    )
