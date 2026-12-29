# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS AF_UNIX runtime IPC and fcntl.flock file lock implementations."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any, Callable, TextIO

from fmu.platform.base import DEFAULT_MACOS_RUNTIME_SOCK, RuntimeNotConnectedError
from fmu.platform.macos.process import MacProcessInspector


def default_macos_runtime_addr() -> str:
    return os.environ.get("FMU_RUNTIME_SOCK", DEFAULT_MACOS_RUNTIME_SOCK)


class FlockFileLock:
    """POSIX fcntl.flock advisory file lock."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = Path(lock_path)
        self._fp: TextIO | None = None

    def acquire(self, timeout: float = -1.0) -> bool:
        import fcntl

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = open(self.lock_path, "a+", encoding="utf-8")
        try:
            if timeout < 0:
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
                self._fp = fp
                return True
            if timeout == 0:
                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._fp = fp
                    return True
                except OSError:
                    fp.close()
                    return False
            deadline = time.perf_counter() + timeout
            while True:
                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._fp = fp
                    return True
                except OSError:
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
        import fcntl

        fp = self._fp
        self._fp = None
        if fp is None:
            return
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        except (OSError, ValueError):
            pass
        try:
            fp.close()
        except OSError:
            pass


class UnixSocketIPC:
    """AF_UNIX stream socket IPC matching Faster Mac Use's warm runtime daemon protocol."""

    bridge_name = "unix_sock"

    def __init__(self, socket_path: str | None = None) -> None:
        self.socket_path = socket_path if socket_path is not None else default_macos_runtime_addr()
        self.target_label = Path(self.socket_path).name

    def spawn_lock_path(self) -> Path:
        return Path(f"{self.socket_path}.spawn.lock")

    def daemon_lock_path(self) -> Path:
        return Path(f"{self.socket_path}.lock")

    def daemon_cmd(self, entry: str | Path) -> list[str]:
        return [sys.executable, str(entry), "--daemon", self.socket_path]

    def is_daemon_running(self) -> bool:
        if not Path(self.socket_path).exists():
            return False
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(0.15)
            s.connect(self.socket_path)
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
        raw_payload = (json.dumps(payload) + "\n").encode("utf-8")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(1.5)
            try:
                s.connect(self.socket_path)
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
        lock = FlockFileLock(self.daemon_lock_path())
        if not lock.acquire(timeout=0):
            return

        sock_file = Path(self.socket_path)
        sock_file.parent.mkdir(parents=True, exist_ok=True)
        sock_file.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.socket_path)
        srv.listen(32)
        inspector = MacProcessInspector()
        shutdown_done = threading.Event()
        reply_sent = threading.Event()
        waiter_lock = threading.Lock()
        shutdown_waiters = 0

        if on_ready is not None:
            on_ready()

        def _handle_client(conn: socket.socket) -> None:
            nonlocal shutdown_waiters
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
                if req.get("shutdown_daemon"):
                    from fmu import __version__
                    from fmu.cli import allow_daemon_shutdown

                    allowed, reason = allow_daemon_shutdown(req, __version__)
                    if not allowed:
                        conn.sendall(((reason or "Error: refused shutdown_daemon") + "\n").encode("utf-8"))
                        return
                    with waiter_lock:
                        shutdown_waiters += 1
                        reply_sent.clear()
                    stop_event.set()
                    try:
                        s_wake = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        s_wake.settimeout(0.5)
                        s_wake.connect(self.socket_path)
                        s_wake.close()
                    except OSError:
                        pass
                    try:
                        if shutdown_done.wait(timeout=8.0):
                            conn.sendall(b"# fmu daemon stopped\n")
                        else:
                            conn.sendall(b"Error: fmu daemon shutdown did not complete before timeout\n")
                    finally:
                        with waiter_lock:
                            shutdown_waiters -= 1
                            if shutdown_waiters == 0:
                                reply_sent.set()
                    return
                pid = inspector.resolve_peer_pid(conn)
                resp = handler(req, pid)
                text = str(resp.get("text") or "")
                conn.sendall((text + "\n").encode("utf-8"))
            except Exception as exc:
                try:
                    conn.sendall(f"Error: {exc}\n".encode("utf-8"))
                except OSError:
                    pass
            finally:
                conn.close()

        try:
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
            sock_file.unlink(missing_ok=True)
            try:
                if on_shutdown is not None:
                    on_shutdown()
            finally:
                # Waiting daemons already hold descriptors for this inode; keep the lock file.
                lock.release()
                shutdown_done.set()
                with waiter_lock:
                    has_waiters = shutdown_waiters > 0
                if has_waiters:
                    reply_sent.wait(timeout=0.5)
