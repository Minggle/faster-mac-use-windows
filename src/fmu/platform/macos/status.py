# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS StatusNotifier forwarding status/preview updates to the fmu-ax menu bar app."""

from __future__ import annotations

import os
from pathlib import Path
import queue
import threading
from typing import Any

from fmu.telemetry import record_perf_event, sanitize_error

_menubar_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_menubar_worker_started = False
_menubar_worker_lock = threading.Lock()


def _menubar_worker_loop() -> None:
    from fmu.platform.macos.desktop import MacNativeEngine

    engine = MacNativeEngine(in_daemon=True)
    pending_next: dict[str, Any] | None = None
    while True:
        if pending_next is not None:
            item = pending_next
            pending_next = None
        else:
            item = _menubar_queue.get()
        if item.get("state") == "frame":
            while True:
                try:
                    nxt = _menubar_queue.get_nowait()
                except queue.Empty:
                    break
                if nxt.get("state") == "frame":
                    item = nxt
                else:
                    pending_next = nxt
                    break
        try:
            engine.execute({"statusUpdate": item})
        except (OSError, RuntimeError, TimeoutError) as exc:
            record_perf_event(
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
            from fmu.platform.macos.desktop import MacNativeEngine

            try:
                MacNativeEngine(in_daemon=True).execute({"statusUpdate": payload})
            except (OSError, RuntimeError, TimeoutError) as exc:
                record_perf_event(
                    {
                        "surface": "mac",
                        "op": "menubar_status_sync",
                        "ok": False,
                        "error": sanitize_error(exc),
                    }
                )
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
