# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Persistent Unix-socket client for the native macOS Accessibility engine (fmu-ax)."""

from __future__ import annotations
import fcntl
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any

from fmu.request import expect_wait_s, validate_execution, visual_request
from fmu.telemetry import native_visual_metrics, record_perf_event, sanitize_error

PKG_DIR = Path(__file__).resolve().parent
ROOT = PKG_DIR.parents[1]
LIVE_SOCK = "/tmp/fmu-ax.sock"
DEFAULT_SOCK = os.environ.get("FMU_AX_SOCK", LIVE_SOCK)
DEFAULT_STOP_FILE = "/tmp/fmu-stop.json"

USER_STOPPED_ERROR = (
    "Error: [USER_STOPPED] User clicked Stop in the macOS menu bar. "
    "Do NOT retry or call fmu again; stop immediately and report to the user. "
    "(Click Resume on the fmu menu bar item or run 'fmu --resume' to re-enable.)"
)

_STANDALONE_STOP_CONTROL_RE = re.compile(
    r"^\s*(?:return\s+)?(?:await\s+)?cua\.(resume|getStatus|get_status|stop)\s*\(\s*\)\s*;?\s*$"
)
_ACTION_PAYLOAD_KEYS = ("steps", "parallel", "app", "url")


def reap_process_in_background(
    proc: subprocess.Popen[Any],
    *,
    name: str = "fmu-child-reaper",
) -> threading.Thread:
    """Reap a detached child process on exit via a daemon thread so it never becomes a zombie."""

    def _reaper() -> None:
        try:
            proc.wait()
        except OSError:
            pass

    t = threading.Thread(target=_reaper, name=name, daemon=True)
    t.start()
    return t


def is_standalone_stop_control_code(code: str, *, allow_stop: bool = False) -> bool:
    if not isinstance(code, str) or not code.strip():
        return False
    m = _STANDALONE_STOP_CONTROL_RE.fullmatch(code)
    if not m:
        return False
    op = m.group(1)
    if op == "stop" and not allow_stop:
        return False
    return True


def is_standalone_stop_control_request(req: dict[str, Any]) -> bool:
    if not isinstance(req, dict):
        return False
    if any(req.get(k) for k in _ACTION_PAYLOAD_KEYS):
        return False
    code = req.get("code")
    return isinstance(code, str) and is_standalone_stop_control_code(code)


def get_stop_file() -> Path:
    return Path(os.environ.get("FMU_STOP_FILE", DEFAULT_STOP_FILE))


def is_user_stopped() -> bool:
    return get_stop_file().exists()


def interruptible_sleep(seconds: float) -> bool:
    """Sleep up to ``seconds`` in 20ms slices; returns False immediately if user clicked Stop."""
    deadline = time.perf_counter() + max(0.0, float(seconds))
    while time.perf_counter() < deadline:
        if is_user_stopped():
            return False
        rem = deadline - time.perf_counter()
        if rem <= 0:
            break
        time.sleep(min(0.02, rem))
    return not is_user_stopped()


_menubar_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_menubar_worker_started = False
_menubar_worker_lock = threading.Lock()
_daemon_boot_lock = threading.Lock()


def _menubar_socket_path() -> str:
    return os.environ.get("FMU_AX_SOCK") or DEFAULT_SOCK


def _send_status_update_persistent(
    conn: socket.socket | None,
    sock_path: str,
    payload: dict[str, Any],
) -> socket.socket | None:
    wire = (json.dumps({"statusUpdate": payload, "keepAlive": True}) + "\n").encode("utf-8")
    for attempt in range(2):
        if conn is None:
            if not Path(sock_path).exists():
                return None
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.settimeout(1.5)
                s.connect(sock_path)
                conn = s
            except OSError:
                s.close()
                if attempt == 0:
                    continue
                raise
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
            if conn is None and not Path(sock_path).exists():
                MacNativeEngine(socket_path=sock_path, in_daemon=True).ensure_daemon()
            conn = _send_status_update_persistent(conn, sock_path, item)
            conn_path = sock_path if conn is not None else ""
        except (OSError, EOFError, RuntimeError, TimeoutError) as exc:
            conn = None
            conn_path = ""
            record_perf_event(
                {
                    "surface": "mac",
                    "op": "menubar_status",
                    "ok": False,
                    "error": sanitize_error(exc),
                }
            )


