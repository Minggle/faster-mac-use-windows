# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Local two-second CPU windows. Overlap with a request is not causality."""

from __future__ import annotations

from collections import Counter, deque
from contextlib import contextmanager
import ctypes
import os
import struct
import sys
import threading
import time

from .platform.macos.process import _libproc
from .telemetry import peak_counts

_INTERVAL = 2
_TTL = 300
_timebase = (ctypes.c_uint32 * 2)()
if sys.platform == "darwin":
    ctypes.CDLL(None).mach_timebase_info(_timebase)
_TICK_MS = (_timebase[0] / _timebase[1] / 1_000_000) if _timebase[1] else 0.0


def _tree(driver, birth):
    """Read process birth and CPU ticks via Darwin PROC_PIDTASKALLINFO."""
    clocks = {}
    if (
        sys.platform != "darwin"
        or type(driver) is not int
        or driver <= 0
        or type(birth) not in (int, float)
        or birth <= 0
    ):
        return clocks
    libproc = _libproc()
    info = ctypes.create_string_buffer(232)
    children = (ctypes.c_int * 64)()
    pending = [driver]
    while pending:
        pid = pending.pop()
        if libproc.proc_pidinfo(pid, 2, ctypes.c_uint64(0), info, 232) != 232:
            continue
        sec, usec = struct.unpack_from("QQ", info, 120)
        if pid == driver and sec != birth:
            return {}
        clocks[pid, sec, usec] = sum(struct.unpack_from("QQ", info, 152))
        # PROC_PPID_ONLY, no command lines or system-wide process listing.
        size = libproc.proc_listpids(6, pid, children, ctypes.sizeof(children))
        pending.extend(children[:max(0, size) // 4])
    return clocks


class Peaks:
    def __init__(self):
        self.windows = deque(maxlen=_TTL // _INTERVAL)
        self.active = {}
        self.finished = deque(maxlen=128)
        self.lock = threading.Lock()

    @contextmanager
    def request(self):
        counts = Counter()
        key = object()
        start = time.monotonic()
        token = peak_counts.set(counts)
        with self.lock:
            self.active[key] = start, counts
        try:
            yield
        finally:
            peak_counts.reset(token)
            with self.lock:
                if self.active.pop(key, None) is not None:
                    self.finished.append((start, time.monotonic(), key, dict(counts)))

    def sample(self, browser, stop):
        start = time.monotonic()
        start_us = time.time_ns() // 1000
        cpu = time.process_time()
        prev = _tree(browser._pw_driver_pid, browser._pw_driver_start)
        while not stop.wait(_INTERVAL):
            cur = _tree(browser._pw_driver_pid, browser._pw_driver_start)
            daemon = time.process_time()
            matched = cur.keys() & prev.keys()
            deltas = [cur[k] - prev[k] for k in matched]
            # A new process can spend its entire startup in one interval. Only
            # count from zero for a verified birth inside the sampled window.
            born = [cur[k] for k in cur.keys() - prev.keys() if k[1] * 1_000_000 + k[2] >= start_us]
            deltas.extend(born)
            start_us = time.time_ns() // 1000
            with self.lock:
                end = time.monotonic()
                jobs = [
                    {"id": key, "durationMs": round((finish - begin) * 1000), "ops": ops}
                    for begin, finish, key, ops in self.finished if end - begin < _TTL
                ]
                self.finished.clear()
                for key, (begin, counts) in list(self.active.items()):
                    if end - begin >= _TTL:
                        del self.active[key]
                    else:
                        jobs.append({"id": key, "runningMs": round((end - begin) * 1000), "ops": dict(counts)})
                self.windows.append((start, end, {
                    "wallMs": round((end - start) * 1000),
                    "daemonCpuMs": round((daemon - cpu) * 1000, 2),
                    "playwrightCpuMs": round(sum(deltas) * _TICK_MS, 2),
                    "maxProcessCpuMs": round(max(deltas, default=0) * _TICK_MS, 2),
                    "matched": len(matched), "born": len(born), "jobs": jobs,
                }))
            prev, cpu, start = cur, daemon, end

    def report(self):
        with self.lock:
            now = time.monotonic()
            rows = [dict(row, agoMs=round((now - end) * 1000))
                    for start, end, row in self.windows if now - start < _TTL]
        rows.sort(key=lambda r: (r["playwrightCpuMs"] + r["daemonCpuMs"]) / r["wallMs"], reverse=True)
        # Correlation is only possible within this response, never across reports.
        ids = {}
        for row in rows[:10]:
            row["jobs"] = [dict(job, id=ids.setdefault(job["id"], os.urandom(8).hex())) for job in row["jobs"]]
        return rows[:10]
