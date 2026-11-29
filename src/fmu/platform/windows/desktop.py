# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows DesktopBackend (M2 honest minimal stub; full UIA/PrintWindow arrives in M3)."""

from __future__ import annotations

from typing import Any


class WindowsDesktopBackend:
    """Milestone 2 Windows DesktopBackend stub raising NotImplementedError for UIA operations."""

    def __init__(self, *, in_daemon: bool = False) -> None:
        self._in_daemon = in_daemon
        self.bounds_agents: set[str] = set()

    def execute(self, req: dict[str, Any]) -> str:
        if req.get("getCursors"):
            return "# cursors count=0"
        if req.get("reset"):
            return "# fmu-win state reset"
        raise NotImplementedError(
            "Windows native UIA desktop backend is not implemented yet (scheduled for Milestone 3)."
        )

    def reset(self, bounds_agents: set[str] | None = None) -> None:
        if bounds_agents is not None:
            self.bounds_agents = bounds_agents

    def shutdown(self, stop_daemon: bool = False) -> None:
        _ = stop_daemon