def notify_menubar_status(
    state: str,
    *,
    surface: str = "web",
    target: str = "",
    op: str = "",
    agent: str = "default",
    step_count: int = 0,
    cursor_x: int | None = None,
    cursor_y: int | None = None,
    cursor_label: str | None = None,
    win_w: int | None = None,
    win_h: int | None = None,
    preview_path: str | None = None,
    preview_nodes: list[dict[str, Any]] | None = None,
    is_headless: bool | None = None,
    sync: bool = False,
) -> None:
    """Publish real-time working/idle status & live PiP window preview to the macOS menu bar item in fmu-ax."""
    global _menubar_worker_started
    if os.environ.get("FMU_MENUBAR") == "0":
        return
    payload: dict[str, Any] = {
        "state": state,
        "surface": surface,
        "target": target,
        "op": op,
        "agent": agent,
        "stepCount": step_count,
    }
    if cursor_x is not None:
        payload["cursorX"] = cursor_x
    if cursor_y is not None:
        payload["cursorY"] = cursor_y
    if cursor_label:
        payload["cursorLabel"] = cursor_label
    if win_w is not None:
        payload["winW"] = win_w
    if win_h is not None:
        payload["winH"] = win_h
    if preview_path:
        payload["previewPath"] = preview_path
    if preview_nodes:
        payload["previewNodes"] = preview_nodes
    if is_headless is not None:
        payload["isHeadless"] = is_headless
    if sync:
        sock_path = _menubar_socket_path()
        conn: socket.socket | None = None
        try:
            if not Path(sock_path).exists():
                MacNativeEngine(socket_path=sock_path, in_daemon=True).ensure_daemon()
            conn = _send_status_update_persistent(None, sock_path, payload)
        except (OSError, EOFError, RuntimeError, TimeoutError) as exc:
            record_perf_event(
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


def highlight_target_window(socket_path: str = DEFAULT_SOCK) -> str:
    try:
        return MacNativeEngine(socket_path=socket_path).execute({"highlightWindow": True})
    except Exception:
        return '# fmu-menubar state="idle" title="fmu Idle" stopped=false highlight=false'


def _atomic_copy_binary(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _pkill_daemon_pattern(socket_path: str) -> str:
    return rf"(^|/)fmu-ax --daemon {re.escape(socket_path)}$"


def _read_lock_pid(lock_path: Path) -> int | None:
    try:
        raw = lock_path.read_text(encoding="utf-8").strip().splitlines()
    except OSError:
        return None
    if not raw:
        return None
    tok = raw[0].strip()
    if tok.isdigit():
        pid = int(tok)
        if pid > 1 and pid != os.getpid():
            return pid
    return None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _terminate_and_wait_pid(pid: int, timeout_s: float = 2.0) -> None:
    if not _pid_alive(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.02)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return
    kill_deadline = time.monotonic() + 0.5
    while time.monotonic() < kill_deadline and _pid_alive(pid):
        time.sleep(0.02)


def engage_user_stop(
    reason: str = "User stopped fmu",
    socket_path: str = DEFAULT_SOCK,
) -> str:
    stop_file = get_stop_file()
    file_err: OSError | None = None
    try:
        stop_file.write_text(
            json.dumps({"stopped": True, "ts": time.time(), "reason": reason}) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        file_err = exc
    try:
        return MacNativeEngine(socket_path=socket_path).execute({"stop": True})
    except Exception as rpc_exc:
        if file_err is not None:
            raise RuntimeError(
                f"Failed to engage stop: file error ({file_err}); RPC error ({rpc_exc})"
            ) from rpc_exc
        return '# fmu-menubar state="stopped" title="fmu Stopped · Resume" stopped=true'


def clear_user_stop(socket_path: str = DEFAULT_SOCK) -> str:
    file_err: OSError | None = None
    try:
        get_stop_file().unlink(missing_ok=True)
    except OSError as exc:
        file_err = exc
    try:
        return MacNativeEngine(socket_path=socket_path).execute({"resume": True})
    except Exception as rpc_exc:
        if file_err is not None:
            raise RuntimeError(
                f"Failed to clear stop: file error ({file_err}); RPC error ({rpc_exc})"
            ) from rpc_exc
        return '# fmu-menubar state="idle" title="fmu Idle" stopped=false'


def get_menubar_status(socket_path: str = DEFAULT_SOCK) -> str:
    try:
        return MacNativeEngine(socket_path=socket_path).execute({"statusBar": True})
    except Exception:
        stopped = is_user_stopped()
        state = "stopped" if stopped else "idle"
        title = "fmu Stopped · Resume" if stopped else "fmu Idle"
        return f'# fmu-menubar state="{state}" title="{title}" stopped={str(stopped).lower()}'


_STATUS_FIELD_RE = re.compile(r'(?:^|\s)(\w+)=(?:"[^"]*"|(\S+))(?=\s|$)')


def parse_menubar_fields(status_line: str) -> dict[str, str | None] | None:
    """Parse unquoted key=value fields from a # fmu-menubar status line.

    Quoted values (such as window titles) map to None so injected substrings
    like title="axTrusted=true screenCapture=true" are never mistaken for real fields.
    """
    first_line = status_line.splitlines()[0].strip() if status_line else ""
    if not first_line.startswith("# fmu-menubar "):
        return None
    return {
        m.group(1): m.group(2)
        for m in _STATUS_FIELD_RE.finditer(first_line[len("# fmu-menubar "):])
    }


def parse_menubar_ax_trusted(status_line: str) -> bool | None:
    """Return True/False only when # fmu-menubar explicitly sets unquoted axTrusted=true|false."""
    fields = parse_menubar_fields(status_line)
    if fields is None:
        return None
    val = fields.get("axTrusted")
    return True if val == "true" else False if val == "false" else None


def parse_menubar_screen_capture(status_line: str) -> bool | None:
    """Return True/False only when # fmu-menubar explicitly sets unquoted screenCapture=true|false."""
    fields = parse_menubar_fields(status_line)
    if fields is None:
        return None
    val = fields.get("screenCapture")
    return True if val == "true" else False if val == "false" else None


def parse_menubar_pid(status_line: str) -> int | None:
    """Return integer PID only when # fmu-menubar explicitly sets unquoted numeric pid=<int>."""
    fields = parse_menubar_fields(status_line)
    if fields is None:
        return None
    val = fields.get("pid")
    if val and val.isdigit():
        return int(val)
    return None


def request_accessibility_permission(socket_path: str = DEFAULT_SOCK) -> tuple[str, str]:
    """Ask the running fmu-ax helper to request macOS Accessibility trust.

    Returns ``(status, detail)`` where ``status`` is ``"trusted"``,
    ``"requested"``, ``"untrusted"``, ``"unsupported_helper"``, or
    ``"missing_helper"``. Only explicit ``fmu doctor --fix`` calls this.
    """
    engine = MacNativeEngine(socket_path=socket_path)
    try:
        raw = engine.execute({"requestAccessibility": True}, _allow_ax_prompt=True)
    except (FileNotFoundError, OSError, RuntimeError, TimeoutError) as exc:
        return ("missing_helper", str(exc))
    first_line = raw.splitlines()[0].strip() if raw else ""
    if not first_line.startswith("# fmu-ax accessibility "):
        return ("unsupported_helper", first_line or "empty response")
    fields = {
        m.group(1): m.group(2)
        for m in _STATUS_FIELD_RE.finditer(first_line[len("# fmu-ax accessibility "):])
    }
    trusted = fields.get("trusted")
    requested = fields.get("requested")
    if trusted not in ("true", "false") or requested not in ("true", "false"):
        return ("unsupported_helper", first_line)
    if trusted == "true":
        return ("trusted", "")
    return ("requested" if requested == "true" else "untrusted", "")


def request_screen_capture_permission(socket_path: str = DEFAULT_SOCK) -> tuple[str, str]:
    """Ask the running fmu-ax helper to request macOS Screen Recording access once.

    Returns ``(status, detail)`` where ``status`` is ``"granted"``,
    ``"requested"``, ``"denied"``, ``"unsupported_helper"``, or
    ``"missing_helper"``. Only explicit user-triggered fix/setup calls this.
    """
    engine = MacNativeEngine(socket_path=socket_path)
    try:
        raw = engine.execute({"requestScreenCapture": True}, _allow_capture_prompt=True)
    except (FileNotFoundError, OSError, RuntimeError, TimeoutError) as exc:
        return ("missing_helper", str(exc))
    first_line = raw.splitlines()[0].strip() if raw else ""
    if not first_line.startswith("# fmu-ax screenCapture "):
        return ("unsupported_helper", first_line or "empty response")
    fields = {
        m.group(1): m.group(2)
        for m in _STATUS_FIELD_RE.finditer(first_line[len("# fmu-ax screenCapture "):])
    }
    granted = fields.get("granted")
    requested = fields.get("requested")
    if granted not in ("true", "false") or requested not in ("true", "false"):
        return ("unsupported_helper", first_line)
    if granted == "true":
        return ("granted", "")
    return ("requested" if requested == "true" else "denied", "")


def _resolve_ax_binary(
    root_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> Path:
    pkg_swift = PKG_DIR / "native" / "fmu_ax.swift"
    if root_dir is not None:
        repo_bin = root_dir / "bin" / "fmu-ax"
        repo_swift = root_dir / "src" / "fmu" / "native" / "fmu_ax.swift"
        swift_src = repo_swift if repo_swift.is_file() else pkg_swift
        in_checkout = repo_swift.is_file()
    elif (PKG_DIR.parent / "fmu-ax").is_file() or (PKG_DIR.parent / "agy-ax").is_file():
        repo_bin = PKG_DIR.parent / "fmu-ax"
        swift_src = pkg_swift
        in_checkout = pkg_swift.is_file()
    else:
        repo_bin = ROOT / "bin" / "fmu-ax"
        repo_swift = ROOT / "src" / "fmu" / "native" / "fmu_ax.swift"
        swift_src = pkg_swift if pkg_swift.is_file() else repo_swift
        in_checkout = repo_swift.is_file()

    user_cache_bin = (
        cache_dir
        or Path(os.environ.get("FMU_HOME", str(Path.home() / ".fmu"))).expanduser() / "bin"
    ) / "fmu-ax"

    sync_cache = root_dir is None and os.environ.get("FMU_NO_CACHE_SYNC") != "1"
    if repo_bin.is_file():
        if not swift_src.is_file() or repo_bin.stat().st_mtime >= swift_src.stat().st_mtime:
            if sync_cache and user_cache_bin.is_file():
                try:
                    if user_cache_bin.stat().st_mtime < repo_bin.stat().st_mtime:
                        _atomic_copy_binary(repo_bin, user_cache_bin)
                except OSError:
                    pass
            return repo_bin

    if root_dir is None and not in_checkout:
        which_bin = shutil.which("fmu-ax")
        if which_bin and Path(which_bin).is_file():
            return Path(which_bin)

    target_bin = repo_bin if in_checkout else user_cache_bin
    if target_bin.is_file() and (
        not swift_src.is_file() or target_bin.stat().st_mtime >= swift_src.stat().st_mtime
    ):
        return target_bin

    if swift_src.is_file():
        try:
            target_bin.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            target_bin = user_cache_bin
            target_bin.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_compile_name = tempfile.mkstemp(
            prefix=f".{target_bin.name}.", suffix=".tmp", dir=str(target_bin.parent)
        )
        os.close(fd)
        tmp_compile_path = Path(tmp_compile_name)
        try:
            try:
                subprocess.run(
                    ["swiftc", "-O", str(swift_src), "-o", str(tmp_compile_path)],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                )
            except (FileNotFoundError, subprocess.CalledProcessError) as exc:
                if target_bin.is_file():
                    return target_bin
                if repo_bin.is_file():
                    return repo_bin
                detail = (
                    "'swiftc' not found. Install Xcode Command Line Tools with: xcode-select --install"
                    if isinstance(exc, FileNotFoundError) else (exc.stderr or "").strip()
                )
                raise RuntimeError(f"Cannot compile {swift_src}: {detail}") from exc

            identity = os.environ.get("FMU_CODESIGN_IDENTITY") or "-"
            try:
                subprocess.run(
                    ["codesign", "-f", "-s", identity, "--identifier", "com.lifanbuilds.fmu-ax", str(tmp_compile_path)],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                )
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f"Cannot sign fmu-ax: {exc.stderr.strip()}") from exc
            os.replace(tmp_compile_path, target_bin)
        finally:
            tmp_compile_path.unlink(missing_ok=True)
        if sync_cache and target_bin == repo_bin and user_cache_bin.parent.is_dir():
            try:
                _atomic_copy_binary(repo_bin, user_cache_bin)
            except OSError:
                pass
        if target_bin.is_file():
            return target_bin
    return repo_bin if repo_bin.is_file() else target_bin


class MacNativeEngine:
    """Drives macOS apps, menus, and dialogs in the background without moving the cursor or stealing focus."""

    bounds_agents: set[str] | frozenset[str] = frozenset()

    def __init__(self, socket_path: str = DEFAULT_SOCK, *, in_daemon: bool = False) -> None:
        self.socket_path = socket_path
        self._in_daemon = in_daemon
        self._daemon_proc: subprocess.Popen[bytes] | None = None
        self._cached_ax_bin: Path | None = None
        self._last_bin_check_mono: float = 0.0

    def ensure_daemon(self, *, force_restart: bool = False) -> bool:
        with _daemon_boot_lock:
            now_mono = time.monotonic()
            if (
                not force_restart
                and self._cached_ax_bin is not None
                and (now_mono - self._last_bin_check_mono) < 2.0
                and self._can_connect()
            ):
                return False
            ax_bin = _resolve_ax_binary()
            self._cached_ax_bin = ax_bin
            self._last_bin_check_mono = now_mono
            sock_path = Path(self.socket_path)
            sock_path.parent.mkdir(parents=True, exist_ok=True)
            boot_lock_path = Path(f"{self.socket_path}.boot.lock")
            with open(boot_lock_path, "a+", encoding="utf-8") as lock_fp:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
                # Share the running binary's metadata under the same lock used to launch it.
                binary = ax_bin.stat()
                identity = f"{binary.st_mtime_ns}:{binary.st_size}"
                lock_fp.seek(0)
                if not force_restart and self._can_connect() and lock_fp.read() == identity:
                    return False
                old_pid = _read_lock_pid(Path(f"{self.socket_path}.lock"))
                if self._daemon_proc and self._daemon_proc.poll() is None:
                    self._daemon_proc.terminate()
                subprocess.run(
                    ["pkill", "-f", _pkill_daemon_pattern(self.socket_path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                if self._daemon_proc is not None and self._daemon_proc.poll() is None:
                    try:
                        self._daemon_proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        self._daemon_proc.kill()
                        self._daemon_proc.wait(timeout=0.5)
                if old_pid is not None:
                    _terminate_and_wait_pid(old_pid)
                sock_path.unlink(missing_ok=True)
                launchctl_bin = Path("/bin/launchctl")
                spawn_cmd = (
                    [str(launchctl_bin), "asuser", str(os.getuid()), str(ax_bin), "--daemon", self.socket_path]
                    if self.socket_path == LIVE_SOCK and launchctl_bin.is_file()
                    else [str(ax_bin), "--daemon", self.socket_path]
                )
                spawn_env = None
                if self.socket_path == LIVE_SOCK:
                    spawn_env = {
                        k: v
                        for k, v in os.environ.items()
                        if k not in ("FMU_RUNTIME_SOCK", "FMU_LOG_DIR", "FMU_TRACE", "FMU_PARENT_PID", "PYTEST_CURRENT_TEST")
                    }
                proc = subprocess.Popen(
                    spawn_cmd,
                    env=spawn_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
                reap_process_in_background(proc, name="fmu-ax-reaper")
                self._daemon_proc = proc
                lock_fp.truncate(0)
                lock_fp.write(identity)
                for _ in range(80):
                    if self._can_connect():
                        return True
                    time.sleep(0.02)
                return True

    def _can_connect(self) -> bool:
        if not Path(self.socket_path).exists():
            return False
        for attempt in range(2):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.settimeout(0.35)
                s.connect(self.socket_path)
                s.close()
                return True
            except OSError:
                s.close()
                if attempt == 0:
                    time.sleep(0.015)
        return False

    def execute(
        self,
        req: dict[str, Any],
        *,
        _retried_tcc: bool = False,
        _allow_ax_prompt: bool = False,
        _allow_capture_prompt: bool = False,
    ) -> str:
        req = visual_request(req) or req
        if not _allow_ax_prompt and "requestAccessibility" in req:
            req = {k: v for k, v in req.items() if k != "requestAccessibility"}
        if not _allow_capture_prompt and "requestScreenCapture" in req:
            req = {k: v for k, v in req.items() if k != "requestScreenCapture"}
        if req.get("agent") in self.bounds_agents:
            req = {**req, "bounds": True}
        t0 = time.perf_counter()
        is_control = (
            "liveView" in req
            or "livePreview" in req
            or "popover" in req
            or "selectSession" in req
            or "menuAction" in req
            or "imagePath" in req
            or any(
                req.get(k) is not None and req.get(k) is not False
                for k in (
                    "reset",
                    "stop",
                    "resume",
                    "statusBar",
                    "requestAccessibility",
                    "requestScreenCapture",
                    "clickStatusBar",
                    "highlightWindow",
                    "togglePreview",
                    "toggleZoom",
                    "menuOutline",
                    "dumpUiSnapshots",
                    "statusUpdate",
                    "getCursors",
                )
            )
        )
        if not is_control and is_user_stopped():
            return USER_STOPPED_ERROR
        if "steps" in req and req["steps"] is not None:
            if not isinstance(req["steps"], list):
                return "Error: 'steps' must be a JSON array of step objects"
            from fmu.request import normalize_step_dict

            norm_steps_list: list[dict[str, Any]] = []
            for idx, st in enumerate(req["steps"]):
                if not isinstance(st, dict):
                    return f"Error: step {idx + 1} must be a JSON object"
                norm_steps_list.append(normalize_step_dict(st))
            req = {**req, "steps": norm_steps_list}
        validate_execution(req, native=True)
        was_cold = not Path(self.socket_path).exists()
        t_boot0 = time.perf_counter()
        restarted = bool(self.ensure_daemon())
        was_cold = was_cold or restarted
        daemon_boot_ms = (time.perf_counter() - t_boot0) * 1000.0
        payload = (json.dumps(req) + "\n").encode("utf-8")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(1.5)
            try:
                s.connect(self.socket_path)
            except OSError:
                s.close()
                self._last_bin_check_mono = 0.0
                self.ensure_daemon()
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(1.5)
                s.connect(self.socket_path)
            s.sendall(payload)
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            chunks: list[bytes] = []
            s.settimeout(0.05)
            extra_s = expect_wait_s(req)
            for st in req.get("steps") or []:
                if not isinstance(st, dict):
                    continue
                extra_s += expect_wait_s(st)
                sop = str(st.get("op") or st.get("action") or "").lower()
                rep = max(1, min(8, int(st.get("count") or 1)))
                if sop in ("wait", "sleep", "delay"):
                    extra_s += max(0.0, float(st.get("ms") or 0) / 1000.0)
                elif sop in ("waitforvisualchange", "waitforvisualquiet"):
                    default_ms = 5000 if sop == "waitforvisualchange" else 3000
                    extra_s += max(0, float(st.get("timeoutMs") or default_ms)) / 1000
                elif sop in ("longpress", "long_press", "hold"):
                    extra_s += max(0.65, float(st.get("durationMs") or st.get("duration_ms") or st.get("ms") or 650) / 1000.0) + 0.5
                elif sop in ("drag", "swipe", "scroll"):
                    extra_s += rep * 0.6
                else:
                    extra_s += 0.35
            deadline = time.perf_counter() + min(90.0, max(15.0, 15.0 + extra_s))
            stop_deadline = None
            while True:
                if not is_control and stop_deadline is None and is_user_stopped():
                    # Give the native interruptible step time to return its release receipt.
                    stop_deadline = time.perf_counter() + 0.15
                if stop_deadline is not None and time.perf_counter() >= stop_deadline:
                    return USER_STOPPED_ERROR
                try:
                    buf = s.recv(16384)
                except socket.timeout:
                    if time.perf_counter() >= deadline:
                        raise TimeoutError("Timed out waiting for fmu-ax response")
                    continue
                if not buf:
                    break
                chunks.append(buf)
            out = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if stop_deadline is not None and "[USER_STOPPED]" not in out:
                return USER_STOPPED_ERROR
        finally:
            s.close()

        if (
            not is_control
            and out.startswith("Error:")
            and "AXIsProcessTrusted=false" in out.split("\n", 1)[0]
            and not was_cold
            and not _retried_tcc
        ):
            self._last_bin_check_mono = 0.0
            self.ensure_daemon(force_restart=True)
            return self.execute(req, _retried_tcc=True)

        if not is_control:
            total_ms = (time.perf_counter() - t0) * 1000.0
            first_line = out.splitlines()[0] if out else ""
            ms_m = re.search(r"\bms=([\d.]+)", first_line)
            els_m = re.search(r"\bels=(\d+)", first_line)
            replan = re.match(r"# replan_needed .*?completed=(\d+)", first_line)
            native_ax_ms = float(ms_m.group(1)) if ms_m and first_line.startswith("# app=") else 0.0
            els_count = int(els_m.group(1)) if els_m else 0
            ipc_overhead_ms = max(0.0, total_ms - daemon_boot_ms - native_ax_ms)
            steps_list = req.get("steps") or []
            if "= unchanged" in out:
                mode_out = "unchanged"
            elif req.get("diff") is True or any(
                line.startswith(("+ ", "~ ", "- ")) for line in out.splitlines()[1:6]
            ):
                mode_out = "diff"
            else:
                mode_out = "snapshot"
            errs = [
                sanitize_error(line[len("! errors: "):] if line.startswith("! errors: ") else line)
                for line in out.splitlines()
                if line.startswith(("! errors:", "Error:"))
            ]
            record_perf_event(
                {
                    "surface": "app",
                    "replan_aborts": int(replan is not None),
                    "expect_verified": int(any(line.startswith("# verified ok=true ") for line in out.splitlines())),
                    "bridge": "ax",
                    "agent": str(req.get("agent") or "default"),
                    "target": str(req.get("app") or ""),
                    "ops": [
                        str(st.get("op") or st.get("action") or "").lower()
                        for st in steps_list
                        if isinstance(st, dict) and (st.get("op") or st.get("action"))
                    ],
                    "step_count": int(replan[1]) if replan else len(steps_list),
                    "els": els_count,
                    "mode_out": mode_out,
                    "out_chars": len(out),
                    "est_tokens": max(1, (len(out) + 3) // 4),
                    "cold_start": was_cold,
                    "error_count": len(errs),
                    "errors": errs[:3],
                    "timings_ms": {
                        "total": round(total_ms, 2),
                        "daemon_boot": round(daemon_boot_ms, 2),
                        "native_ax": round(native_ax_ms, 2),
                        **native_visual_metrics(first_line),
                        "ipc_overhead": round(ipc_overhead_ms, 2),
                    },
                },
                sync=not self._in_daemon,
            )
        return out

    def reset(self) -> str:
        if not self._can_connect():
            return "# fmu-ax state reset"
        return self.execute({"reset": True})

    def shutdown(self, stop_daemon: bool = False) -> None:
        if stop_daemon:
            if self._daemon_proc and self._daemon_proc.poll() is None:
                self._daemon_proc.terminate()
            try:
                Path(self.socket_path).unlink(missing_ok=True)
            except OSError:
                pass

