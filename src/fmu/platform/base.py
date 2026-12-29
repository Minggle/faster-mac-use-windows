# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Platform abstraction protocols, error types, and IPC endpoint contracts for Faster Mac Use."""

from __future__ import annotations

from pathlib import Path
import socket
import threading
from typing import Any, Callable, Protocol

DEFAULT_MACOS_RUNTIME_SOCK = "/tmp/fmu-runtime.sock"
DEFAULT_WINDOWS_RUNTIME_ADDR = "127.0.0.1:19223"


class UnsupportedBackgroundControlError(RuntimeError):
    """Raised when a native control does not support background UIA patterns or safe background window messages."""


class RuntimeNotConnectedError(ConnectionError):
    """Raised by RuntimeIPC.request when the client could not establish a connection to a running daemon."""


class DesktopBackend(Protocol):
    @property
    def bounds_agents(self) -> set[str] | frozenset[str]: ...

    def execute(self, req: dict[str, Any]) -> str: ...

    def reset(self, bounds_agents: set[str] | None = None) -> str | None: ...

    def shutdown(self) -> None: ...


class RuntimeIPC(Protocol):
    bridge_name: str
    target_label: str

    def spawn_lock_path(self) -> Path: ...

    def daemon_cmd(self, entry: str | Path) -> list[str]: ...

    def is_daemon_running(self) -> bool: ...

    def request(
        self,
        payload: dict[str, Any],
        timeout: float = 45.0,
        *,
        abort_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]: ...

    def serve(
        self,
        handler: Callable[[dict[str, Any], int | None], dict[str, Any]],
        stop_event: threading.Event,
        *,
        on_ready: Callable[[], None] | None = None,
        on_shutdown: Callable[[], None] | None = None,
    ) -> None: ...


class FileLock(Protocol):
    def acquire(self, timeout: float = -1.0) -> bool: ...

    def release(self) -> None: ...


class IntrusionProbe(Protocol):
    def cursor_position(self) -> tuple[float, float] | None: ...

    def seconds_since_last_physical_input(self) -> float | None: ...

    def frontmost_app_identity(self) -> str | None: ...


class ProcessInspector(Protocol):
    def resolve_peer_pid(self, conn: Any) -> int | None: ...

    def proc_info(self, pid: int) -> tuple[int, int, str, float] | None: ...

    def proc_cwd(self, pid: int) -> str | None: ...


class OcrBackend(Protocol):
    def recognize_image(
        self,
        image_path: str,
        *,
        clip: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]: ...


class BrowserPaths(Protocol):
    def temp_dir(self) -> Path: ...

    def find_playwright_headless_shell(self) -> str | None: ...

    def find_browser_executable(self, browser: str = "chrome") -> str | None: ...

    def find_browser_preferences(self, browser: str = "chrome") -> Path | None: ...

    def sanitize_download_filename(self, name: str) -> str: ...

    def cmd_or_ctrl_cdp_modifier(self) -> int: ...

    def select_all_chord(self) -> str: ...

    def configure_exclusive_tcp_socket(self, sock: socket.socket) -> None: ...


class StatusNotifier(Protocol):
    def notify_status(self, state: str, detail: dict[str, Any] | None = None) -> None: ...

    def available(self) -> bool: ...

    def default_stop_file(self) -> Path: ...

    def preview_image_path(self) -> Path | None: ...

    def status_action(
        self,
        action: dict[str, Any],
        *,
        socket_path: str | None = None,
    ) -> str | None: ...
