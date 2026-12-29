# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows loopback TCP runtime IPC with auth token and kernel32.LockFileEx file lock."""

from __future__ import annotations

import ctypes
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import threading
import time
from typing import Any, Callable, TextIO

from fmu.platform.base import DEFAULT_WINDOWS_RUNTIME_ADDR, RuntimeNotConnectedError
from fmu.platform.windows.process import WindowsProcessInspector

_LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
_HOST_PORT_RE = re.compile(r"^(127\.0\.0\.1|localhost):(\d+)$", re.IGNORECASE)
_ANY_HOST_PORT_RE = re.compile(
    r"^(?:\[[^\]]*\]|[^/\\\s]*):([-+]?\d+)$|^(?:127\.0\.0\.1|localhost):[^/\\]*$",
    re.IGNORECASE,
)


def default_windows_runtime_addr() -> str:
    return (
        os.environ.get("FMU_RUNTIME_ADDR", "").strip()
        or os.environ.get("FMU_RUNTIME_SOCK", "").strip()
        or DEFAULT_WINDOWS_RUNTIME_ADDR
    )


def _runtime_state_dir() -> Path:
    fmu_home = os.environ.get("FMU_HOME", "").strip()
    if fmu_home:
        return Path(fmu_home).expanduser()
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        return Path(local_app) / "fmu"
    return Path.home() / ".fmu"


