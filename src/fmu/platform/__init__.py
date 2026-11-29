# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Single-point platform backend factory for Faster Mac Use."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sys
from typing import Any, Callable

from fmu.platform.base import (
    BrowserPaths,
    DesktopBackend,
    FileLock,
    IntrusionProbe,
    OcrBackend,
    ProcessInspector,
    RuntimeIPC,
    StatusNotifier,
    UnsupportedBackgroundControlError,
)


@dataclass(frozen=True)
class PlatformBackend:
    name: str
    desktop: DesktopBackend
    runtime_ipc: RuntimeIPC
    intrusion_probe: IntrusionProbe
    process_inspector: ProcessInspector
    ocr: OcrBackend
    browser_paths: BrowserPaths
    status_notifier: StatusNotifier
    desktop_factory: Callable[..., DesktopBackend]
    ipc_factory: Callable[[str | None], RuntimeIPC]
    lock_factory: Callable[[Path], FileLock]
    runtime_addr_resolver: Callable[[], str]
    popen_kwargs_factory: Callable[[], dict[str, Any]]

    def create_desktop(self, *, in_daemon: bool = False) -> DesktopBackend:
        return self.desktop_factory(in_daemon=in_daemon)

    def make_runtime_ipc(self, addr: str | None = None) -> RuntimeIPC:
        return self.ipc_factory(addr)

    def make_file_lock(self, lock_path: Path) -> FileLock:
        return self.lock_factory(lock_path)

    def default_runtime_addr(self) -> str:
        return self.runtime_addr_resolver()

    def detached_popen_kwargs(self) -> dict[str, Any]:
        return self.popen_kwargs_factory()


@lru_cache(maxsize=1)
def get_platform_backend() -> PlatformBackend:
    """Return the active platform backend bundle (single sys.platform dispatch point)."""
    if sys.platform == "darwin":
        from fmu.platform.macos import build_macos_backend

        return build_macos_backend()
    if sys.platform == "win32":
        from fmu.platform.windows import build_windows_backend

        return build_windows_backend()
    raise NotImplementedError(
        f"Unsupported platform {sys.platform!r}: Faster Mac Use supports macOS ('darwin') and Windows ('win32')."
    )


__all__ = [
    "PlatformBackend",
    "UnsupportedBackgroundControlError",
    "get_platform_backend",
]
