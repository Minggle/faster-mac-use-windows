# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Agent session identity: which harness conversation is calling fmu, and how its Chrome tabs are labeled."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from dataclasses import dataclass, field
from pathlib import Path
import re
import struct
import tempfile
import threading
import time
from time import monotonic
from typing import Callable, Iterable
import zlib

from fmu.request import peer_pid as peer_pid

HARNESS_NAMES = {
    "devin": "Devin",
    "codex": "Codex",
    "claude": "Claude",
    "language_server": "Antigravity",
    "agy": "Antigravity",
    "gemini": "Gemini",
    "cursor-agent": "Cursor",
    "dsh": "DeepSeek",
    "opencode": "OpenCode",
    "goose": "Goose",
    "amp": "Amp",
}

CHROME_GROUP_COLORS = ["blue", "purple", "cyan", "green", "orange", "pink", "yellow", "red"]

_PROC_PIDTBSDINFO = 3
_PROC_PIDVNODEPATHINFO = 9
_BSDINFO_SIZE = 136
_VNODEPATHINFO_SIZE = 2352
_libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")


@dataclass(frozen=True)
class ProcInfo:
    pid: int
    ppid: int
    name: str
    start: int


def proc_info(pid: int) -> ProcInfo | None:
    buf = ctypes.create_string_buffer(_BSDINFO_SIZE)
    if _libproc.proc_pidinfo(pid, _PROC_PIDTBSDINFO, ctypes.c_uint64(0), buf, _BSDINFO_SIZE) != _BSDINFO_SIZE:
        return None
    raw = buf.raw
    return ProcInfo(
        pid=pid,
        ppid=struct.unpack_from("I", raw, 16)[0],
        name=raw[64:96].split(b"\0", 1)[0].decode("utf-8", "replace"),
        start=struct.unpack_from("Q", raw, 120)[0],
    )


def proc_cwd(pid: int) -> str:
    buf = ctypes.create_string_buffer(_VNODEPATHINFO_SIZE)
    if _libproc.proc_pidinfo(pid, _PROC_PIDVNODEPATHINFO, ctypes.c_uint64(0), buf, _VNODEPATHINFO_SIZE) != _VNODEPATHINFO_SIZE:
        return ""
    return buf.raw[152 : 152 + 1024].split(b"\0", 1)[0].decode("utf-8", "replace")


_NON_WORKSPACE_MARKERS = (
    "/.gemini/config/plugins/",
    "/.claude/plugins/",
    "/.codex/",
    "/.agents/",
    "/site-packages/",
    "/node_modules/",
    "/gpt-delegate-",
)


def is_non_workspace_path(path: Path | str | None) -> bool:
    s = str(path or "").strip()
    if not s:
        return True
    try:
        p = Path(s).expanduser().resolve()
    except OSError:
        p = Path(s)
    if p in (Path("/"), Path.home().resolve()):
        return True
    norm = p.as_posix().rstrip("/") + "/"
    return any(marker in norm for marker in _NON_WORKSPACE_MARKERS)


def _is_temp_path(p: Path) -> bool:
    norm = p.as_posix().rstrip("/") + "/"
    if norm.startswith(("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")):
        return True
    try:
        tmp_norm = Path(tempfile.gettempdir()).resolve().as_posix().rstrip("/") + "/"
        if norm.startswith(tmp_norm):
            return True
    except OSError:
        pass
    return False


def project_root(cwd: str) -> Path | None:
    if not cwd:
        return None
    try:
        p = Path(cwd).resolve()
    except OSError:
        p = Path(cwd)
    if is_non_workspace_path(p):
        return None
    for cand in (p, *p.parents):
        if (cand / ".git").exists():
            return None if is_non_workspace_path(cand) else cand
    if _is_temp_path(p):
        return None
    return p


def project_name(cwd: str) -> str | None:
    root = project_root(cwd)
    return root.name if root is not None else None


@dataclass(frozen=True)
class CallerIdentity:
    harness: str
    host_pid: int
    host_start: int
    project: str | None
    project_path: str | None = None

    @property
    def owner(self) -> str:
        scope = self.project_path if self.project_path is not None else (self.project or "")
        return f"{self.harness.lower()}:{self.host_pid}:{self.host_start}:{scope}"


def resolve_caller(pid: int, label: str | None = None) -> CallerIdentity | None:
    """Walk up from the calling process to the nearest agent harness process.

    Commands an agent runs through its terminal tool execute in that session's workspace, so their cwd names the
    project. Tool servers the harness spawns directly (MCP stdio) inherit the harness's own cwd, so they only
    identify the harness unless the caller passes an explicit `sessionLabel`.
    """
    cur = proc_info(pid)
    for _ in range(32):
        if cur is None or (cur.pid == os.getpid() and cur.pid != pid):
            return None
        harness = HARNESS_NAMES.get(cur.name.lower())
        if harness:
            if label:
                project: str | None = label
                project_path: str | None = None
            else:
                peer_cwd = proc_cwd(pid)
                if peer_cwd and peer_cwd != proc_cwd(cur.pid):
                    root = project_root(peer_cwd)
                    project = root.name if root is not None else None
                    project_path = str(root) if root is not None else None
                else:
                    project = None
                    project_path = None
            return CallerIdentity(harness, cur.pid, cur.start, project, project_path)
        if cur.ppid <= 1:
            return None
        cur = proc_info(cur.ppid)
    return None


