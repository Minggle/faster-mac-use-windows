# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS Accessibility desktop engine backend (persistent Unix-socket client for fmu-ax)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

from fmu import stop_control
from fmu.request import expect_wait_s, validate_execution, visual_request
from fmu.telemetry import native_visual_metrics, record_perf_event, sanitize_error

PKG_DIR = Path(__file__).resolve().parents[2]
ROOT = PKG_DIR.parents[1]
LIVE_SOCK = "/tmp/fmu-ax.sock"
DEFAULT_SOCK = os.environ.get("FMU_AX_SOCK", LIVE_SOCK)

_daemon_boot_lock = threading.Lock()
_STATUS_FIELD_RE = re.compile(r'(?:^|\s)(\w+)=(?:"[^"]*"|(\S+))(?=\s|$)')


def _menubar_socket_path() -> str:
    return os.environ.get("FMU_AX_SOCK") or _shim_attr("DEFAULT_SOCK", DEFAULT_SOCK)


def default_ax_socket_path() -> str:
    explicit = os.environ.get("FMU_AX_SOCK", "").strip()
    if explicit:
        return str(Path(explicit).expanduser())
    fmu_home = os.environ.get("FMU_HOME", "").strip()
    if fmu_home:
        return str(Path(fmu_home).expanduser() / "fmu-ax.sock")
    return _shim_attr("LIVE_SOCK", LIVE_SOCK)


def _shim_attr(name: str, default: Any) -> Any:
    shim = sys.modules.get("fmu.mac_engine")
    if shim is not None and hasattr(shim, name):
        return getattr(shim, name)
    return default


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


def request_accessibility_permission(socket_path: str | None = None) -> tuple[str, str]:
    """Ask the running fmu-ax helper to request macOS Accessibility trust.

    Returns ``(status, detail)`` where ``status`` is ``"trusted"``,
    ``"requested"``, ``"untrusted"``, ``"unsupported_helper"``, or
    ``"missing_helper"``. Only explicit ``fmu doctor --fix`` calls this.
    """
    engine_cls = _shim_attr("MacNativeEngine", MacNativeEngine)
    engine = engine_cls(socket_path=socket_path)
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


def request_screen_capture_permission(socket_path: str | None = None) -> tuple[str, str]:
    """Ask the running fmu-ax helper to request macOS Screen Recording access once.

    Returns ``(status, detail)`` where ``status`` is ``"granted"``,
    ``"requested"``, ``"denied"``, ``"unsupported_helper"``, or
    ``"missing_helper"``. Only explicit user-triggered fix/setup calls this.
    """
    engine_cls = _shim_attr("MacNativeEngine", MacNativeEngine)
    engine = engine_cls(socket_path=socket_path)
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