class WindowsFileLock:
    """Non-blocking-capable Win32 LockFileEx exclusive file lock (never uses msvcrt.locking)."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = Path(lock_path)
        self._fp: TextIO | None = None
        self._locked = False

    def _try_lock(self, handle: int, *, blocking: bool) -> bool:
        import ctypes.wintypes as wt

        class _OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_void_p),
                ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD),
                ("OffsetHigh", wt.DWORD),
                ("hEvent", wt.HANDLE),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LockFileEx.argtypes = [
            wt.HANDLE,
            wt.DWORD,
            wt.DWORD,
            wt.DWORD,
            wt.DWORD,
            ctypes.POINTER(_OVERLAPPED),
        ]
        kernel32.LockFileEx.restype = wt.BOOL

        flags = _LOCKFILE_EXCLUSIVE_LOCK
        if not blocking:
            flags |= _LOCKFILE_FAIL_IMMEDIATELY
        ov = _OVERLAPPED()
        ok = bool(kernel32.LockFileEx(wt.HANDLE(handle), flags, 0, 1, 0, ctypes.byref(ov)))
        return ok

    def acquire(self, timeout: float = -1.0) -> bool:
        import msvcrt

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = open(self.lock_path, "a+", encoding="utf-8")
        try:
            handle = msvcrt.get_osfhandle(fp.fileno())
            if timeout < 0:
                if self._try_lock(handle, blocking=True):
                    self._fp = fp
                    self._locked = True
                    return True
                fp.close()
                return False
            if timeout == 0:
                if self._try_lock(handle, blocking=False):
                    self._fp = fp
                    self._locked = True
                    return True
                fp.close()
                return False
            deadline = time.perf_counter() + timeout
            while True:
                if self._try_lock(handle, blocking=False):
                    self._fp = fp
                    self._locked = True
                    return True
                if time.perf_counter() >= deadline:
                    fp.close()
                    return False
                time.sleep(0.01)
        except BaseException:
            try:
                fp.close()
            except OSError:
                pass
            raise

    def release(self) -> None:
        fp = self._fp
        was_locked = self._locked
        self._fp = None
        self._locked = False
        if fp is None:
            return
        if was_locked:
            try:
                import ctypes.wintypes as wt
                import msvcrt

                class _OVERLAPPED(ctypes.Structure):
                    _fields_ = [
                        ("Internal", ctypes.c_void_p),
                        ("InternalHigh", ctypes.c_void_p),
                        ("Offset", wt.DWORD),
                        ("OffsetHigh", wt.DWORD),
                        ("hEvent", wt.HANDLE),
                    ]

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.UnlockFileEx.argtypes = [
                    wt.HANDLE,
                    wt.DWORD,
                    wt.DWORD,
                    wt.DWORD,
                    ctypes.POINTER(_OVERLAPPED),
                ]
                kernel32.UnlockFileEx.restype = wt.BOOL
                ov = _OVERLAPPED()
                handle = msvcrt.get_osfhandle(fp.fileno())
                kernel32.UnlockFileEx(wt.HANDLE(handle), 0, 1, 0, ctypes.byref(ov))
            except OSError:
                pass
        try:
            fp.close()
        except OSError:
            pass


class LoopbackTcpIPC:
    """Windows 127.0.0.1 loopback TCP IPC with discovery JSON and per-daemon auth token."""

    bridge_name = "loopback_tcp"

    def __init__(self, addr: str | None = None) -> None:
        raw_addr = (addr if addr is not None else default_windows_runtime_addr()).strip()
        if not raw_addr:
            raise ValueError(
                "Empty FMU_RUNTIME_ADDR: only 127.0.0.1:<port>, localhost:<port>, "
                "or a discovery file path is supported."
            )
        self.addr = raw_addr
        m = _HOST_PORT_RE.fullmatch(raw_addr)
        if m:
            raw_host = m.group(1)
            self.bind_host = "127.0.0.1" if raw_host.lower() == "localhost" else raw_host
            self.bind_port = int(m.group(2))
            if not (0 <= self.bind_port <= 65535):
                raise ValueError(
                    f"Invalid port in FMU_RUNTIME_ADDR {raw_addr!r}: expected 0..65535."
                )
            if self.bind_port > 0:
                self.discovery_file = _runtime_state_dir() / f"runtime-{self.bind_port}.port.json"
            else:
                self.discovery_file = _runtime_state_dir() / "runtime.port.json"
            self.target_label = f"{self.bind_host}:{self.bind_port}"
        elif _ANY_HOST_PORT_RE.fullmatch(raw_addr):
            raise ValueError(
                f"Unsupported FMU_RUNTIME_ADDR {raw_addr!r}: only 127.0.0.1:<port>, "
                "localhost:<port>, or a discovery file path is supported."
            )
        else:
            self.bind_host = "127.0.0.1"
            self.bind_port = 0
            self.discovery_file = Path(raw_addr).expanduser()
            self.target_label = self.discovery_file.name

    def spawn_lock_path(self) -> Path:
        return Path(f"{self.discovery_file}.spawn.lock")

    def daemon_lock_path(self) -> Path:
        return Path(f"{self.discovery_file}.lock")

    def daemon_cmd(self, entry: str | Path) -> list[str]:
        return [sys.executable, str(entry), "--daemon", self.addr]

    def _read_endpoint(self) -> tuple[str, int, str] | None:
        try:
            raw = self.discovery_file.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        host = str(data.get("host") or "127.0.0.1")
        try:
            port = int(data.get("port") or 0)
        except (TypeError, ValueError):
            return None
        token = str(data.get("token") or "")
        if port <= 0 or not token:
            return None
        return host, port, token

    def is_daemon_running(self) -> bool:
        ep = self._read_endpoint()
        if ep is None:
            return False
        host, port, _ = ep
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(0.15)
            s.connect((host, port))
            s.close()
            return True
        except OSError:
            s.close()
            return False

    def request(
        self,
        payload: dict[str, Any],
        timeout: float = 45.0,
        *,
        abort_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        ep = self._read_endpoint()
        if ep is None:
            raise RuntimeNotConnectedError(f"Daemon endpoint not ready at {self.discovery_file}")
        host, port, token = ep
        wire_payload = {**payload, "_fmu_token": token}
        raw_payload = (json.dumps(wire_payload) + "\n").encode("utf-8")

        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(1.5)
            try:
                s.connect((host, port))
            except OSError as exc:
                raise RuntimeNotConnectedError(str(exc)) from exc
            s.sendall(raw_payload)
            s.shutdown(socket.SHUT_WR)
            chunks: list[bytes] = []
            s.settimeout(0.05)
            deadline = time.perf_counter() + timeout
            while True:
                if abort_check is not None and abort_check():
                    return {"text": "", "aborted": True}
                try:
                    buf = s.recv(16384)
                except socket.timeout:
                    if time.perf_counter() >= deadline:
                        raise TimeoutError(
                            f"Timed out after {timeout:.0f}s waiting for fmu runtime daemon"
                        )
                    continue
                if not buf:
                    break
                chunks.append(buf)
            return {
                "text": b"".join(chunks).decode("utf-8", errors="replace").strip(),
                "aborted": False,
            }
        finally:
            s.close()

    def serve(
        self,
        handler: Callable[[dict[str, Any], int | None], dict[str, Any]],
        stop_event: threading.Event,
        *,
        on_ready: Callable[[], None] | None = None,
        on_shutdown: Callable[[], None] | None = None,
    ) -> None:
        lock = WindowsFileLock(self.daemon_lock_path())
        if not lock.acquire(timeout=0):
            return

        self.discovery_file.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        inspector = WindowsProcessInspector()
        tmp_disc = self.discovery_file.with_name(f"{self.discovery_file.name}.{os.getpid()}.tmp")
        try:
            # Drop any stale discovery file left behind by a crashed daemon
            # before initializing so readiness pollers never send an old token.
            try:
                self.discovery_file.unlink(missing_ok=True)
            except OSError:
                pass
            excl_opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if excl_opt is not None:
                srv.setsockopt(socket.SOL_SOCKET, excl_opt, 1)
            srv.bind((self.bind_host, self.bind_port))
            actual_port = int(srv.getsockname()[1])
            token = secrets.token_hex(24)

            if on_ready is not None:
                on_ready()

            tmp_disc.write_text(
                json.dumps(
                    {
                        "host": self.bind_host,
                        "port": actual_port,
                        "pid": os.getpid(),
                        "token": token,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            # Readiness pollers/antivirus may briefly deny FILE_SHARE_DELETE.
            # Retry publication while holding the daemon lock, without exposing
            # a partially written discovery file or restarting the runtime.
            publish_deadline = time.monotonic() + 1.0
            while True:
                try:
                    os.replace(tmp_disc, self.discovery_file)
                    break
                except PermissionError:
                    if time.monotonic() >= publish_deadline:
                        raise
                    time.sleep(0.01)
            # Accept connections only after the matching token is published.
            srv.listen(32)

            def _handle_client(conn: socket.socket) -> None:
                try:
                    chunks: list[bytes] = []
                    while True:
                        buf = conn.recv(16384)
                        if not buf:
                            break
                        chunks.append(buf)
                        if buf.endswith(b"\n"):
                            break
                    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
                    if not raw:
                        return
                    req = json.loads(raw)
                    if not isinstance(req, dict):
                        conn.sendall(b"Error: Invalid request\n")
                        return
                    provided = str(req.pop("_fmu_token", "") or "")
                    if not hmac.compare_digest(provided, token):
                        conn.sendall(b"Error: Unauthorized runtime IPC token\n")
                        return
                    if req.get("shutdown_daemon"):
                        from fmu import __version__
                        from fmu.cli import allow_daemon_shutdown

                        allowed, reason = allow_daemon_shutdown(req, __version__)
                        if not allowed:
                            conn.sendall(((reason or "Error: refused shutdown_daemon") + "\n").encode("utf-8"))
                            conn.shutdown(socket.SHUT_WR)
                            return
                        conn.sendall(b"# fmu daemon stopped\n")
                        # Finish the response before daemon teardown can end
                        # this worker; otherwise Windows may send a TCP reset.
                        conn.shutdown(socket.SHUT_WR)
                        stop_event.set()
                        try:
                            s_wake = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                            s_wake.settimeout(0.5)
                            s_wake.connect((self.bind_host, actual_port))
                            s_wake.close()
                        except OSError:
                            pass
                        return
                    peer_pid = inspector.resolve_peer_pid(conn)
                    resp = handler(req, peer_pid)
                    text = str(resp.get("text") or "")
                    conn.sendall((text + "\n").encode("utf-8"))
                except Exception as exc:
                    try:
                        conn.sendall(f"Error: {exc}\n".encode("utf-8"))
                    except OSError:
                        pass
                finally:
                    conn.close()

            while not stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    break
                if stop_event.is_set():
                    conn.close()
                    break
                threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()
        finally:
            srv.close()
            try:
                tmp_disc.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                self.discovery_file.unlink(missing_ok=True)
            except OSError:
                pass
            if on_shutdown is not None:
                on_shutdown()
            lock.release()
            try:
                lock.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