def is_alive(ident: CallerIdentity) -> bool:
    info = proc_info(ident.host_pid)
    return info is not None and info.start == ident.host_start


@dataclass
class AgentClient:
    short_id: str
    ident: CallerIdentity
    label: str
    color: str
    last_active: float = field(default_factory=time.time)
    in_flight: int = 0
    last_finished: float = 0.0

    @property
    def owner(self) -> str:
        return self.ident.owner


class SessionRegistry:
    """Maps caller identities to short agent-namespace ids (`devin1`), unique tab group titles, and stable colors."""

    _SHORT_RE = re.compile(r"[^a-z0-9]+")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_owner: dict[str, AgentClient] = {}
        self._by_short: dict[str, AgentClient] = {}
        self._counters: dict[str, int] = {}
        self._last_prune = 0.0
        self._last_idle_prune = 0.0
        self._idle_scan = threading.Lock()

    def client_for(
        self, ident: CallerIdentity, reserved: Callable[[], Iterable[str]] | None = None, *, begin_request: bool = False
    ) -> AgentClient:
        """`reserved` yields tab group titles other owners still hold (tab ledger); only read for new clients."""
        with self._lock:
            client = self._by_owner.get(ident.owner)
            if client is None:
                stem = self._SHORT_RE.sub("", ident.harness.lower()) or "agent"
                n = self._counters.get(stem, 0) + 1
                self._counters[stem] = n
                base_label = f"{ident.harness} · {ident.project}" if ident.project else ident.harness
                taken = {c.label for c in self._by_owner.values()} | set(reserved() if reserved else ())
                label = base_label
                suffix = 2
                while label in taken:
                    label = f"{base_label} {suffix}"
                    suffix += 1
                used = {c.color for c in self._by_owner.values()}
                start = zlib.crc32(base_label.encode("utf-8")) % len(CHROME_GROUP_COLORS)
                ring = CHROME_GROUP_COLORS[start:] + CHROME_GROUP_COLORS[:start]
                color = next((c for c in ring if c not in used), "grey")
                client = AgentClient(short_id=f"{stem}{n}", ident=ident, label=label, color=color)
                self._by_owner[ident.owner] = client
                self._by_short[client.short_id] = client
            client.last_active = time.time()
            if begin_request:
                client.in_flight += 1
            return client

    def finish_request(self, client: AgentClient) -> None:
        with self._lock:
            client.in_flight -= 1
            client.last_finished = monotonic()

    def lookup(self, agent_id: str | None) -> tuple[AgentClient | None, str]:
        """Resolve a scoped agent id (`devin1` / `devin1.audit`) or tab id (`devin1.audit:t3`) to (client, sub-agent)."""
        scope = str(agent_id or "").split(":", 1)[0]
        short, _, sub = scope.partition(".")
        with self._lock:
            return self._by_short.get(short), sub

    def by_short(self, short_id: str) -> AgentClient | None:
        with self._lock:
            return self._by_short.get(short_id)

    def live(self) -> list[AgentClient]:
        with self._lock:
            return list(self._by_owner.values())

    def take_dead(self, min_interval_s: float = 5.0) -> list[AgentClient]:
        now = time.time()
        with self._lock:
            if now - self._last_prune < min_interval_s:
                return []
            self._last_prune = now
            dead = [c for c in self._by_owner.values() if not is_alive(c.ident)]
            for c in dead:
                self._by_owner.pop(c.owner, None)
                self._by_short.pop(c.short_id, None)
            return dead

    def prune_idle(
        self, idle_sec: float, active: Callable[[], set[str]], min_interval_s: float, now: float | None
    ) -> list[AgentClient]:
        # Claim the scan before inspecting tabs. Leave the registry accessible
        # to returning sessions and only advance the clock on success.
        if idle_sec <= 0 or not self._idle_scan.acquire(blocking=False):
            return []
        try:
            with self._lock:
                if (time.time() if now is None else now) - self._last_idle_prune < min_interval_s:
                    return []
            started = monotonic()
            return self.take_idle(idle_sec, active(), scan_started=started, min_interval_s=min_interval_s, now=now)
        finally:
            self._idle_scan.release()

    def take_idle(
        self,
        idle_sec: float,
        busy_short_ids: set[str] | None = None,
        *,
        min_interval_s: float = 10.0,
        now: float | None = None,
        scan_started: float | None = None,
    ) -> list[AgentClient]:
        if idle_sec <= 0:
            return []
        cur_now = time.time() if now is None else float(now)
        busy = busy_short_ids or set()
        with self._lock:
            if cur_now - self._last_idle_prune < min_interval_s:
                return []
            self._last_idle_prune = cur_now
            idle = [
                c
                for c in self._by_owner.values()
                if c.short_id not in busy and (cur_now - c.last_active) >= idle_sec
                and not c.in_flight and (scan_started is None or c.last_finished < scan_started)
            ]
            for c in idle:
                self._by_owner.pop(c.owner, None)
                self._by_short.pop(c.short_id, None)
            return idle

    def owner_activity_ms(self) -> dict[str, int]:
        with self._lock:
            return {c.owner: int(c.last_active * 1000) for c in self._by_owner.values()}