def _resolve_ax_binary(
    root_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> Path:
    pkg_dir = _shim_attr("PKG_DIR", PKG_DIR)
    root = _shim_attr("ROOT", ROOT)
    subproc = _shim_attr("subprocess", subprocess)

    pkg_swift = pkg_dir / "native" / "fmu_ax.swift"
    if root_dir is not None:
        repo_bin = root_dir / "bin" / "fmu-ax"
        repo_swift = root_dir / "src" / "fmu" / "native" / "fmu_ax.swift"
        swift_src = repo_swift if repo_swift.is_file() else pkg_swift
        in_checkout = repo_swift.is_file()
    elif (pkg_dir.parent / "fmu-ax").is_file() or (pkg_dir.parent / "agy-ax").is_file():
        repo_bin = pkg_dir.parent / "fmu-ax"
        swift_src = pkg_swift
        in_checkout = pkg_swift.is_file()
    else:
        repo_bin = root / "bin" / "fmu-ax"
        repo_swift = root / "src" / "fmu" / "native" / "fmu_ax.swift"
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
            prefix=f".{target_bin.name}.",
            suffix=".tmp",
            dir=str(target_bin.parent),
        )
        os.close(fd)
        tmp_compile_path = Path(tmp_compile_name)
        try:
            try:
                subproc.run(
                    ["swiftc", "-O", str(swift_src), "-o", str(tmp_compile_path)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            except (FileNotFoundError, subprocess.CalledProcessError) as exc:
                if target_bin.is_file():
                    return target_bin
                if repo_bin.is_file():
                    return repo_bin
                detail = (
                    "'swiftc' not found. Install Xcode Command Line Tools with: xcode-select --install"
                    if isinstance(exc, FileNotFoundError)
                    else (exc.stderr or "").strip()
                )
                raise RuntimeError(f"Cannot compile {swift_src}: {detail}") from exc

            identity = os.environ.get("FMU_CODESIGN_IDENTITY") or "-"
            try:
                subproc.run(
                    ["codesign", "-f", "-s", identity, "--identifier", "com.lifanbuilds.fmu-ax", str(tmp_compile_path)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f"Cannot sign fmu-ax: {(exc.stderr or '').strip()}") from exc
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

    def __init__(self, socket_path: str | None = None, *, in_daemon: bool = False) -> None:
        self._explicit_socket_path = socket_path
        self._in_daemon = in_daemon
        self._daemon_proc: subprocess.Popen[bytes] | None = None
        self._cached_ax_bin: Path | None = None
        self._last_bin_check_mono: float = 0.0

    @property
    def socket_path(self) -> str:
        return self._explicit_socket_path or default_ax_socket_path()

    @socket_path.setter
    def socket_path(self, value: str | None) -> None:
        self._explicit_socket_path = value

    def ensure_daemon(self, *, force_restart: bool = False) -> bool:
        resolve_fn = _shim_attr("_resolve_ax_binary", _resolve_ax_binary)
        subproc = _shim_attr("subprocess", subprocess)
        live_sock = _shim_attr("LIVE_SOCK", LIVE_SOCK)
        with _daemon_boot_lock:
            now_mono = time.monotonic()
            if (
                not force_restart
                and self._cached_ax_bin is not None
                and (now_mono - self._last_bin_check_mono) < 2.0
                and self._can_connect()
            ):
                return False
            ax_bin = resolve_fn()
            self._cached_ax_bin = ax_bin
            self._last_bin_check_mono = now_mono
            sock_path = Path(self.socket_path)
            sock_path.parent.mkdir(parents=True, exist_ok=True)
            boot_lock_path = Path(f"{self.socket_path}.boot.lock")
            with open(boot_lock_path, "a+", encoding="utf-8") as lock_fp:
                if fcntl is not None:
                    fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
                try:
                    # Share the running binary's metadata under the same lock used to launch it.
                    binary = ax_bin.stat()
                    identity = f"{binary.st_mtime_ns}:{binary.st_size}"
                    lock_fp.seek(0)
                    if not force_restart and self._can_connect() and lock_fp.read() == identity:
                        return False
                    old_pid = _read_lock_pid(Path(f"{self.socket_path}.lock"))
                    if self._daemon_proc and self._daemon_proc.poll() is None:
                        self._daemon_proc.terminate()
                    subproc.run(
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
                        if self.socket_path == live_sock and launchctl_bin.is_file()
                        else [str(ax_bin), "--daemon", self.socket_path]
                    )
                    spawn_env = None
                    if self.socket_path == live_sock:
                        spawn_env = {
                            k: v
                            for k, v in os.environ.items()
                            if k not in ("FMU_RUNTIME_SOCK", "FMU_LOG_DIR", "FMU_TRACE", "FMU_PARENT_PID", "PYTEST_CURRENT_TEST")
                        }
                    elif os.environ.get("FMU_HOME", "").strip():
                        extra_env: dict[str, str] = {}
                        if not os.environ.get("FMU_STOP_FILE", "").strip():
                            extra_env["FMU_STOP_FILE"] = str(stop_control.get_stop_file())
                        if not os.environ.get("FMU_PREFS", "").strip():
                            from fmu.prefs import prefs_path

                            extra_env["FMU_PREFS"] = str(prefs_path())
                        if extra_env:
                            spawn_env = {**os.environ, **extra_env}
                    proc = subproc.Popen(
                        spawn_cmd,
                        env=spawn_env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                        start_new_session=True,
                        close_fds=True,
                    )
                    stop_control.reap_process_in_background(proc, name="fmu-ax-reaper")
                    self._daemon_proc = proc
                    lock_fp.truncate(0)
                    lock_fp.write(identity)
                    lock_fp.flush()
                    for _ in range(80):
                        if self._can_connect():
                            return True
                        time.sleep(0.02)
                    return True
                finally:
                    if fcntl is not None:
                        try:
                            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
                        except OSError:
                            pass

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
        if not is_control and stop_control.is_user_stopped():
            return stop_control.USER_STOPPED_ERROR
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
        _other_payload = (
            "liveView" in req
            or "livePreview" in req
            or "popover" in req
            or "selectSession" in req
            or "menuAction" in req
            or any(
                req.get(k) is not None and req.get(k) is not False
                for k in (
                    "app",
                    "window",
                    "url",
                    "query",
                    "steps",
                    "imagePath",
                    "ocr",
                    "showDocs",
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
                )
            )
        )
        if (
            bool(req.get("getCursors"))
            and not _other_payload
            and not (req.get("reset") is not None and req.get("reset") is not False)
            and not self._can_connect()
        ):
            return "# cursors count=0"
        if (
            bool(req.get("reset"))
            and not _other_payload
            and not (req.get("getCursors") is not None and req.get("getCursors") is not False)
            and not self._can_connect()
        ):
            return "# fmu-ax state reset"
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
                if not is_control and stop_deadline is None and stop_control.is_user_stopped():
                    # Give the native interruptible step time to return its release receipt.
                    stop_deadline = time.perf_counter() + 0.15
                if stop_deadline is not None and time.perf_counter() >= stop_deadline:
                    return stop_control.USER_STOPPED_ERROR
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
                return stop_control.USER_STOPPED_ERROR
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
            elif req.get("diff") is True or any(l.startswith(("+ ", "~ ", "- ")) for l in out.splitlines()[1:6]):
                mode_out = "diff"
            else:
                mode_out = "snapshot"
            errs = [
                sanitize_error(l[len("! errors: "):] if l.startswith("! errors: ") else l)
                for l in out.splitlines()
                if l.startswith(("! errors:", "Error:"))
            ]
            _shim_attr("record_perf_event", record_perf_event)(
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

    def reset(self, bounds_agents: set[str] | None = None) -> str:
        if bounds_agents is not None:
            self.bounds_agents = bounds_agents
        if not self._can_connect():
            return "# fmu-ax state reset"
        return self.execute({"reset": True})

    def shutdown(self, stop_daemon: bool = False) -> None:
        if stop_daemon:
            if self._daemon_proc and self._daemon_proc.poll() is None:
                self._daemon_proc.terminate()
            if self.socket_path != DEFAULT_SOCK:
                _shim_attr("subprocess", subprocess).run(
                    ["pkill", "-f", f"fmu-ax --daemon {self.socket_path}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            for p in (Path(self.socket_path), Path(f"{self.socket_path}.bin")):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
