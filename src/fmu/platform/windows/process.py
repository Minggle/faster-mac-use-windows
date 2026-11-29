# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows ProcessInspector (M2 safe adapter; full Toolhelp32/GetExtendedTcpTable arrives in M3)."""

from __future__ import annotations

from typing import Any


class WindowsProcessInspector:
    """Minimal safe ProcessInspector for Milestone 2."""

    def resolve_peer_pid(self, conn: Any) -> int | None:
        _ = conn
        return None

    def proc_info(self, pid: int) -> tuple[int, int, str, float] | None:
        _ = pid
        return None

    def proc_cwd(self, pid: int) -> str | None:
        _ = pid
        return None
