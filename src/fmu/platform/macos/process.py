# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS ProcessInspector using lazy libproc.dylib and LOCAL_PEERPID."""

from __future__ import annotations

import ctypes
import ctypes.util
from functools import lru_cache
import struct
from typing import Any

_PROC_PIDTBSDINFO = 3
_PROC_PIDVNODEPATHINFO = 9
_BSDINFO_SIZE = 136
_VNODEPATHINFO_SIZE = 2352


@lru_cache(maxsize=1)
def _libproc() -> ctypes.CDLL:
    return ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")


class MacProcessInspector:
    """macOS process genealogy and AF_UNIX peer PID resolver."""

    def resolve_peer_pid(self, conn: Any) -> int | None:
        try:
            return int(struct.unpack("i", conn.getsockopt(0, 0x002, 4))[0])
        except (OSError, AttributeError, struct.error, ValueError):
            return None

    def proc_info(self, pid: int) -> tuple[int, int, str, float] | None:
        buf = ctypes.create_string_buffer(_BSDINFO_SIZE)
        if _libproc().proc_pidinfo(pid, _PROC_PIDTBSDINFO, ctypes.c_uint64(0), buf, _BSDINFO_SIZE) != _BSDINFO_SIZE:
            return None
        raw = buf.raw
        return (
            pid,
            int(struct.unpack_from("I", raw, 16)[0]),
            raw[64:96].split(b"\0", 1)[0].decode("utf-8", "replace"),
            float(struct.unpack_from("Q", raw, 120)[0]),
        )

    def proc_cwd(self, pid: int) -> str | None:
        buf = ctypes.create_string_buffer(_VNODEPATHINFO_SIZE)
        if _libproc().proc_pidinfo(pid, _PROC_PIDVNODEPATHINFO, ctypes.c_uint64(0), buf, _VNODEPATHINFO_SIZE) != _VNODEPATHINFO_SIZE:
            return None
        return buf.raw[152 : 152 + 1024].split(b"\0", 1)[0].decode("utf-8", "replace")
