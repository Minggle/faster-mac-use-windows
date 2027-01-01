# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS StatusNotifier forwarding status/preview updates to the fmu-ax menu bar app."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import socket
import sys
import threading
from typing import Any

from fmu.stop_control import is_user_stopped
from fmu.telemetry import record_perf_event, sanitize_error

_menubar_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_menubar_worker_started = False
_menubar_worker_lock = threading.Lock()


def _shim_attr(name: str, default: Any) -> Any:
    shim = sys.modules.get("fmu.mac_engine")
    if shim is not None and hasattr(shim, name):
        return getattr(shim, name)
    return default


def _connect_menubar(sock_path: str) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(1.5)
        s.connect(sock_path)
    except OSError:
        s.close()
        raise
    return s


def _send_status_update_persistent(
    conn: socket.socket | None,
    sock_path: str,
    payload: dict[str, Any],
) -> socket.socket | None:
    from fmu.platform.macos.desktop import MacNativeEngine

    wire = (json.dumps({"statusUpdate": payload, "keepAlive": True}) + "\n").encode("utf-8")
    for attempt in range(2):
        if conn is None:
            try:
                conn = _connect_menubar(sock_path)
            except (FileNotFoundError, ConnectionRefusedError):
                if is_user_stopped():
                    raise
                engine_cls = _shim_attr("MacNativeEngine", MacNativeEngine)
                engine_cls(socket_path=sock_path, in_daemon=True).ensure_daemon()
                conn = _connect_menubar(sock_path)
        try:
            conn.settimeout(1.5)
            conn.sendall(wire)
            buf = bytearray()
            while b"\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    if buf:
                        try:
                            conn.close()
                        except OSError:
                            pass
                        return None
                    raise EOFError("fmu-ax closed keep-alive socket")
                buf.extend(chunk)
            return conn
        except (OSError, EOFError):
            try:
                conn.close()
            except OSError:
                pass
            conn = None
            if attempt == 0:
                continue
            raise
    return conn


def _menubar_worker_loop() -> None:
    from fmu.platform.macos.desktop import MacNativeEngine, _menubar_socket_path

    conn: socket.socket | None = None
    conn_path = ""
    pending_next: dict[str, Any] | None = None
    while True:
        if pending_next is not None:
            item = pending_next
            pending_next = None
        else:
            item = _menubar_queue.get()
        if item.get("state") == "frame":
            item_agent = item.get("agent")
            while True:
                try:
                    nxt = _menubar_queue.get_nowait()
                except queue.Empty:
                    break
                if nxt.get("state") == "frame" and nxt.get("agent") == item_agent:
                    item = nxt
                else:
                    pending_next = nxt
                    break
        sock_path = _menubar_socket_path()
        if conn is not None and conn_path != sock_path:
            try:
                conn.close()
            except OSError:
                pass
            conn = None
        try:
            conn = _send_status_update_persistent(conn, sock_path, item)
            conn_path = sock_path if conn is not None else ""
        except (OSError, EOFError, RuntimeError, TimeoutError) as exc:
            conn = None
            conn_path = ""
            _shim_attr("record_perf_event", record_perf_event)(
                {
                    "surface": "mac",
                    "op": "menubar_status",
                    "ok": False,
                    "error": sanitize_error(exc),
                }
            )


class MacStatusNotifier:
    """macOS StatusNotifier publishing to fmu-ax menu bar and Live View HUD."""

    def available(self) -> bool:
        return os.environ.get("FMU_MENUBAR") != "0"

    def default_stop_file(self) -> Path:
        return Path("/tmp/fmu-stop.json")

    def preview_image_path(self) -> Path | None:
        return Path("/tmp/fmu-preview-web.jpg")

    def notify_status(self, state: str, detail: dict[str, Any] | None = None) -> None:
        global _menubar_worker_started
        if not self.available():
            return
        info = dict(detail or {})
        sync = bool(info.pop("sync", False))
        payload: dict[str, Any] = {"state": state, **info}
        if sync:
            from fmu.platform.macos.desktop import _menubar_socket_path

            sock_path = _menubar_socket_path()
            conn: socket.socket | None = None
            try:
                conn = _send_status_update_persistent(None, sock_path, payload)
            except (OSError, EOFError, RuntimeError, TimeoutError) as exc:
                _shim_attr("record_perf_event", record_perf_event)(
                    {
                        "surface": "mac",
                        "op": "menubar_status_sync",
                        "ok": False,
                        "error": sanitize_error(exc),
                    }
                )
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except OSError:
                        pass
            return
        with _menubar_worker_lock:
            if not _menubar_worker_started:
                t = threading.Thread(
                    target=_menubar_worker_loop,
                    name="fmu-menubar-status",
                    daemon=True,
                )
                t.start()
                _menubar_worker_started = True
        _menubar_queue.put_nowait(payload)

    def status_action(
        self,
        action: dict[str, Any],
        *,
        socket_path: str | None = None,
    ) -> str | None:
        from fmu.platform.macos.desktop import DEFAULT_SOCK, MacNativeEngine, default_ax_socket_path

        env_ax_sock = os.environ.get("FMU_AX_SOCK", "").strip()
        if not self.available() and not env_ax_sock and (not socket_path or socket_path == DEFAULT_SOCK):
            return None
        target_sock = socket_path or default_ax_socket_path()
        try:
            return MacNativeEngine(socket_path=target_sock).execute(action)
        except Exception:
            return None
