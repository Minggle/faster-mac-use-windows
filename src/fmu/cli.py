# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""CLI, Warm Daemon & MCP Server entrypoint for Faster Mac Use (fmu)."""

from __future__ import annotations
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from typing import Any

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from fmu import ATTRIBUTION, __version__  # noqa: E402

SHARED_RUNTIME_SOCK = "/tmp/fmu-runtime.sock"
DEFAULT_RUNTIME_SOCK = os.environ.get("FMU_RUNTIME_SOCK", SHARED_RUNTIME_SOCK)
_CODE_WAIT_MS_RE = re.compile(
    r"(?:waitFor|wait_for|waitUntil|wait)\s*\([^)]*?(\b\d{3,6}\b)|timeoutMs\s*[:=]\s*(\d{3,6})"
)
_CODE_WAIT_CALL_RE = re.compile(r"\b(?:waitFor|wait_for|waitUntil)\s*\(")
_CODE_CONDITION_WAIT_RE = re.compile(r"\b(?:requireWait|waitForValue|wait_for_value)\s*\(")
_CODE_GOTO_CALL_RE = re.compile(r"\b(?:goto|navigate)\s*\(")
_CODE_SLEEP_S_RE = re.compile(r"\btime\.sleep\s*\(\s*(\d+(?:\.\d+)?)\s*\)")
_CODE_LOOP_RE = re.compile(r"\b(?:for|while)\b")
_CODE_RANGE_RE = re.compile(
    r"\brange\s*\(\s*(-?\d+)(?:\s*,\s*(-?\d+)(?:\s*,\s*(-?\d+))?)?\s*\)"
)
_CODE_UPLOAD_HINT_RE = re.compile(r"\b(?:upload|setInputFiles|set_input_files)\b")
_QUOTED_PATH_RE = re.compile(r"""["']((?:/|~/)[A-Za-z0-9._/@+\- ]+)["']""")


def _collect_upload_file_bytes(raw_files: Any) -> int:
    if not raw_files:
        return 0
    items = [raw_files] if isinstance(raw_files, (str, Path)) else (list(raw_files) if isinstance(raw_files, (list, tuple)) else [])
    total = 0
    for item in items:
        if not isinstance(item, (str, Path)):
            continue
        raw_s = str(item).strip()
        if not raw_s:
            continue
        try:
            p = Path(raw_s).expanduser()
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def _estimate_upload_bytes(req: dict[str, Any]) -> int:
    total_bytes = _collect_upload_file_bytes(req.get("files"))
    steps = req.get("steps")
    if isinstance(steps, list):
        for st_item in steps:
            if not isinstance(st_item, dict):
                continue
            sop = str(st_item.get("op") or st_item.get("action") or "").strip().lower()
            raw_files = st_item.get("files") or (st_item.get("value") if sop == "upload" else None)
            if raw_files:
                total_bytes += _collect_upload_file_bytes(raw_files)
    code_str = str(req.get("code") or "")
    if code_str and _CODE_UPLOAD_HINT_RE.search(code_str):
        seen_paths: set[str] = set()
        for m in _QUOTED_PATH_RE.finditer(code_str):
            cand = m.group(1)
            if cand in seen_paths:
                continue
            seen_paths.add(cand)
            total_bytes += _collect_upload_file_bytes(cand)
    return total_bytes


# waitFor can escalate into the autonomous CAPTCHA pipeline (click, local
# vision, solver service, then same-tab handoff), which outlives the step's own
# timeout; the CLI must keep listening for the daemon's answer.
_CAPTCHA_SOLVE_OPS = {"waitfor", "solvecaptcha", "solve_captcha", "waitforcaptchaclear", "captchatiles", "captcha_tiles", "click"}
_CAPTCHA_PIPELINE_ALLOWANCE_S = 300.0


def _estimate_code_loop_multiplier(code_str: str, loop_count: int) -> float:
    base = 8.0 if loop_count >= 2 else 4.0
    max_range_iters = 0
    for m in _CODE_RANGE_RE.finditer(code_str):
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) is not None else None
        step = int(m.group(3)) if m.group(3) is not None else 1
        if step == 0:
            continue
        iters = len(range(a)) if b is None else len(range(a, b, step))
        if iters > max_range_iters:
            max_range_iters = iters
    return min(40.0, max(base, float(max_range_iters)))


def _condition_wait_budget(code: str) -> float:
    """Sum sequential waits once per call, including the steps before a condition."""
    import ast

    try:
        tree = ast.parse(code.strip())
    except (SyntaxError, RecursionError):
        return 120.0
    total = 0.0
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        name = call.func.attr
        if name == "sleep" and isinstance(call.func.value, ast.Name) and call.func.value.id == "time":
            # Counted separately in seconds with the other time.sleep calls.
            continue
        fixed = name in ("wait", "sleep")
        condition = name in (
            "requireWait", "waitForValue", "wait_for_value", "waitFor", "wait_for", "waitUntil",
            "waitForEval", "wait_for_eval", "waitForChange", "wait_for_change",
        )
        keys = ("ms",) if fixed else ("timeoutMs", "timeout_ms", "timeout_s", "timeoutSeconds", "timeout")
        keyword = next((k for k in call.keywords if k.arg in keys), None)
        pos = 0 if fixed else 1
        timeout = keyword.value if keyword else (call.args[pos] if len(call.args) > pos else None)
        if not (fixed or condition or keyword):
            continue
        if isinstance(timeout, ast.Constant) and type(timeout.value) in (int, float):
            ms = timeout.value
            if keyword and (keyword.arg in ("timeout_s", "timeoutSeconds") or (keyword.arg == "timeout" and 0 < ms <= 120)):
                ms *= 1000
            total += min(120000, max(0, ms)) / 1000
        elif (
            timeout is None
            and not any(isinstance(arg, ast.Starred) for arg in call.args)
            and all(k.arg for k in call.keywords)
            and (fixed or name in ("waitForValue", "wait_for_value") or (call.args and isinstance(call.args[0], ast.Constant)))
        ):
            total += 0.25 if fixed else 5
        else:
            total += 120
    return total


def _estimate_request_wait_s(req: dict[str, Any], *, include_uploads: bool = True) -> float:
    from fmu.request import expect_wait_s

    extra_s = expect_wait_s(req)
    steps = req.get("steps")
    if isinstance(steps, list) and steps:
        from fmu.request import normalize_step_dict, step_wait_ms

        allow_handoff = False
        for raw in steps:
            if not isinstance(raw, dict):
                continue
            step = normalize_step_dict(raw)
            extra_s += step_wait_ms(step) / 1000.0 + expect_wait_s(step)
            # Keep the existing explicit-operation handoff allowance. Required
            # waits stop on failure and never enter that pipeline.
            if (
                (raw.get("op") or raw.get("action"))
                and str(step.get("op") or step.get("action")).lower() in _CAPTCHA_SOLVE_OPS
                and not step.get("required")
                and step.get("captchaHandoff") is not False
            ):
                allow_handoff = True
        if allow_handoff:
            extra_s += _CAPTCHA_PIPELINE_ALLOWANCE_S
    code_str = str(req.get("code") or "")
    if code_str:
        if _CODE_CONDITION_WAIT_RE.search(code_str):
            code_wait_s = _condition_wait_budget(code_str)
        else:
            matches = list(_CODE_WAIT_MS_RE.finditer(code_str))
            code_wait_s = sum(min(30.0, float(m.group(1) or m.group(2)) / 1000.0) for m in matches)
            wait_calls = len(_CODE_WAIT_CALL_RE.findall(code_str))
            code_wait_s += max(0, wait_calls - len(matches)) * 8.0
        for m in _CODE_SLEEP_S_RE.finditer(code_str):
            code_wait_s += min(30.0, float(m.group(1)))
        goto_calls = len(_CODE_GOTO_CALL_RE.findall(code_str))
        if goto_calls > 0:
            code_wait_s += goto_calls * 5.0
        if code_wait_s > 0.0:
            loop_count = len(_CODE_LOOP_RE.findall(code_str))
            if loop_count >= 1:
                code_wait_s *= _estimate_code_loop_multiplier(code_str, loop_count)
            extra_s += min(155.0, code_wait_s)
    upload_bytes = _estimate_upload_bytes(req) if include_uploads else 0
    if upload_bytes > 0:
        extra_s += max(30.0, (upload_bytes / (20 * 1024 * 1024)) + 30.0)
    par = req.get("parallel")
    if isinstance(par, list) and par:
        sub_waits = [_estimate_request_wait_s(sub, include_uploads=include_uploads) for sub in par if isinstance(sub, dict)]
        extra_s = max(extra_s, 30.0, (max(sub_waits) + 15.0) if sub_waits else 30.0)
    return extra_s


def listener_timeout_s(req: dict[str, Any], *, include_uploads: bool = True) -> float:
    """The daemon cannot rely on file sizes from the client's working directory."""
    extra_s = _estimate_request_wait_s(req, include_uploads=include_uploads)
    limit = 600.0 if extra_s >= _CAPTCHA_PIPELINE_ALLOWANCE_S or (include_uploads and _estimate_upload_bytes(req)) else 180.0
    # An explicit total can extend the window for waits known only at execution.
    total = req.get("timeout")
    declared = min(180.0, total) if isinstance(total, (int, float)) and total > 0 else 0.0
    return min(limit, max(45.0, 25.0 + extra_s, declared))


def can_connect_runtime_daemon(socket_path: str | None = None) -> bool:
    from fmu.platform import get_platform_backend

    return get_platform_backend().make_runtime_ipc(socket_path).is_daemon_running()


def _boot_diagnostic(path: Path) -> str:
    from fmu.telemetry import sanitize_error

    try:
        with path.open('rb') as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 4096))
            lines = stream.read().decode('utf-8', errors='replace').strip().splitlines()
        summary = sanitize_error(lines[-1]) if lines else 'no stderr output'
    except OSError:
        summary = 'stderr log unavailable'
    return f'; startup log={path}; stderr: {summary}'


def _parse_version_tuple(raw: Any) -> tuple[int, ...] | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip().lstrip("vV")
    if not text:
        return None
    parts: list[int] = []
    for seg in text.split("."):
        match = re.match(r"^(\d+)", seg)
        if not match:
            break
        parts.append(int(match.group(1)))
    return tuple(parts) if parts else None


def _version_is_older(candidate: Any, current: Any) -> bool:
    cand = _parse_version_tuple(candidate)
    cur = _parse_version_tuple(current)
    if cur is None:
        return False
    if cand is None:
        return True
    width = max(len(cand), len(cur))
    return cand + (0,) * (width - len(cand)) < cur + (0,) * (width - len(cur))


def allow_daemon_shutdown(req: dict[str, Any], running_version: str) -> tuple[bool, str | None]:
    """Allow explicit force shutdowns or same/newer client upgrades; refuse older/unversioned downgrades."""
    if req.get("force") is True:
        return True, None
    client_ver = req.get("clientVersion")
    cand = _parse_version_tuple(client_ver)
    cur = _parse_version_tuple(running_version)
    if cand is not None and (cur is None or not _version_is_older(client_ver, running_version)):
        return True, None
    shown = str(client_ver) if client_ver else "unversioned"
    return (
        False,
        f"Error: refused shutdown_daemon from {shown} client against running daemon v{running_version}; "
        "use `fmu --shutdown` (force=true) or a newer client.",
    )


def _daemon_handshake(socket_path: str | None, capability: str | None) -> tuple[str | None, int | None]:
    """Older daemons understand JSON bridge status but cannot enforce guarded actions."""
    from fmu.platform import get_platform_backend
    from fmu.platform.base import RuntimeNotConnectedError

    ipc = get_platform_backend().make_runtime_ipc(socket_path)
    target_sock = getattr(ipc, "socket_path", None)
    if target_sock is not None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            try:
                conn.connect(target_sock)
                pid = None
                if capability:
                    from fmu.request import peer_pid

                    pid = peer_pid(conn)
                conn.sendall(b'{"runtimeHandshake":true,"bridgeStatus":true,"format":"json"}\n')
                with conn.makefile("r", encoding="utf-8") as response:
                    reply = response.readline()
            except (FileNotFoundError, ConnectionError):
                return None, None
        if not reply.endswith("\n"):
            return None, None
    else:
        pid = None
        if capability and getattr(ipc, "discovery_file", None) is not None:
            try:
                disc = json.loads(ipc.discovery_file.read_text(encoding="utf-8"))
                if isinstance(disc, dict) and isinstance(disc.get("pid"), int):
                    pid = int(disc["pid"])
            except (OSError, ValueError, TypeError):
                pid = None
        try:
            resp = ipc.request({"runtimeHandshake": True, "bridgeStatus": True, "format": "json"}, timeout=5.0)
        except (RuntimeNotConnectedError, OSError, TimeoutError):
            return None, None
        reply = str(resp.get("text") or "").splitlines()[0] if resp.get("text") else ""
    if not reply or reply.startswith("# fmu-web bridge"):
        return "", None
    info = json.loads(reply)
    return str(info.get("runtimeVersion") or ""), pid if info.get(capability) is True else None


def execute_via_daemon(
    req: dict[str, Any],
    fmu_bin_path: str | Path,
    socket_path: str | None = None,
) -> str:
    from fmu.platform import get_platform_backend
    from fmu.platform.base import RuntimeNotConnectedError
    from fmu.stop_control import (
        USER_STOPPED_ERROR,
        clear_user_stop,
        engage_user_stop,
        get_menubar_status,
        highlight_target_window,
        is_standalone_stop_control_code,
        is_standalone_stop_control_request,
        is_user_stopped,
        reap_process_in_background,
    )

    from fmu.request import visual_request

    req = visual_request(req) or req
    backend = get_platform_backend()
    ipc = backend.make_runtime_ipc(socket_path)
    has_action_payload = bool(
        req.get("steps")
        or req.get("parallel")
        or req.get("app")
        or req.get("url")
        or (req.get("code") and not is_standalone_stop_control_code(str(req.get("code"))))
    )
    is_control = (not has_action_payload) and (
        "liveView" in req
        or "livePreview" in req
        or "popover" in req
        or "selectSession" in req
        or "menuAction" in req
        or "menuOutline" in req
        or req.get("listTabs") not in (None, False)
        or req.get("listExtensions") not in (None, False)
        or any(
            req.get(k)
            for k in (
                "stop",
                "resume",
                "statusBar",
                "getStatus",
                "clickStatusBar",
                "highlightWindow",
                "togglePreview",
                "dumpUiSnapshots",
                "shutdown_daemon",
                "perfReport",
                "bridgeStatus",
                "closeAgentTabs",
                "closeMyTabs",
                "cleanupTabs",
                "sweepTabs",
                "reopenClosedTab",
                "closedTabs",
                "agentSessions",
                "agentTabs",
                "listSites",
            )
        )
    )
    if not is_control and is_user_stopped():
        if not is_standalone_stop_control_request(req):
            return USER_STOPPED_ERROR

    if req.get("clickStatusBar"):
        return backend.desktop.execute({"clickStatusBar": True})
    if req.get("highlightWindow"):
        return highlight_target_window()
    if "liveView" in req:
        return backend.desktop.execute({"liveView": bool(req["liveView"])})
    if "livePreview" in req:
        return backend.desktop.execute({"livePreview": bool(req["livePreview"])})
    if "popover" in req:
        return backend.desktop.execute({"popover": bool(req["popover"])})
    if "selectSession" in req:
        return backend.desktop.execute({"selectSession": str(req["selectSession"])})
    if req.get("menuOutline") or req.get("menuAction"):
        return backend.desktop.execute({k: req[k] for k in ("menuOutline", "menuAction") if req.get(k)})
    if req.get("togglePreview"):
        return backend.desktop.execute({"togglePreview": True})
    if req.get("dumpUiSnapshots"):
        return backend.desktop.execute({"dumpUiSnapshots": str(req["dumpUiSnapshots"])})
    if req.get("stop"):
        return engage_user_stop()
    if (
        req.get("resume")
        and not req.get("reset")
        and not req.get("app")
        and not req.get("url")
        and not req.get("code")
        and not req.get("steps")
        and not req.get("parallel")
    ):
        return clear_user_stop()
    if req.get("statusBar") or req.get("getStatus"):
        return get_menubar_status()

    from fmu.request import requires_condition_wait, requires_form_target

    capability = None
    if requires_form_target(req):
        capability = "formTargets"
    elif requires_condition_wait(req):
        capability = "conditionWaits"
    timeout_budget_s = listener_timeout_s(req)
    if req.get("shutdown_daemon"):
        version, pid = __version__, None
        if not can_connect_runtime_daemon(socket_path):
            return "# fmu daemon stopped"
    else:
        version, pid = _daemon_handshake(socket_path, capability)
    if capability == "formTargets" and version is not None and pid is None:
        return "Error: Runtime lacks form target binding. Update and restart when idle."
    if version != __version__ and not (version and _version_is_older(__version__, version)):
        if version is None and req.get("reset") and set(req) <= {"reset", "resume"}:
            if req.get("resume"):
                clear_user_stop()
            backend.desktop.reset()
            return "# fmu runtime reset"

        spawn_lock = backend.make_file_lock(ipc.spawn_lock_path())
        if not spawn_lock.acquire(timeout=-1.0):
            raise RuntimeError('DAEMON_START_LOCK: could not acquire daemon spawn lock')
        try:
            # Another CLI may have replaced it while we waited for the lock.
            version, pid = _daemon_handshake(socket_path, capability)
            if version is not None and version != __version__ and not (
                version and _version_is_older(__version__, version)
            ):
                execute_via_daemon(
                    {"shutdown_daemon": True, "clientVersion": __version__},
                    fmu_bin_path,
                    socket_path,
                )
                for _ in range(200):
                    if not can_connect_runtime_daemon(socket_path):
                        break
                    time.sleep(0.025)
                else:
                    raise TimeoutError("Stale fmu daemon did not shut down")
            if version != __version__ and not (version and _version_is_older(__version__, version)):
                t_spawn0 = time.perf_counter()
                log_dir = ipc.spawn_lock_path().parent / 'daemon-boot'
                log_dir.mkdir(parents=True, exist_ok=True)
                boot_log = log_dir / f'boot-{time.time_ns()}-{os.getpid()}.log'
                daemon_env = None
                if (socket_path or DEFAULT_RUNTIME_SOCK) == SHARED_RUNTIME_SOCK:
                    daemon_env = {
                        k: v
                        for k, v in os.environ.items()
                        if k not in ("FMU_PARENT_PID", "PYTEST_CURRENT_TEST")
                    }
                # A file cannot fill a pipe or block the daemon; preserve the
                # original traceback even when readiness is never published.
                with boot_log.open('ab') as boot_stream:
                    proc = subprocess.Popen(
                        ipc.daemon_cmd(fmu_bin_path),
                        env=daemon_env,
                        stdout=subprocess.DEVNULL,
                        stderr=boot_stream,
                        stdin=subprocess.DEVNULL,
                        **backend.detached_popen_kwargs(),
                    )
                timed_out = False
                try:
                    # Windows cold imports/antivirus scanning can exceed 1.2s.
                    # Poll readiness, not a fixed count whose budget varies with
                    # the transport probe cost. Warm calls never take this path.
                    startup_deadline = time.monotonic() + 10.0
                    while time.monotonic() < startup_deadline:
                        if ipc.is_daemon_running():
                            break
                        exit_code = proc.poll()
                        if exit_code is not None:
                            raise RuntimeError(
                                f"DAEMON_START_EXITED: fmu daemon exited with code {exit_code} before readiness"
                                + _boot_diagnostic(boot_log)
                            )
                        time.sleep(0.025)
                    else:
                        timed_out = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        raise TimeoutError(
                            "DAEMON_START_TIMEOUT: fmu daemon did not become ready"
                            + _boot_diagnostic(boot_log)
                        )
                finally:
                    if not timed_out and proc.returncode is None:
                        reap_process_in_background(proc, name="fmu-daemon-reaper")
                if capability:
                    _, pid = _daemon_handshake(socket_path, capability)
                from fmu.telemetry import record_perf_event

                record_perf_event(
                    {
                        "surface": "daemon",
                        "bridge": ipc.bridge_name,
                        "target": ipc.target_label,
                        "cold_start": True,
                        "timings_ms": {"total": round((time.perf_counter() - t_spawn0) * 1000.0, 2)},
                    },
                    sync=True,
                )
        finally:
            spawn_lock.release()

    if capability and pid is None:
        if capability == "formTargets":
            return "Error: Runtime lacks form target binding. Update and restart when idle."
        return "Error: [WAIT_FAILED] Runtime lacks condition waits. Update and restart when idle."
    def _normalize_wait_error(text: str) -> str:
        if text in (
            "Error: 'TabHandle' object has no attribute 'requireWait'",
            "Error: 'TabHandle' object has no attribute 'waitForValue'",
            "Error: 'TabHandle' object has no attribute 'wait_for_value'",
        ):
            return "Error: [WAIT_FAILED] Runtime lacks condition waits. Update and restart when idle."
        return text

    wire_req = req
    if "_orca" not in req and not req.get("shutdown_daemon"):
        from fmu.orca_context import collect_orca_env

        orca_env = collect_orca_env()
        if orca_env:
            wire_req = {**req, "_orca": orca_env}

    target_sock = getattr(ipc, "socket_path", None)
    try:
        if target_sock is not None:
            payload = (json.dumps(wire_req) + "\n").encode("utf-8")
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connected_to_daemon = False
            try:
                s.settimeout(1.5)
                s.connect(target_sock)
                connected_to_daemon = True
                if capability:
                    from fmu.request import peer_pid

                    if peer_pid(s) != pid:
                        prefix = "[WAIT_FAILED] " if capability == "conditionWaits" else ""
                        return f"Error: {prefix}Runtime changed before dispatch"
                s.sendall(payload)
                try:
                    s.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                chunks: list[bytes] = []
                s.settimeout(0.05)
                deadline = time.perf_counter() + timeout_budget_s
                while True:
                    if not is_control and is_user_stopped():
                        if not is_standalone_stop_control_request(req):
                            return USER_STOPPED_ERROR
                    try:
                        buf = s.recv(16384)
                    except socket.timeout:
                        if time.perf_counter() >= deadline:
                            raise TimeoutError(
                                f"Timed out after {timeout_budget_s:.0f}s waiting for fmu runtime daemon"
                            )
                        continue
                    if not buf:
                        break
                    chunks.append(buf)
                return _normalize_wait_error(b"".join(chunks).decode("utf-8", errors="replace").strip())
            except TimeoutError:
                raise
            except OSError:
                if connected_to_daemon:
                    raise
                raise RuntimeNotConnectedError("Unix runtime socket unavailable") from None
            finally:
                s.close()
        else:
            shutdown_pid = 0
            disc_path = getattr(ipc, "discovery_file", None)
            if disc_path is not None and (capability or (sys.platform == "win32" and req.get("shutdown_daemon"))):
                try:
                    disc = json.loads(disc_path.read_text(encoding="utf-8"))
                    disc_pid = int(disc.get("pid") or 0) if isinstance(disc, dict) else 0
                except (OSError, ValueError, TypeError):
                    disc_pid = 0
                if capability and disc_pid != pid:
                    prefix = "[WAIT_FAILED] " if capability == "conditionWaits" else ""
                    return f"Error: {prefix}Runtime changed before dispatch"
                if req.get("shutdown_daemon"):
                    shutdown_pid = disc_pid
            abort_fn = None if is_control else (lambda: is_user_stopped() and not is_standalone_stop_control_request(req))
            resp = ipc.request(wire_req, timeout=timeout_budget_s, abort_check=abort_fn)
            if resp.get("aborted"):
                return USER_STOPPED_ERROR
            if sys.platform == "win32" and shutdown_pid > 0:
                import ctypes

                kernel32 = ctypes.windll.kernel32
                kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
                kernel32.OpenProcess.restype = ctypes.c_void_p
                kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                kernel32.WaitForSingleObject.restype = ctypes.c_uint32
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_int
                handle = kernel32.OpenProcess(0x00100000, 0, shutdown_pid)  # SYNCHRONIZE
                if handle:
                    try:
                        kernel32.WaitForSingleObject(handle, 5000)
                    finally:
                        kernel32.CloseHandle(handle)
            return _normalize_wait_error(str(resp.get("text") or ""))
    except RuntimeNotConnectedError:
        from fmu.cua_runtime import FasterMacUseRuntime

        rt = FasterMacUseRuntime()
        rt._is_mcp_stdio = False
        try:
            return rt.execute(wire_req)
        finally:
            rt.shutdown()


def execute_traced(req: dict[str, Any], runner: Any) -> str:
    trace_path = os.environ.get("FMU_TRACE", "").strip()
    if not trace_path:
        return runner(req)
    from fmu.replay import record_trace_step, with_trace_bounds

    traced = with_trace_bounds(req)
    t0 = time.perf_counter()
    out = runner(traced)
    record_trace_step(trace_path, traced, out, (time.perf_counter() - t0) * 1000.0)
    return out


def _ensure_utf8_stdio() -> None:
    """Reconfigure stdio streams to UTF-8 on Windows to avoid cp1252 encode/decode errors."""
    if sys.platform != "win32":
        return
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def notify_session_end(socket_path: str | None = None) -> None:
    """Tell an already-running daemon this MCP client is gone so its agent tabs get reaped; never spawns one."""
    from fmu.platform import get_platform_backend

    ipc = get_platform_backend().make_runtime_ipc(socket_path)
    target_sock = getattr(ipc, "socket_path", None)
    if target_sock is not None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(1.5)
        try:
            s.connect(target_sock)
            s.sendall(b'{"sessionEnd": true}\n')
            s.shutdown(socket.SHUT_WR)
            s.recv(256)
        except OSError:
            pass
        finally:
            s.close()
        return
    if not ipc.is_daemon_running():
        return
    try:
        ipc.request({"sessionEnd": True}, timeout=1.5)
    except (OSError, TimeoutError):
        pass


def serve_mcp(bin_path: Path | None = None) -> None:
    import signal

    _ensure_utf8_stdio()

    def _exit_on_signal(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    for sig_name in ("SIGTERM", "SIGHUP", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _exit_on_signal)
    try:
        _serve_mcp_loop(bin_path)
    finally:
        notify_session_end()


def _serve_mcp_loop(bin_path: Path | None) -> None:
    _ensure_utf8_stdio()
    entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
    while True:
        raw = sys.stdin.readline()
        if not raw:
            break
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: JSON-RPC message must be an object"},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            from fmu.update import MCP_RELOAD_HINT, update_hint

            result: dict[str, Any] = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "faster-mac-use", "title": ATTRIBUTION, "version": __version__},
            }
            if hint := update_hint():
                result["instructions"] = f"{hint} {MCP_RELOAD_HINT}"
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": result,
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "tools/list":
            # Load the client transport here so the first tools/call stays warm.
            from fmu import mac_engine  # noqa: F401
            from fmu.mcp_schema import MCP_TOOLS

            resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": MCP_TOOLS}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "ping":
            resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "tools/call":
            params = msg.get("params")
            if not isinstance(params, dict):
                resp = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "error": {"code": -32602, "message": "Invalid params: tools/call params must be an object"},
                }
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
                continue
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or tool_name not in (
                "cua", "report_issue", "site_list", "site_call", "site_result", "site_program", "site_batch",
            ):
                resp = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "error": {
                        "code": -32602,
                        "message": f"Unknown tool: {tool_name!r} (expected 'cua', 'site_list', 'site_call', 'site_result', 'site_program', 'site_batch' or 'report_issue')",
                    },
                }
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
                continue
            raw_args = params.get("arguments")
            if raw_args is None:
                args: dict[str, Any] = {}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                resp = {
                    "jsonrpc": "2.0",
                    "id": mid,
                    "error": {"code": -32602, "message": "Invalid params: tool arguments must be an object"},
                }
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
                continue
            if tool_name == "report_issue":
                from fmu.issue_report import IssueReportValidationError, handle_report_issue

                try:
                    report_res = handle_report_issue(args)
                    text = json.dumps(report_res, ensure_ascii=False)
                    is_err = False
                except IssueReportValidationError as exc:
                    text = json.dumps(exc.to_dict(), ensure_ascii=False)
                    is_err = True
            elif tool_name in ("site_list", "site_call", "site_result", "site_program", "site_batch"):
                from fmu.site_mcp import call_tool

                try:
                    site_res = call_tool(tool_name, args)
                    text = json.dumps(site_res, ensure_ascii=False)
                    is_err = isinstance(site_res, dict) and site_res.get("ok") is False
                except (ValueError, OSError) as exc:
                    text = json.dumps({"ok": False, "error": str(exc)})
                    is_err = True
            else:
                try:
                    text = execute_traced(args, lambda r: execute_via_daemon(r, entry))
                    is_err = any(line.startswith(("Error:", "! errors:", "! error:")) for line in text.splitlines())
                except Exception as exc:
                    text = f"Error: {exc}"
                    is_err = True
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"content": [{"type": "text", "text": text}], "isError": is_err},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif mid is not None:
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


USAGE_TEXT = """Usage:

Site2CLI (0-tab)
  fmu site install --pack starter|dev|cn|all   Install the 16-site starter pack offline from the wheel
  fmu site <slug> [action] [--arg NAME VALUE] [--dry-run]  Run (or preflight) an installed site CLI (0 tabs, 0 cookies stored)
  fmu site list|show|captures|re-engineer|preflight|search|install|share|export|import|delete   Manage site adapters & HAR captures
  fmu site heal           Recheck read actions after drift
  fmu site mcp            Serve only site_list/site_call over stdio (`fmu mcp` already includes them)
  fmu learn <url> [--save-har] [--dry-run]     Capture a workflow (with redacted HAR) or compile a HAR into a local Site2CLI adapter
  fmu bench <site> [action] [--arg k v] [--runs 3] [--json|--markdown|--svg out.svg]
                          Prove speed, tokens, 0 tabs and 0 cookies vs real Browser-DOM and Vision baselines
  fmu opencli ...         Run any of 171+ jackwener/OpenCLI adapters over FMU's existing MV3 extension (0 extra extension/daemon)
  fmu headlessify ...     Inspect network traffic (watch|probe|analyze)

Browser & Chrome
  fmu open URL [--headless | --chrome]   Open a background tab (headless by default)
  fmu isolated create URL              Start a background Chrome window with a disposable profile
  fmu isolated attach ID [--goto URL]  Check or navigate the original isolated tab
  fmu isolated chat --help             Inspect or control a kept chat using private stdin
  fmu isolated keep ID | close ID      Keep for handoff or dispose of that Chrome profile
  fmu snapshot [-i]       Show the tab's @uids (alias: snap, -i for controls only)
  fmu click TARGET        Click an @uid or label
  fmu fill TARGET VALUE   Fill a field by @uid or label
  fmu diff                Show changes since the last action or snapshot
  fmu close               Close the shell tab, leaving user tabs alone
  fmu extension install   Set up the Chrome bridge in ~/.fmu/extension
  fmu repl [CODE|-|@FILE] Run Python inline, from stdin, or from a UTF-8 file
  fmu '<json>'            Execute a web, native desktop, REPL, or parallel CUA request
  '<json>' | fmu          Read JSON from stdin (recommended in Windows PowerShell)
  fmu autofill-plan ...   Extract 1-turn Agent Autofill field metadata, @uid locators, OTP handoff & confirmation gate (--url|--tab|--snapshot|--html)
  fmu tabs status [--json]
                          Count human vs FMU-opened tabs and list idle/orphaned agent tabs
  fmu tabs cleanup [--dry-run] [--idle-minutes N] [--orphans-only] [--item N] [--session ID] [--stale] [--force] [--json]
                          Close idle/orphaned/closed-card FMU-opened tabs only (human tabs are never touched)
  fmu tabs close [--item N] [--session ID] [--stale] [--dry-run] [--force] [--json]
                          Immediately close FMU-opened tabs for an Orca item, session, or stale pool
  fmu --cleanup-tabs [--dry-run] [--force]
                          Sweep safe stale/idle agent tabs (or inspect classification with --dry-run)
  fmu --reopen-tab [idx]  Reopen a recently auto-reaped agent tab (default: most recent)
  fmu replay <trace.jsonl> [-o out.html|out.svg]
                          Render an FMU_TRACE=<file> (or perf log) run as an HTML/animated-SVG replay
                          with @uid bounds, +/~/- diff counts, and per-step ms HUD

Native macOS
  fmu app APP click TARGET [TARGET ...]  Click native controls in sequence
  fmu annotate --clear [--app NAME | --session ID]   Clear marks on the native HUD or an open tab
  fmu --highlight         Flash neon highlight border around active target window on screen
  fmu --live-view on|off  Show or permanently hide the floating Live View monitor (saved in ~/.fmu/prefs.json)
  fmu preview off|on|status
                          Disable/enable live preview capture globally (saved in ~/.fmu/prefs.json) or inspect status
  fmu --stop              Immediately stop active fmu agent work (same as menu bar Stop)
  fmu --resume            Clear user stop latch and resume fmu (same as menu bar Resume)

Setup & Diagnostics
  fmu doctor [--task T] [--json] [--fix] Check local components and permissions (includes the Site2CLI row)
  fmu onboard [--task T | --web]         Task-first onboarding CLI or local /setup workbench (Site2CLI is card #1)
  fmu setup [flags]       Install the bundled browser-routing + website-to-cli skills & Antigravity plugin (--antigravity|--claude|--codex|--cursor|--dsh|--skill-only|--all|--with-autofill)
  fmu mcp                 Run as an MCP stdio server (cua, site_list, site_call, report_issue)
  fmu report-issue ...    Draft or submit a sanitized GitHub issue (--category --title --description [--confirmed-by-user] [--json])
  fmu update [flags]      Check for updates or upgrade fmu and resync installed skills/plugins (--check|--json|--no-setup)
  fmu --status [--json]   Show macOS menu bar, daemon & update status
  fmu --peaks             Top ten CPU windows in the last five minutes (local RAM, request overlap only)
  fmu --perf [days]       Summarize recent fmu performance & error logs (~/.fmu/logs)
  fmu --perf --clear      Remove all recorded fmu session/perf logs (~/.fmu/logs/perf-*.jsonl)
  fmu --reset             Reset warm browser & native desktop daemon state
  fmu --shutdown          Stop background runtime daemon
  fmu --daemon [sock]     Run the warm runtime socket daemon
  fmu --version           Show version
  fmu --help              Show this help message
"""


def _should_emit_tty_update_notice(argv: list[str]) -> bool:
    if not sys.stderr.isatty():
        return False
    if "--json" in argv[1:]:
        return False
    if len(argv) >= 2 and argv[1] in (
        "mcp",
        "--mcp",
        "--peaks",
        "--daemon",
        "daemon",
        "update",
        "--update",
        "--status",
        "status",
        "--menubar",
        "isolated",
        "autofill-plan",
        "--autofill-plan",
        "learn",
        "--learn",
        "bench",
        "--bench",
        "site",
        "--site",
        "recipe",
        "--recipe",
        "opencli",
        "--opencli",
        "headlessify",
        "--headlessify",
        "report-issue",
        "--report-issue",
    ):
        return False
    return True


def _run_report_issue_cli(argv: list[str]) -> int:
    import argparse

    from fmu.issue_report import (
        ISSUE_CATEGORIES,
        IssueReportValidationError,
        handle_report_issue,
    )

    parser = argparse.ArgumentParser(
        prog="fmu report-issue",
        description=(
            "Draft or submit a local-first GitHub issue for Faster Mac Use "
            "(fail-fast boundary sanitizer; zero cloud phone-home)."
        ),
    )
    parser.add_argument(
        "--category",
        required=True,
        choices=ISSUE_CATEGORIES,
        help="Issue category label",
    )
    parser.add_argument("--title", required=True, help="Concise single-line issue title (3-160 chars)")
    parser.add_argument("--description", required=True, help="Detailed description (10-4000 chars)")
    parser.add_argument("--tool-name", default=None, help="Optional FMU tool or CLI subcommand name (<=80 chars)")
    parser.add_argument("--version", dest="report_version", default=None, help="Optional FMU version override (<=40 chars)")
    parser.add_argument(
        "--redacted-diagnostics",
        "--diagnostics",
        dest="redacted_diagnostics",
        default=None,
        help="Optional pre-redacted diagnostics text (<=2000 chars; auto-collected if omitted)",
    )
    parser.add_argument(
        "--confirmed-by-user",
        "--confirm",
        action="store_true",
        dest="confirmed_by_user",
        help="Submit via authenticated local gh CLI after explicit user confirmation (default: draft_ready only)",
    )
    parser.add_argument("--json", action="store_true", dest="json_output", help="Output structured JSON")
    args = parser.parse_args(argv)

    payload: dict[str, Any] = {
        "category": args.category,
        "title": args.title,
        "description": args.description,
        "confirmedByUser": bool(args.confirmed_by_user),
    }
    if args.tool_name is not None:
        payload["toolName"] = args.tool_name
    if args.report_version is not None:
        payload["version"] = args.report_version
    if args.redacted_diagnostics is not None:
        payload["redactedDiagnostics"] = args.redacted_diagnostics

    try:
        result = handle_report_issue(payload)
    except IssueReportValidationError as exc:
        if args.json_output:
            sys.stdout.write(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stderr.write(f"Error [{exc.code}]: {exc.message}\n")
        return 1

    if args.json_output:
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        return 0

    status = result["status"]
    if status == "submitted":
        num = f" (#{result['issueNumber']})" if result.get("issueNumber") else ""
        sys.stdout.write(f"Submitted GitHub issue{num}: {result['issueUrl']}\n")
        return 0

    sys.stdout.write(f"Status: {status}\n")
    sys.stdout.write(f"GitHub Issue URL: {result['githubIssueUrl']}\n")
    sys.stdout.write(f"gh authenticated: {str(result['canSubmitViaGh']).lower()}\n")
    if result.get("nextStep"):
        sys.stdout.write(f"Next: {result['nextStep']}\n")
    elif result.get("message"):
        sys.stdout.write(f"Note: {result['message']}\n")
    return 0


def _run_update_cli(argv: list[str]) -> int:
    import argparse

    from fmu.update import run_update

    parser = argparse.ArgumentParser(
        prog="fmu update",
        description="Check for updates or upgrade faster-mac-use and resync installed skills/plugins.",
    )
    parser.add_argument("--check", action="store_true", help="Check for updates without installing")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Output structured JSON")
    parser.add_argument(
        "--no-setup",
        action="store_true",
        help="Skip refreshing installed skills, plugins and the Chrome bridge",
    )
    args = parser.parse_args(argv)
    result = run_update(check_only=args.check, resync_setup=not args.no_setup)

    if args.json_output:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
        return 0 if result.get("ok") else 1

    if result.get("check_only"):
        cur = result.get("current_version")
        latest = result.get("latest_version")
        kind = result.get("install_kind")
        if result.get("update_available") and latest:
            sys.stdout.write(
                f"Update available: faster-mac-use v{cur} -> v{latest} ({kind})\n"
                f"Upgrade: {result.get('upgrade_command')}\n"
            )
        elif latest:
            sys.stdout.write(f"faster-mac-use v{cur} is up to date (latest: v{latest}, install: {kind}).\n")
        else:
            sys.stdout.write(
                f"faster-mac-use v{cur} (could not check latest version; install: {kind}).\n"
            )
        return 0 if result["ok"] else 1

    if result.get("ok"):
        sys.stdout.write(
            f"faster-mac-use updated — v{result.get('version')} ({result.get('install_kind')})\n"
        )
    else:
        sys.stderr.write(f"Update failed: {result.get('error')}\n")

    for step in result.get("steps") or []:
        state = "OK" if step["ok"] else "FAILED"
        sys.stdout.write(f"  - {step.get('step')}: {state}\n")

    if result.get("ok"):
        if result.get("mcp_reload_hint"):
            sys.stdout.write(f"Next: {result['mcp_reload_hint']}\n")
        if result.get("chrome_extension_hint"):
            sys.stdout.write(f"Chrome: {result['chrome_extension_hint']}\n")
        return 0
    return 1


def _run_status_cli(argv: list[str]) -> None:
    from fmu.mac_engine import get_menubar_status
    from fmu.update import get_update_status

    menubar = get_menubar_status()
    upd = get_update_status()
    if "--json" in argv:
        payload = {
            "version": __version__,
            "menubar": menubar,
            "daemon_running": can_connect_runtime_daemon(),
            "update": upd,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return

    print(menubar)
    latest = upd["latest_version"] or "unknown"
    available = str(upd["update_available"]).lower()
    line = (
        f'# fmu-update current="{__version__}" latest="{latest}" '
        f'available={available} install="{upd["install_kind"]}"'
    )
    if upd["update_available"]:
        line += f' upgrade="{upd["upgrade_command"]}"'
    print(line)


def _run_autofill_plan_cli(argv: list[str], *, bin_path: Path | None = None) -> int:
    import argparse

    from fmu.autofill_bridge import prepare_autofill_plan

    parser = argparse.ArgumentParser(
        prog="fmu autofill-plan",
        description="Extract 1-turn Agent Autofill field metadata, @uid locators, OTP handoff, and confirmation gate.",
    )
    src_group = parser.add_mutually_exclusive_group()
    src_group.add_argument("--url", help="Open or reuse a live browser tab at URL and extract form metadata")
    src_group.add_argument("--tab", help="Attach to an existing live tab handle, Chrome tab ID, or URL/title needle")
    src_group.add_argument("--snapshot", help="Path to an @uid snapshot text file (or '-' for stdin)")
    src_group.add_argument("--html", help="Path to an HTML form file (or '-' for stdin)")
    parser.add_argument("--mode", choices=("chrome", "extension", "headless"), default="chrome", help="Browser mode when --url is used")
    parser.add_argument("--purpose", default=None, help="Task purpose for Agent Autofill (e.g. checkout, signup, login)")
    parser.add_argument("--target-origin", default=None, help="Explicit target origin override (e.g. https://shop.example.com)")
    parser.add_argument("--selector", default="", help="Optional CSS selector scoping live DOM extraction")
    parser.add_argument("--session-label", default=None, help="Optional Chrome Agent tab group label")
    parser.add_argument("--fields-only", action="store_true", help="Output only the match_form_fields descriptor array")
    args = parser.parse_args(argv)

    def _read_text_arg(val: str) -> str:
        if val == "-":
            return sys.stdin.read()
        p = Path(val).expanduser()
        return p.read_text(encoding="utf-8")

    if args.snapshot or args.html:
        try:
            raw_text = _read_text_arg(args.snapshot or args.html)
        except OSError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        if args.html and not raw_text.lstrip().startswith("<"):
            raw_text = f"<form>{raw_text}</form>"
        plan = prepare_autofill_plan(
            raw_text,
            target_origin=args.target_origin,
            purpose=args.purpose,
            selector=args.selector,
        )
        out_obj: Any = plan["fields"] if args.fields_only else plan
        sys.stdout.write(json.dumps(out_obj, ensure_ascii=False, indent=2) + "\n")
        return 0

    if not args.url and not args.tab:
        if not sys.stdin.isatty():
            stdin_text = sys.stdin.read()
            if stdin_text.strip():
                plan = prepare_autofill_plan(
                    stdin_text,
                    target_origin=args.target_origin,
                    purpose=args.purpose,
                    selector=args.selector,
                )
                out_obj = plan["fields"] if args.fields_only else plan
                sys.stdout.write(json.dumps(out_obj, ensure_ascii=False, indent=2) + "\n")
                return 0
        parser.error("Provide one of --url, --tab, --snapshot, or --html (or pipe a snapshot/HTML on stdin)")

    spec: dict[str, Any] = {"mode": args.mode}
    if args.url:
        spec["url"] = args.url
    if args.tab:
        if args.tab.strip().isdigit():
            spec["chromeTabId"] = int(args.tab)
        else:
            spec["session"] = args.tab
    if args.purpose:
        spec["purpose"] = args.purpose
    if args.target_origin:
        spec["targetOrigin"] = args.target_origin
    if args.selector:
        spec["selector"] = args.selector
    req_payload: dict[str, Any] = {"autofillPlan": spec}
    if args.session_label:
        req_payload["sessionLabel"] = args.session_label

    entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
    out_str = execute_traced(req_payload, lambda r: execute_via_daemon(r, entry))
    if out_str.startswith("Error:"):
        sys.stderr.write(out_str + "\n")
        return 1
    if args.fields_only:
        try:
            parsed_plan = json.loads(out_str)
            sys.stdout.write(json.dumps(parsed_plan.get("fields", []), ensure_ascii=False, indent=2) + "\n")
            return 0
        except ValueError:
            pass
    sys.stdout.write(out_str + "\n")
    return 0


def _parse_kv_flags(extra: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split arbitrary --arg val flags into (action_args, runner_opts)."""
    args: dict[str, Any] = {}
    opts: dict[str, Any] = {
        "json": False, "raw": False, "confirm_write": False, "adapter": None,
        "pages": 1, "auto_heal": False, "max_chars": 16000, "max_chars_set": False, "force": False,
        "max_age_ms": 0, "changes_only": False, "watch_id": "", "threshold": "", "out_dir": None,
        "dry_run": False,
    }

    def _coerce_cli_value(v_str: str, *, allow_json: bool = False) -> Any:
        if v_str.isdigit():
            return int(v_str)
        if v_str.lower() in ("true", "false"):
            return v_str.lower() == "true"
        if allow_json:
            try:
                return json.loads(v_str)
            except json.JSONDecodeError:
                return v_str
        return v_str

    def _take_value(flag: str, idx: int) -> tuple[str, int]:
        tok = extra[idx]
        if "=" in tok:
            return tok.split("=", 1)[1], idx + 1
        if idx + 1 >= len(extra):
            raise ValueError(f"{flag} requires a value")
        return extra[idx + 1], idx + 2

    i = 0
    while i < len(extra):
        tok = extra[i]
        if tok == "--json":
            opts["json"] = True
            i += 1
        elif tok == "--raw":
            opts["raw"] = True
            i += 1
        elif tok in ("--confirm-write", "--confirmWrite"):
            opts["confirm_write"] = True
            i += 1
        elif tok == "--auto-heal":
            opts["auto_heal"] = True
            i += 1
        elif tok == "--force":
            opts["force"] = True
            i += 1
        elif tok == "--changes-only":
            opts["changes_only"] = True
            i += 1
        elif tok == "--dry-run":
            opts["dry_run"] = True
            i += 1
        elif tok == "--max-age-ms" or tok.startswith("--max-age-ms="):
            raw_val, i = _take_value("--max-age-ms", i)
            try:
                opts["max_age_ms"] = max(0, int(raw_val))
            except ValueError:
                raise ValueError(f"--max-age-ms must be an integer, got {raw_val!r}") from None
        elif tok == "--watch-id" or tok.startswith("--watch-id="):
            opts["watch_id"], i = _take_value("--watch-id", i)
        elif tok == "--threshold" or tok.startswith("--threshold="):
            opts["threshold"], i = _take_value("--threshold", i)
        elif tok == "--out-dir" or tok.startswith("--out-dir="):
            opts["out_dir"], i = _take_value("--out-dir", i)
        elif tok == "--max-chars" or tok.startswith("--max-chars="):
            raw_val, i = _take_value("--max-chars", i)
            try:
                mc_int = int(raw_val)
                opts["max_chars"] = 0 if mc_int <= 0 else max(1024, mc_int)
                opts["max_chars_set"] = True
            except ValueError:
                raise ValueError(f"--max-chars must be an integer, got {raw_val!r}") from None
        elif tok == "--pages" or tok.startswith("--pages="):
            raw_val, i = _take_value("--pages", i)
            try:
                opts["pages"] = max(1, int(raw_val))
            except ValueError:
                raise ValueError(f"--pages must be an integer, got {raw_val!r}") from None
        elif tok == "--arg":
            if i + 2 >= len(extra):
                raise ValueError("--arg requires a name and value")
            key, v_str = extra[i + 1], extra[i + 2]
            if not key or key.startswith("-"):
                raise ValueError("--arg requires a name and value")
            args[key.replace("-", "_")] = _coerce_cli_value(v_str, allow_json=True)
            i += 3
        elif tok == "--adapter" or tok.startswith("--adapter="):
            raw_val, i = _take_value("--adapter", i)
            # The warm daemon may have a different working directory.
            opts["adapter"] = str(Path(raw_val).expanduser().absolute())
        elif tok.startswith("--"):
            key_raw = tok[2:]
            if "=" in key_raw:
                k, v_str = key_raw.split("=", 1)
                i += 1
            elif i + 1 < len(extra) and not extra[i + 1].startswith("--"):
                k, v_str = key_raw, extra[i + 1]
                i += 2
            else:
                k, v_str = key_raw, "true"
                i += 1
            args[k.replace("-", "_")] = _coerce_cli_value(v_str)
        else:
            i += 1
    if opts["raw"] and not opts["max_chars_set"]:
        opts["max_chars"] = 0
    return args, opts


def _run_site_cli(argv: list[str], *, bin_path: Path | None = None) -> int:
    usage = (
        "Usage:\n"
        "  fmu learn <url> [--name NAME] [--from-har FILE] [--save-har [PATH]] [--dry-run] [--json]\n"
        "  fmu site search [query] [--registry file|url] [--json]\n"
        "  fmu site install <slug> | --pack starter|dev|cn|all [--registry file|url] [--sites-dir dir] [--force] [--json]\n"
        "  fmu site share <slug> [--sites-dir dir] [--out dir] [--json]\n"
        "  fmu site list [--captures | --all] [--domain DOMAIN] [--query Q] [--json]\n"
        "  fmu site captures [--domain DOMAIN] [--query Q] [--json]\n"
        "  fmu site show <site|run_id> [--capture] [--entries] [--json]\n"
        "  fmu site re-engineer <har_or_run_id> [--name NAME] [--domain DOMAIN] [--endpoint SUBSTR] [--action NAME] [--no-merge] [--no-save] [--dry-run] [-o FILE] [--json]\n"
        "  fmu site preflight <url|site> [action] [--arg NAME VALUE ...] [--adapter path] [--json]\n"
        "  fmu site [run] <site> <action> [--arg NAME VALUE ...] [--pages N] [--max-chars N] [--auto-heal] [--adapter path] [--dry-run] [--json] [--raw] [--confirm-write]\n"
        "  fmu site export <site> [--format yaml|json] [-o file]\n"
        "  fmu site import <file>\n"
        "  fmu site delete <site>\n"
        "  fmu site mcp [--sites SITE ...]\n"
        "  fmu site heal <site> [action] [--json]\n"
        "  fmu site revert <site> [action] [--json]\n"
        "  fmu site auth status [--full] [--json] | refresh [--force] [--json]\n"
        "  fmu site client <site> [--lang py|ts] [-o file]\n"
        "  fmu site serve [--host 127.0.0.1] [--port 8788] [--sites SITE ...]\n"
        "  fmu bench <site> [action] [--arg NAME VALUE ...] [--runs 3] [--json] [--markdown] [--svg out.svg]\n"
    )
    if not argv or argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(usage)
        return 0

    sub = argv[0]
    rest = argv[1:]

    if sub in ("search", "install", "share"):
        from fmu.site_registry import run_registry_cli

        return run_registry_cli(sub, rest)

    if sub in ("list", "captures"):
        import argparse
        from fmu.headlessify import list_adapters
        from fmu.site_har import list_captures

        p = argparse.ArgumentParser(prog=f"fmu site {sub}")
        p.add_argument("--captures", action="store_true", help="List saved redacted HAR captures")
        p.add_argument("--all", action="store_true", dest="include_all", help="List both site adapters and saved HAR captures")
        p.add_argument("--domain", default=None, help="Filter adapters or captures by domain")
        p.add_argument("--query", "-q", default=None, help="Search adapters or captures by slug, domain, action, or path")
        p.add_argument("--curated-only", action="store_true", dest="curated_only", help="Exclude auto-learned adapters")
        p.add_argument("--limit", type=int, default=None, help="Maximum number of adapters or signatures to return")
        p.add_argument("--signatures", action="store_true", help="Print compact 1-line TS-style action signatures")
        p.add_argument("--full", action="store_true", help="Emit full raw adapter specs in --json mode")
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(rest)

        want_captures = (sub == "captures") or a.captures
        if want_captures and not a.include_all:
            caps = list_captures(domain=a.domain, query=a.query)
            if a.json_output:
                sys.stdout.write(json.dumps(caps, ensure_ascii=False, indent=2) + "\n")
                return 0
            sys.stdout.write(f"# fmu-site-captures count={len(caps)}\n")
            if not caps:
                sys.stdout.write("No saved HAR captures yet. Record one with: fmu learn <url> --save-har\n")
            for c in caps:
                doms = ",".join(c.get("domains") or []) or "-"
                sys.stdout.write(
                    f"- {c.get('run_id')} ({doms}): entries={c.get('entry_count', 0)} "
                    f"endpoints={c.get('endpoint_count', 0)} scrubbed={str(bool(c.get('scrubbed'))).lower()}\n"
                )
            return 0

        from fmu.site_mcp import _compact_adapter_summary, _filter_adapter_rows

        items = _filter_adapter_rows(
            list_adapters(),
            sites=[a.domain] if a.domain else None,
            query=a.query or "",
            curated_only=bool(a.curated_only),
        )
        if a.signatures:
            from fmu.site_program import format_signatures

            sigs = format_signatures(items)
            if a.limit is not None and a.limit > 0:
                sigs = sigs[: a.limit]
            if a.json_output:
                sys.stdout.write(json.dumps({"signatures": sigs}, ensure_ascii=False, indent=2) + "\n")
            else:
                for line in sigs:
                    sys.stdout.write(line + "\n")
            return 0
        if a.limit is not None and a.limit > 0:
            items = items[: a.limit]
        json_items = (
            [{k: v for k, v in row.items() if not str(k).startswith("_")} for row in items]
            if a.full
            else [_compact_adapter_summary(row) for row in items]
        )
        if a.include_all:
            caps = list_captures(domain=a.domain, query=a.query)
            if a.json_output:
                sys.stdout.write(json.dumps({"adapters": json_items, "captures": caps}, ensure_ascii=False, indent=2) + "\n")
                return 0
            sys.stdout.write(f"# fmu-sites count={len(items)} captures={len(caps)}\n")
            for ad in items:
                acts = sorted((ad.get("actions") or {}).keys())
                auto_tag = " auto" if ad.get("auto_learned") else ""
                sys.stdout.write(f"- {ad.get('site')} ({ad.get('domain')}){auto_tag}: actions={json.dumps(acts)}\n")
            for c in caps:
                doms = ",".join(c.get("domains") or []) or "-"
                sys.stdout.write(f"- [capture] {c.get('run_id')} ({doms}): entries={c.get('entry_count', 0)}\n")
            return 0

        if a.json_output:
            sys.stdout.write(json.dumps(json_items, ensure_ascii=False, indent=2) + "\n")
            return 0
        sys.stdout.write(f"# fmu-sites count={len(items)}\n")
        if not items:
            sys.stdout.write(
                "No site adapters installed yet. Start with the 16-site pack (works offline):\n"
                "  fmu site install --pack starter\n"
                "Then try: fmu site hn-algolia front_page   |   fmu bench hn-algolia front_page\n"
            )
        for ad in items:
            acts = sorted((ad.get("actions") or {}).keys())
            auto_tag = " auto" if ad.get("auto_learned") else ""
            sys.stdout.write(f"- {ad.get('site')} ({ad.get('domain')}){auto_tag}: actions={json.dumps(acts)}\n")
        return 0

    if sub == "show":
        import argparse
        from fmu.headlessify import export_adapter
        from fmu.site_har import show_capture

        p = argparse.ArgumentParser(prog="fmu site show")
        p.add_argument("target", help="Site adapter slug/domain or saved capture run_id / .har path")
        p.add_argument("--capture", action="store_true", help="Force lookup as a saved HAR capture")
        p.add_argument("--entries", action="store_true", help="Include redacted HAR entries when showing a capture")
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(rest)
        fmt = "json" if a.json_output else "yaml"
        if not a.capture:
            try:
                sys.stdout.write(export_adapter(a.target, fmt=fmt))
                return 0
            except ValueError as site_exc:
                try:
                    cap = show_capture(a.target, include_entries=a.entries)
                except (OSError, ValueError):
                    sys.stderr.write(f"Error: {site_exc}\n")
                    return 1
        else:
            try:
                cap = show_capture(a.target, include_entries=a.entries)
            except (OSError, ValueError) as exc:
                sys.stderr.write(f"Error: {exc}\n")
                return 1
        if a.json_output:
            sys.stdout.write(json.dumps(cap, ensure_ascii=False, indent=2) + "\n")
            return 0
        doms = ",".join(cap.get("domains") or []) or "-"
        sys.stdout.write(
            f'# fmu-site-capture run_id="{cap.get("run_id")}" domains="{doms}" '
            f'entries={cap.get("entry_count", 0)} scrubbed={str(bool(cap.get("scrubbed"))).lower()}\n'
        )
        for ep in cap.get("endpoints") or []:
            sys.stdout.write(
                f"- {ep.get('method')} https://{ep.get('host')}{ep.get('path')} "
                f"status={ep.get('status')} auth={ep.get('auth_scheme')}\n"
            )
        sys.stdout.write(f"# Re-engineer offline: fmu site re-engineer {cap.get('run_id')}\n")
        return 0

    if sub == "re-engineer":
        import argparse
        from fmu.site_har import reengineer_from_har

        p = argparse.ArgumentParser(prog="fmu site re-engineer")
        p.add_argument("har_or_run_id", help="Saved capture run_id or path to a .har file")
        p.add_argument("--name", default=None, help="Override site slug name")
        p.add_argument("--domain", default=None, help="Filter HAR entries to a specific API domain")
        p.add_argument("--url", default=None, help="Filter HAR entries to the same registrable site as URL")
        p.add_argument("--endpoint", default=None, help="Filter HAR entries whose path contains SUBSTR")
        p.add_argument("--action", default=None, help="Comma-separated action name(s) to keep")
        p.add_argument("--no-merge", action="store_true", help="Replace existing adapter instead of merging actions")
        p.add_argument("--no-save", action="store_true", help="Compile without writing adapters to disk")
        p.add_argument("--dry-run", action="store_true", help="Preview offline re-engineering & diff without writing")
        p.add_argument("--allow-sensitive", action="store_true", help="Allow localhost/sensitive host compilation")
        p.add_argument("-o", "--out", default=None, help="Write compiled adapter to an explicit YAML/JSON file")
        p.add_argument("--sites-dir", default=None, help="Override target sites directory")
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(rest)
        try:
            res = reengineer_from_har(
                a.har_or_run_id,
                name=a.name,
                domain=a.domain,
                url=a.url,
                endpoint_filter=a.endpoint,
                action_filter=a.action,
                merge=not a.no_merge,
                save=not a.no_save,
                dry_run=a.dry_run,
                allow_sensitive=a.allow_sensitive,
                out_path=a.out,
                sites_dir=a.sites_dir,
            )
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        if a.json_output or a.dry_run or a.no_save:
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0
        sys.stdout.write(
            f'# fmu-site re-engineered offline=true tabs=0 network=0 ms={res["ms"]} '
            f'sites={json.dumps(res["sites"])} saved={json.dumps(res["saved"])}\n'
        )
        for dom, acts in res["actions"].items():
            diff = res["diff"].get(dom) or {}
            sys.stdout.write(
                f"- {dom}: actions={json.dumps(acts)} "
                f"added={json.dumps(diff.get('added', []))} updated={json.dumps(diff.get('updated', []))}\n"
            )
        return 0

    if sub == "preflight":
        from fmu.site_preflight import preflight_call, preflight_capture

        if not rest or rest[0] in ("-h", "--help"):
            sys.stdout.write(
                "Usage:\n"
                "  fmu site preflight <url> [--name NAME] [--from-har FILE] [--save-har [PATH]] [--allow-sensitive] [--json]\n"
                "  fmu site preflight <site> [action] [--arg NAME VALUE ...] [--adapter path] [--confirm-write] [--json]\n"
            )
            return 0 if rest else 2
        target = rest[0]
        if target.startswith(("http://", "https://")):
            import argparse

            p = argparse.ArgumentParser(prog="fmu site preflight")
            p.add_argument("url")
            p.add_argument("--name", default=None)
            p.add_argument("--from-har", dest="from_har", default=None)
            p.add_argument("--save-har", dest="save_har", nargs="?", const="auto", default=None)
            p.add_argument("--allow-sensitive", action="store_true")
            p.add_argument("--json", action="store_true", dest="json_output")
            a = p.parse_args(rest)
            res = preflight_capture(
                a.url,
                name=a.name,
                from_har=a.from_har,
                save_har=a.save_har,
                allow_sensitive=a.allow_sensitive,
            )
        else:
            pf_action = rest[1] if (len(rest) >= 2 and not rest[1].startswith("--")) else "auto"
            pf_flags = rest[2:] if (len(rest) >= 2 and not rest[1].startswith("--")) else rest[1:]
            try:
                pf_args, pf_opts = _parse_kv_flags(pf_flags)
            except ValueError as exc:
                sys.stderr.write(f"Error: {exc}\n")
                return 2
            res = preflight_call(
                target,
                pf_action,
                pf_args,
                adapter_path=pf_opts["adapter"],
                confirm_write=pf_opts["confirm_write"],
            )
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0 if res.get("ok") else 1

    if sub == "export":
        from fmu.headlessify import export_adapter

        if not rest:
            sys.stderr.write("Usage: fmu site export <site> [--format yaml|json] [-o file]\n")
            return 2
        site_arg = rest[0]
        fmt = (
            "json"
            if ("--json" in rest or ("--format" in rest and rest.index("--format") + 1 < len(rest) and rest[rest.index("--format") + 1] == "json"))
            else "yaml"
        )
        out_file = rest[rest.index("-o") + 1] if ("-o" in rest and rest.index("-o") + 1 < len(rest)) else None
        try:
            text = export_adapter(site_arg, fmt=fmt)
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        if out_file:
            Path(out_file).expanduser().write_text(text, encoding="utf-8")
            sys.stdout.write(f'# fmu-site exported site="{site_arg}" out="{out_file}"\n')
        else:
            sys.stdout.write(text)
        return 0

    if sub == "import":
        from fmu.headlessify import import_adapter

        if not rest:
            sys.stderr.write("Usage: fmu site import <file>\n")
            return 2
        try:
            saved = import_adapter(rest[0])
            sys.stdout.write(f'# fmu-site imported path="{saved}"\n')
            return 0
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1

    if sub == "learn":
        import argparse
        parser = argparse.ArgumentParser(prog="fmu learn")
        parser.add_argument("url", nargs="?", default=None)
        parser.add_argument("--name", default=None)
        parser.add_argument("--from-har", dest="from_har", default=None)
        parser.add_argument("--diff-runs", dest="diff_runs", default=None)
        parser.add_argument("--save-har", dest="save_har", nargs="?", const="auto", default=None, help="Save redacted HAR capture to ~/.fmu/captures/<run_id>.har or PATH")
        parser.add_argument("--dry-run", action="store_true", dest="dry_run", help="Preflight validation without opening Chrome or hitting the target")
        parser.add_argument("--allow-sensitive", action="store_true", dest="allow_sensitive")
        parser.add_argument("--json", action="store_true", dest="json_output")
        args = parser.parse_args(rest)
        if args.url is None and isinstance(args.save_har, str) and args.save_har.startswith(("http://", "https://")):
            args.url = args.save_har
            args.save_har = "auto"

        if args.dry_run:
            from fmu.site_preflight import preflight_capture

            pf = preflight_capture(
                args.url,
                name=args.name,
                from_har=args.from_har,
                save_har=args.save_har,
                allow_sensitive=args.allow_sensitive,
            )
            sys.stdout.write(json.dumps(pf, ensure_ascii=False, indent=2) + "\n")
            return 0 if pf.get("ok") else 1

        if not args.url and not args.from_har and not args.diff_runs:
            parser.error("Provide a target URL, --from-har FILE, or --diff-runs FILE")

        from fmu.headlessify import execute_http_tier1, save_adapter
        from fmu.site_compiler import compile_differential, compile_har, compile_samples
        from fmu.site_har import save_capture

        observations = {}
        saved_har_meta: dict[str, Any] | None = None
        try:
            if args.diff_runs:
                spec = json.loads(Path(args.diff_runs).expanduser().read_text(encoding="utf-8"))
                adapter = compile_differential(
                    (spec["run1"]["event"], spec["run1"]["args"]),
                    (spec["run2"]["event"], spec["run2"]["args"]),
                    holdout_args=spec.get("holdout"),
                    execute_fn=(lambda m, u, h, b: execute_http_tier1(u, method=m, headers=h, body=b)) if spec.get("holdout") else None,
                    name=args.name,
                    allow_sensitive=args.allow_sensitive,
                )
                compiled = {adapter["domain"]: adapter}
                for act_name in adapter["actions"]:
                    observations[adapter["domain"], act_name] = {"ms": 0, "est_tokens": 1}
                if args.save_har is not None:
                    saved_har_meta = save_capture(
                        [spec["run1"]["event"], spec["run2"]["event"]],
                        source_url=args.url,
                        name=args.name,
                        out_path=args.save_har,
                    )
            elif args.from_har:
                if args.save_har is not None:
                    raw_har = json.loads(Path(args.from_har).expanduser().read_text(encoding="utf-8"))
                    saved_har_meta = save_capture(
                        raw_har,
                        source_url=args.url,
                        name=args.name,
                        out_path=args.save_har,
                    )
                compiled = compile_har(args.from_har, name=args.name, url=args.url, observations=observations)
            else:
                # Fast zero-tab path when URL is already a direct JSON endpoint (T1 HTTP -> T2 MV3 bgFetch).
                entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
                direct_event: dict[str, Any] | None = None
                t1 = execute_http_tier1(args.url)
                if t1.get("ok") and t1.get("json") is not None:
                    direct_event = {
                        "url": str(t1.get("url") or args.url),
                        "method": "GET",
                        "status": int(t1.get("status") or 200),
                        "mime_type": str(t1.get("contentType") or "application/json"),
                        "resource_type": "fetch",
                        "response_json": t1["json"], "ms": t1.get("ms"),
                    }
                elif can_connect_runtime_daemon():
                    try:
                        t2 = json.loads(execute_via_daemon({"bgFetch": {"url": args.url, "headers": {"Accept": "application/json"}}}, entry))
                    except (OSError, ValueError):
                        t2 = {}
                    if t2.get("ok") and t2.get("json") is not None:
                        direct_event = {
                            "url": str(t2.get("url") or args.url),
                            "method": "GET",
                            "status": int(t2.get("status") or 200),
                            "mime_type": str(t2.get("contentType") or "application/json"),
                            "resource_type": "fetch",
                            "request_headers": {"Cookie": "chrome_session=1"},
                            "response_json": t2["json"], "ms": t2.get("ms"),
                        }
                if direct_event is not None:
                    if args.save_har is not None:
                        saved_har_meta = save_capture(
                            [direct_event],
                            source_url=args.url,
                            name=args.name,
                            out_path=args.save_har,
                        )
                    compiled = compile_samples(
                        [direct_event],
                        name=args.name,
                        url=args.url,
                        allow_sensitive=args.allow_sensitive,
                        observations=observations,
                    )
                else:
                    # Capture in an isolated ephemeral Agent tab and always close it cleanly.
                    started = json.loads(
                        execute_via_daemon(
                            {"headlessify": {"op": "startCapture", "url": args.url, "mode": "chrome", "ephemeral": True}},
                            entry,
                        )
                    )
                    if not started.get("ok"):
                        raise ValueError(started.get("error") or "Unable to start site capture")
                    tab_id = str(started["tabId"])
                    stop_sent = False
                    try:
                        sys.stderr.write(f'Learning network on Agent tab "{tab_id}". Press Enter to stop capture...\n')
                        sys.stderr.flush()
                        try:
                            input()
                        except (EOFError, KeyboardInterrupt):
                            pass
                        stop_sent = True
                        stopped_raw = execute_via_daemon({"headlessify": {"op": "stopCapture", "tabId": tab_id, "closeTab": True}}, entry)
                        stopped = json.loads(stopped_raw)
                    finally:
                        if not stop_sent:
                            try:
                                execute_via_daemon({"headlessify": {"op": "stopCapture", "tabId": tab_id, "closeTab": True}}, entry)
                            except OSError:
                                pass
                    records = stopped.get("records") or []
                    if args.save_har is not None:
                        saved_har_meta = save_capture(
                            records,
                            source_url=args.url,
                            name=args.name,
                            out_path=args.save_har,
                        )
                    compiled = compile_samples(
                        records,
                        name=args.name,
                        url=args.url,
                        ui_actions=stopped.get("actions") or [],
                        allow_sensitive=args.allow_sensitive,
                        observations=observations,
                    )
            saved = [str(save_adapter(adapter, merge=True)) for adapter in compiled.values()]
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        result = {
            "ok": bool(saved),
            "sites": sorted(compiled),
            "saved": saved,
            "samples": sum(
                action.get("samples", 1)
                for adapter in compiled.values()
                for action in (adapter.get("actions") or {}).values()
            ),
        }
        if saved_har_meta is not None:
            result["har_run_id"] = saved_har_meta["run_id"]
            result["har_path"] = saved_har_meta["path"]
            result["har_scrubbed"] = saved_har_meta["scrubbed"]
        from fmu.site_bench import describe_learned, render_learned

        summary = describe_learned(compiled, observations)
        result.update(learned=summary["sites"], security=summary["security"], next=summary["next"])
        if args.json_output:
            sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        else:
            har_note = f' har_run_id="{saved_har_meta["run_id"]}"' if saved_har_meta else ""
            sys.stdout.write(f"# fmu-learn sites={len(saved)} saved={json.dumps(saved)}{har_note}\n{render_learned(summary)}\n")
        return 0 if saved else 1

    if sub == "mcp":
        if any(item in ("-h", "--help", "help") for item in rest):
            sys.stdout.write("Usage: fmu site mcp [--sites SITE ...]\n")
            return 0
        from fmu.site_mcp import serve
        selected: list[str] = []
        i = 0
        while i < len(rest):
            if rest[i] == "--sites" and i + 1 < len(rest):
                i += 1
                while i < len(rest) and not rest[i].startswith("--"):
                    selected.extend(x for x in rest[i].split(",") if x)
                    i += 1
            elif rest[i].startswith("--sites="):
                selected.extend(x for x in rest[i].split("=", 1)[1].split(",") if x)
                i += 1
            else:
                i += 1
        serve(sites=selected or None)
        return 0

    if sub == "heal":
        if rest and rest[0] in ("--help", "-h"):
            sys.stdout.write("Usage: fmu site heal <site> [action] [--arg NAME VALUE ...] [--force] [--json]\n")
            return 0
        if not rest:
            sys.stderr.write("Usage: fmu site heal <site> [action] [--arg NAME VALUE ...] [--force] [--json]\n")
            return 2
        site_name = rest[0]
        action_name: str | None = None
        heal_tokens: list[str] = []
        i = 1
        while i < len(rest):
            tok = rest[i]
            if tok == "--arg":
                heal_tokens.extend(rest[i:i + 3])
                i += 3
            elif tok in ("--json", "--force"):
                heal_tokens.append(tok)
                i += 1
            elif tok.startswith("--"):
                if "=" in tok or i + 1 >= len(rest) or rest[i + 1].startswith("--"):
                    heal_tokens.append(tok)
                    i += 1
                else:
                    heal_tokens.extend(rest[i:i + 2])
                    i += 2
            elif action_name is None:
                action_name = tok
                i += 1
            else:
                heal_tokens.append(tok)
                i += 1
        try:
            heal_args, heal_opts = _parse_kv_flags(heal_tokens)
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 2
        entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
        try:
            if os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"):
                from fmu.site_compiler import heal_site
                result = heal_site(site_name, action_name, args=heal_args, force=bool(heal_opts.get("force")))
            else:
                request: dict[str, Any] = {"headlessify": {"op": "heal", "domain": site_name}}
                if action_name:
                    request["headlessify"]["action"] = action_name
                if heal_args:
                    request["headlessify"]["args"] = heal_args
                if heal_opts.get("force"):
                    request["headlessify"]["force"] = True
                out = execute_via_daemon(request, entry)
                try:
                    result = json.loads(out)
                except ValueError:
                    sys.stdout.write(out + "\n")
                    return 1
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        return 0 if result.get("ok") else 1

    if sub == "revert":
        from fmu.site_heal import revert_heal

        if not rest or rest[0] in ("-h", "--help"):
            sys.stdout.write("Usage: fmu site revert <site> [action] [--json]\n")
            return 0 if rest else 2
        site_arg = rest[0]
        action_arg = next((t for t in rest[1:] if not t.startswith("--")), None)
        res = revert_heal(site_arg, action_arg)
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0 if res.get("ok") else 1

    if sub == "auth":
        from fmu.site_auth import auth_refresh, auth_status

        if not rest or rest[0] in ("-h", "--help"):
            sys.stdout.write("Usage: fmu site auth status [--full] [--json] | refresh [--force] [--json]\n")
            return 0 if rest else 2
        auth_sub = rest[0]
        auth_rest = rest[1:]
        sites_filter = [t for t in auth_rest if not t.startswith("--")] or None
        custom_env = bool(os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"))
        entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
        if auth_sub == "status":
            full = "--full" in auth_rest
            if custom_env:
                rows = auth_status(sites_filter, full=full)
            else:
                req: dict[str, Any] = {"op": "authStatus", "full": full}
                if sites_filter:
                    req["sites"] = sites_filter
                out = execute_via_daemon({"headlessify": req}, entry)
                try:
                    rows = json.loads(out)
                except ValueError:
                    sys.stdout.write(out + "\n")
                    return 1
            sys.stdout.write(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
            return 0
        if auth_sub == "refresh":
            force = "--force" in auth_rest
            if custom_env:
                res = auth_refresh(sites_filter, force=force)
            else:
                req = {"op": "authRefresh", "force": force}
                if sites_filter:
                    req["sites"] = sites_filter
                out = execute_via_daemon({"headlessify": req}, entry)
                try:
                    res = json.loads(out)
                except ValueError:
                    sys.stdout.write(out + "\n")
                    return 1
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if isinstance(res, dict) and res.get("ok") else 1
        sys.stderr.write("Usage: fmu site auth status [--full] [--json] | refresh [--force] [--json]\n")
        return 2

    if sub == "client":
        from fmu.headlessify import load_adapter
        from fmu.site_codegen import generate_python_client, generate_typescript_client

        if not rest or rest[0] in ("-h", "--help"):
            sys.stdout.write("Usage: fmu site client <site> [--lang py|ts] [-o file]\n")
            return 0 if rest else 2
        site_arg = rest[0]
        lang = "py"
        if "--lang" in rest and rest.index("--lang") + 1 < len(rest):
            lang = rest[rest.index("--lang") + 1].lower()
        out_file = rest[rest.index("-o") + 1] if ("-o" in rest and rest.index("-o") + 1 < len(rest)) else None
        adapter = load_adapter(site_arg)
        if not adapter:
            sys.stderr.write(f"Error: No site adapter found for '{site_arg}'\n")
            return 1
        try:
            code = generate_typescript_client(adapter) if lang in ("ts", "typescript") else generate_python_client(adapter)
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        if out_file:
            Path(out_file).expanduser().write_text(code, encoding="utf-8")
            sys.stdout.write(f'# fmu-site client generated lang={lang} out="{out_file}"\n')
        else:
            sys.stdout.write(code)
        return 0

    if sub == "serve":
        from fmu.site_serve import create_site_http_server

        if any(item in ("-h", "--help") for item in rest):
            sys.stdout.write("Usage: fmu site serve [--host 127.0.0.1] [--port 8788] [--sites SITE ...]\n")
            return 0
        host = rest[rest.index("--host") + 1] if ("--host" in rest and rest.index("--host") + 1 < len(rest)) else "127.0.0.1"
        try:
            port = int(rest[rest.index("--port") + 1]) if ("--port" in rest and rest.index("--port") + 1 < len(rest)) else 8788
        except ValueError:
            sys.stderr.write("Error: --port must be an integer\n")
            return 2
        selected: list[str] = []
        if "--sites" in rest:
            idx = rest.index("--sites") + 1
            while idx < len(rest) and not rest[idx].startswith("--"):
                selected.extend(x for x in rest[idx].split(",") if x)
                idx += 1
        server = create_site_http_server(host, port, sites=selected or None)
        sys.stdout.write(f"# fmu-site serve listening on http://{host}:{server.server_address[1]} (OpenAPI: /openapi.json, MCP: /mcp)\n")
        sys.stdout.flush()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if sub == "delete":
        from fmu.headlessify import delete_adapter

        if not rest:
            sys.stderr.write("Usage: fmu site delete <site>\n")
            return 2
        ok = delete_adapter(rest[0])
        sys.stdout.write(f'# fmu-site deleted site="{rest[0]}" ok={str(ok).lower()}\n')
        return 0 if ok else 1

    # --- Batch 2 Site2CLI subcommands ([3.6], [3.7], [4.2], [4.3], [4.4], [4.5], [4.8]) ---
    if sub == "result":
        import argparse
        from fmu.site_results import query_result

        p = argparse.ArgumentParser(prog="fmu site result")
        p.add_argument("result_id")
        p.add_argument("--where", action="append", default=None)
        p.add_argument("--sort", default=None)
        p.add_argument("--fields", default=None)
        p.add_argument("--jq", default=None)
        p.add_argument("--offset", type=int, default=0)
        p.add_argument("--limit", type=int, default=None)
        p.add_argument("--format", dest="fmt", default="json")
        p.add_argument("--out", default=None)
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(rest)
        try:
            res = query_result(
                a.result_id, where=a.where, sort=a.sort, fields=a.fields, jq=a.jq,
                offset=a.offset, limit=a.limit, fmt=a.fmt, out_path=a.out,
            )
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        if a.json_output:
            sys.stdout.write(json.dumps({k: v for k, v in res.items() if k != "rendered"}, ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stdout.write(res["rendered"] + "\n")
        return 0

    if sub == "watch":
        if len(rest) < 2:
            sys.stderr.write("Usage: fmu site watch <site> <action> --watch-id <name> [--threshold EXPR] [--arg k v] [--json]\n")
            return 2
        from fmu.headlessify import run_site_action

        w_site, w_act, w_flags = rest[0], rest[1], rest[2:]
        try:
            w_args, w_opts = _parse_kv_flags(w_flags)
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 2
        wid = w_opts["watch_id"] or f"{w_site}_{w_act}"
        res = run_site_action(
            w_site, w_act, w_args,
            changes_only=True, watch_id=wid, threshold=w_opts["threshold"],
            max_chars=w_opts["max_chars"],
        )
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0 if res.get("ok") else 1

    if sub == "signatures":
        from fmu.site_program import format_signatures

        want_json = "--json" in rest
        sites_arg = [tok for tok in rest if not tok.startswith("--")]
        sigs = format_signatures(sites=sites_arg or None)
        if want_json:
            sys.stdout.write(json.dumps({"signatures": sigs, "count": len(sigs)}, ensure_ascii=False, indent=2) + "\n")
        else:
            for line in sigs:
                sys.stdout.write(line + "\n")
        return 0

    if sub == "run-program":
        import argparse
        from fmu.headlessify import run_site_action, run_site_batch
        from fmu.site_program import SandboxError, list_kept_programs, load_kept_program, run_program, save_kept_program

        p = argparse.ArgumentParser(prog="fmu site run-program")
        p.add_argument("name", nargs="?", default="")
        p.add_argument("--code", default="")
        p.add_argument("--file", dest="code_file", default="")
        p.add_argument("--keep", default="")
        p.add_argument("--list", action="store_true", dest="list_all")
        p.add_argument("--max-calls", type=int, default=200)
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(rest)
        if a.list_all:
            progs = list_kept_programs()
            sys.stdout.write(json.dumps(progs, ensure_ascii=False, indent=2) + "\n")
            return 0
        try:
            code = a.code
            if a.code_file:
                code = Path(a.code_file).expanduser().read_text(encoding="utf-8")
            elif not code and a.name:
                code = str(load_kept_program(a.name)["code"])
            if not code:
                sys.stderr.write("Error: provide a saved program name, --code, or --file\n")
                return 2
            if a.keep:
                save_kept_program(a.keep, code)
            res = run_program(
                code,
                call_fn=lambda s, act, ca: run_site_action(s, act, ca or {}),
                batch_fn=lambda calls: run_site_batch(calls).get("results", []),
                max_calls=a.max_calls,
            )
            if a.keep:
                res["kept"] = a.keep
        except (OSError, ValueError, SandboxError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0

    if sub in ("batch", "each"):
        import argparse
        from fmu.headlessify import run_site_batch, run_site_each

        if sub == "each":
            p = argparse.ArgumentParser(prog="fmu site each")
            p.add_argument("site")
            p.add_argument("action")
            p.add_argument("--param", required=True)
            p.add_argument("--values", required=True, help="Comma-separated values or JSON array")
            p.add_argument("--args", default="{}")
            p.add_argument("--concurrency", type=int, default=4)
            p.add_argument("--json", action="store_true", dest="json_output")
            a = p.parse_args(rest)
            vals = json.loads(a.values) if a.values.lstrip().startswith("[") else [v.strip() for v in a.values.split(",") if v.strip()]
            base_args = json.loads(a.args) if a.args else {}
            res = run_site_each(a.site, a.action, a.param, vals, base_args=base_args, concurrency=a.concurrency)
        else:
            p = argparse.ArgumentParser(prog="fmu site batch")
            p.add_argument("--calls", required=True, help="JSON array of {site, action, args}")
            p.add_argument("--concurrency", type=int, default=4)
            p.add_argument("--json", action="store_true", dest="json_output")
            a = p.parse_args(rest)
            res = run_site_batch(json.loads(a.calls), concurrency=a.concurrency)
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0 if res.get("ok") else 1

    if sub == "vet":
        from fmu.headlessify import _parse_adapter_text, load_adapter
        from fmu.site_vet import vet_adapter

        if not rest:
            sys.stderr.write("Usage: fmu site vet <site-or-file> [--json]\n")
            return 2
        target = rest[0]
        p_file = Path(target).expanduser()
        adapter = _parse_adapter_text(p_file.read_text(encoding="utf-8"), suffix=p_file.suffix) if p_file.is_file() else load_adapter(target)
        if not adapter:
            sys.stderr.write(f"Error: adapter not found: {target}\n")
            return 1
        res = vet_adapter(adapter, strict_pure_data=True).to_dict()
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0 if res["ok"] else 1

    if sub == "match":
        from fmu.site_url_match import match_url

        if not rest:
            sys.stderr.write("Usage: fmu site match <url> [--json]\n")
            return 2
        hits = [
            {"site": m.site, "domain": m.domain, "action": m.action, "args": m.args, "template": m.template, "score": m.score}
            for m in match_url(rest[0])
        ]
        sys.stdout.write(json.dumps({"url": rest[0], "matches": hits}, ensure_ascii=False, indent=2) + "\n")
        return 0

    if sub == "shapes":
        import argparse
        from fmu.site_extract import filter_network_shapes

        p = argparse.ArgumentParser(prog="fmu site shapes")
        p.add_argument("capture_file", help="JSON file of captured network events")
        p.add_argument("--filter", dest="fields", default="")
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(rest)
        events = json.loads(Path(a.capture_file).expanduser().read_text(encoding="utf-8"))
        if isinstance(events, dict) and isinstance(events.get("events"), list):
            events = events["events"]
        matches = filter_network_shapes(events, a.fields)
        sys.stdout.write(json.dumps(matches, ensure_ascii=False, indent=2) + "\n")
        return 0

    # Either `fmu site run <site> <action> ...` or shorthand `fmu site <site> <action> ...`
    if sub == "run":
        if len(rest) < 2:
            sys.stderr.write("Usage: fmu site run <site> <action> [--arg val ...] [--json] [--confirm-write]\n")
            return 2
        site_name, action_name, flag_tokens = rest[0], rest[1], rest[2:]
    else:
        if not rest or rest[0].startswith("--"):
            site_name, action_name, flag_tokens = sub, "auto", rest
        else:
            site_name, action_name, flag_tokens = sub, rest[0], rest[1:]

    try:
        action_args, opts = _parse_kv_flags(flag_tokens)
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    if opts["dry_run"]:
        from fmu.site_preflight import preflight_call

        pf = preflight_call(
            site_name,
            action_name,
            action_args,
            adapter_path=opts["adapter"],
            confirm_write=opts["confirm_write"],
        )
        sys.stdout.write(json.dumps(pf, ensure_ascii=False, indent=2) + "\n")
        return 0 if pf.get("ok") else 1

    # Fast path: when the warm daemon is already running (and no custom FMU_HOME/FMU_SITES_DIR override is set),
    # forward directly without loading YAML/curl_cffi locally. Reuses mtime-cached adapters, HTTP/2 TLS pool, and MV3 WS.
    custom_env = bool(os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"))
    needs_local_opts = bool(opts["max_age_ms"] or opts["changes_only"] or opts["watch_id"] or opts["threshold"] or opts["out_dir"])
    use_daemon = (not custom_env) and (not needs_local_opts) and can_connect_runtime_daemon()
    if not use_daemon:
        from fmu.headlessify import _read_adapter_cached, load_adapter, run_site_action, select_default_read_action

        adapter = None
        if opts["adapter"]:
            ap = Path(opts["adapter"]).expanduser()
            if ap.is_file():
                adapter = _read_adapter_cached(ap)
        else:
            adapter = load_adapter(site_name)

        if adapter and action_name == "auto":
            action_name = select_default_read_action(adapter) or "auto"
        tier = ""
        if adapter and isinstance((adapter.get("actions") or {}).get(action_name), dict):
            tier = str(adapter["actions"][action_name].get("tier") or "http").lower()
        use_daemon = tier in ("mv3_fetch", "page_fetch", "dom_macro")

    if use_daemon:
        entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
        req = {
            "runSite": {
                "site": site_name,
                "action": action_name,
                "args": action_args,
                "confirmWrite": opts["confirm_write"],
                "raw": opts["raw"],
                "adapterPath": opts["adapter"],
                "pages": opts["pages"],
                "maxChars": opts["max_chars"],
                "autoHeal": opts["auto_heal"],
                "maxAgeMs": opts["max_age_ms"],
                "changesOnly": opts["changes_only"],
                "watchId": opts["watch_id"],
                "threshold": opts["threshold"],
                "outDir": opts["out_dir"],
            }
        }
        out_str = execute_via_daemon(req, entry)
        try:
            result = json.loads(out_str)
        except ValueError:
            sys.stdout.write(out_str + "\n")
            return 0 if not out_str.startswith("Error:") else 1
    else:
        result = run_site_action(
            site_name,
            action_name,
            action_args,
            confirm_write=opts["confirm_write"],
            raw=opts["raw"],
            adapter_path=opts["adapter"],
            pages=opts["pages"],
            max_chars=opts["max_chars"],
            auto_heal=opts["auto_heal"],
            max_age_ms=opts["max_age_ms"],
            changes_only=opts["changes_only"],
            watch_id=opts["watch_id"],
            threshold=opts["threshold"],
            out_dir=opts["out_dir"],
        )

    if opts["auto_heal"] and (int(result.get("status") or 0) in (401, 403) or result.get("drift_detected")):
        if custom_env:
            from fmu.headlessify import run_site_action
            from fmu.site_compiler import heal_site

            healed = heal_site(site_name, action_name if action_name != "auto" else None, args=action_args or None)
            if healed.get("ok"):
                result = run_site_action(
                    site_name,
                    action_name,
                    action_args,
                    confirm_write=opts["confirm_write"],
                    raw=opts["raw"],
                    adapter_path=opts["adapter"],
                    pages=opts["pages"],
                    max_chars=opts["max_chars"],
                )
        else:
            entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
            heal_req: dict[str, Any] = {"op": "heal", "domain": site_name}
            if action_name and action_name != "auto":
                heal_req["action"] = action_name
            if action_args:
                heal_req["args"] = action_args
            heal_raw = execute_via_daemon({"headlessify": heal_req}, entry)
            try:
                healed = json.loads(heal_raw)
            except ValueError:
                healed = {"ok": False}
            if healed.get("ok"):
                retry_out = execute_via_daemon(
                    {
                        "runSite": {
                            "site": site_name,
                            "action": action_name,
                            "args": action_args,
                            "pages": opts["pages"],
                            "maxChars": opts["max_chars"],
                            "confirmWrite": opts["confirm_write"],
                            "raw": opts["raw"],
                            "adapterPath": opts["adapter"],
                        }
                    },
                    entry,
                )
                try:
                    result = json.loads(retry_out)
                except ValueError:
                    sys.stdout.write(retry_out + "\n")
                    return 0 if not retry_out.startswith("Error:") else 1

    if result.get("hint") and not result.get("ok"):
        sys.stderr.write(f"No site adapter for '{site_name}'. Install it with: {result['hint']}\n")
        if result["hint"] != "fmu site install --pack starter":
            sys.stderr.write("Or get the whole starter registry: fmu site install --pack starter\n")
    if opts["json"] or not result.get("ok"):
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        return 0 if result.get("ok") else 1

    sys.stdout.write(
        f'# fmu-site domain="{result.get("domain")}" action="{result.get("action") or action_name}" '
        f'tier="{result.get("tier")}" status={result.get("status")} ms={result.get("ms")} tok~{result.get("est_tokens")}\n'
    )
    sys.stdout.write(json.dumps(result.get("data"), ensure_ascii=False, indent=2) + "\n")
    return 0


def _run_opencli_cli(argv: list[str], *, bin_path: Path | None = None) -> int:
    usage = (
        "Usage:\n"
        "  fmu opencli <site> <command> [args...] [--json] [--raw] [--timeout 60] [--keep-tab] [--tab-id <chromeTabId>]\n"
        "  fmu opencli list\n"
        "\n"
        "Runs jackwener/OpenCLI adapters through FMU's existing MV3 Chrome extension via OPENCLI_CDP_ENDPOINT\n"
        "(0 extra extension, 0 OpenCLI daemon, 0 tabs for public commands, auto-closed background Agent tab for auth).\n"
    )
    if not argv or (len(argv) == 1 and argv[0] in ("-h", "--help", "help")):
        sys.stdout.write(usage)
        return 0

    pass_args: list[str] = []
    want_json = False
    want_raw = False
    keep_tab = False
    timeout = 60.0
    tab_id: int | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("--fmu-json", "--json"):
            want_json = True
            i += 1
            continue
        if tok in ("--fmu-raw", "--raw"):
            want_raw = True
            i += 1
            continue
        if tok in ("--fmu-keep-tab", "--keep-tab"):
            keep_tab = True
            i += 1
            continue
        if tok in ("--fmu-timeout", "--timeout") and i + 1 < len(argv):
            timeout = float(argv[i + 1])
            i += 2
            continue
        if tok in ("--fmu-tab-id", "--tab-id") and i + 1 < len(argv):
            tab_id = int(argv[i + 1])
            i += 2
            continue
        pass_args.append(tok)
        i += 1

    if not pass_args:
        sys.stderr.write(usage)
        return 2

    entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
    req: dict[str, Any] = {
        "opencli": {
            "args": pass_args,
            "timeout": timeout,
            "keepTab": keep_tab,
            "raw": want_raw,
        }
    }
    if tab_id is not None:
        req["opencli"]["tabId"] = tab_id
    out_str = execute_via_daemon(req, entry)
    try:
        result = json.loads(out_str)
    except ValueError:
        sys.stdout.write(out_str + "\n")
        return 0 if not out_str.startswith("Error:") else 1

    if want_json or not result.get("ok"):
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        return 0 if result.get("ok") else 1

    if "data" in result:
        sys.stdout.write(
            f'# fmu-opencli cmd="{" ".join(pass_args)}" '
            f'tab_used={str(bool(result.get("tab_used"))).lower()} '
            f'ms={result.get("ms")} tok~{result.get("est_tokens")}\n'
        )
        sys.stdout.write(json.dumps(result["data"], ensure_ascii=False, indent=2) + "\n")
    else:
        stdout_text = str(result.get("stdout") or "")
        if stdout_text:
            sys.stdout.write(stdout_text + "\n")
    return 0


def _run_headlessify_cli(argv: list[str], *, bin_path: Path | None = None) -> int:
    import argparse

    from fmu.headlessify import (
        normalize_domain,
        probe_and_verify_action,
        save_adapter,
        synthesize_actions_from_trace,
    )

    usage = (
        "Usage:\n"
        "  fmu headlessify probe <url> [--domain <dom>] [--action <name>] [--no-save] [--allow-sensitive] [--dry-run] [--json]\n"
        "  fmu headlessify watch [url_or_tab] [--mode chrome|headless] [--out trace.jsonl] [--save-har [PATH]] [--no-save] [--dry-run] [--json]\n"
        "  fmu headlessify analyze <trace.jsonl> [--probe] [--save] [--allow-sensitive] [--json]\n"
    )
    if not argv or argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(usage)
        return 0

    sub = argv[0]
    rest = argv[1:]
    entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()

    if sub == "probe":
        p = argparse.ArgumentParser(prog="fmu headlessify probe")
        p.add_argument("url", help="Endpoint URL to probe across T1 (HTTP) -> T2 (MV3 fetch) -> T3 (tab fetch)")
        p.add_argument("--domain", default=None)
        p.add_argument("--action", default=None)
        p.add_argument("--method", default="GET")
        p.add_argument("--body", default=None, help="JSON request body")
        p.add_argument("--query", default=None, help="JSON query mapping")
        p.add_argument("--headers", default=None, help="JSON request headers")
        p.add_argument("--auth", default=None, help="JSON auth descriptor")
        p.add_argument("--no-save", action="store_true")
        p.add_argument("--allow-sensitive", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--json", action="store_true", dest="json_output")
        args = p.parse_args(rest)
        def _json_option(raw: str | None, label: str, *, expect_dict: bool = False) -> Any:
            if raw is None:
                return None
            try:
                value = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"--{label} must be JSON: {exc}") from exc
            if expect_dict and not isinstance(value, dict):
                raise ValueError(f"--{label} must be a JSON object")
            return value
        try:
            body = _json_option(args.body, "body")
            query = _json_option(args.query, "query", expect_dict=True)
            headers = _json_option(args.headers, "headers", expect_dict=True)
            auth = _json_option(args.auth, "auth", expect_dict=True)
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 2
        if args.dry_run:
            from fmu.site_preflight import preflight_capture

            extra: dict[str, Any] = {"request": {"method": args.method, "url": args.url}}
            if body is not None:
                extra["request"]["body"] = body
            if query is not None:
                extra["request"]["query"] = query
            if headers is not None:
                extra["request"]["headers"] = headers
            if auth is not None:
                extra["request"]["auth"] = auth
            pf = preflight_capture(
                args.url,
                allow_sensitive=args.allow_sensitive,
                extra_spec=extra,
            )
            sys.stdout.write(json.dumps(pf, ensure_ascii=False, indent=2) + "\n")
            return 0 if pf.get("ok") else 1
        req = {
            "headlessify": {
                "op": "probe",
                "url": args.url,
                "domain": args.domain or normalize_domain(args.url),
                "action": args.action,
                "method": args.method,
                "body": body,
                "query": query,
                "headers": headers,
                "auth": auth,
                "save": not args.no_save,
                "allowSensitive": args.allow_sensitive,
            }
        }
        out_str = execute_via_daemon(req, entry)
        try:
            res = json.loads(out_str)
        except ValueError:
            sys.stdout.write(out_str + "\n")
            return 1
        if args.json_output or not res.get("ok"):
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            return 0 if res.get("ok") else 1
        bench = (res.get("action") or {}).get("bench") or {}
        sys.stdout.write(
            f'# fmu-headlessify verified tier="{res.get("tier")}" action="{res.get("action_name")}" '
            f'ms={bench.get("ms")} tok~{bench.get("projected_tokens")} saved="{res.get("saved_path")}"\n'
        )
        return 0

    if sub == "watch":
        p = argparse.ArgumentParser(prog="fmu headlessify watch")
        p.add_argument("target", nargs="?", default=None, help="URL to open or numeric Chrome tab ID to attach")
        p.add_argument("--mode", choices=("chrome", "headless"), default="chrome")
        p.add_argument("--out", default=None, help="Optional path to save captured trace JSONL")
        p.add_argument("--save-har", dest="save_har", nargs="?", const="auto", default=None, help="Save redacted HAR capture to ~/.fmu/captures/<run_id>.har or PATH")
        p.add_argument("--no-save", action="store_true")
        p.add_argument("--allow-sensitive", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--json", action="store_true", dest="json_output")
        args = p.parse_args(rest)
        if args.dry_run:
            from fmu.site_preflight import preflight_capture

            target_url = None
            if args.target and not str(args.target).isdigit() and ("://" in str(args.target) or "." in str(args.target)):
                target_url = args.target if "://" in str(args.target) else f"https://{args.target}"
            pf = preflight_capture(
                target_url,
                save_har=args.save_har,
                allow_sensitive=args.allow_sensitive,
            )
            sys.stdout.write(json.dumps(pf, ensure_ascii=False, indent=2) + "\n")
            return 0 if pf.get("ok") else 1
        start_spec: dict[str, Any] = {"op": "startCapture", "mode": args.mode}
        if args.target:
            if str(args.target).isdigit():
                start_spec["tab"] = int(args.target)
            elif "://" in str(args.target) or "." in str(args.target):
                start_spec["url"] = args.target if "://" in str(args.target) else f"https://{args.target}"
            else:
                start_spec["tabId"] = args.target
        else:
            start_spec["tabId"] = "t1"
        started_raw = execute_via_daemon({"headlessify": start_spec}, entry)
        started = json.loads(started_raw)
        if not started.get("ok"):
            sys.stderr.write(f"Error starting watch capture: {started}\n")
            return 1
        tab_id = str(started.get("tabId") or "t1")
        sys.stderr.write(f'Watching network on tab "{tab_id}". Perform the workflow in Chrome, then press Enter to stop...\n')
        sys.stderr.flush()
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            pass
        stopped_raw = execute_via_daemon({"headlessify": {"op": "stopCapture", "tabId": tab_id}}, entry)
        stopped = json.loads(stopped_raw)
        records = stopped.get("records") or []
        actions = stopped.get("actions") or []
        har_meta: dict[str, Any] | None = None
        if args.save_har is not None:
            from fmu.site_har import save_capture

            har_meta = save_capture(
                records,
                source_url=start_spec.get("url"),
                out_path=args.save_har,
            )
        if args.out:
            out_p = Path(args.out).expanduser()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            with out_p.open("w", encoding="utf-8") as fp:
                for rec in records:
                    fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
        synthesized = synthesize_actions_from_trace(records, actions, allow_sensitive=args.allow_sensitive)
        saved_paths: list[str] = []
        if not args.no_save:
            for dom, spec in synthesized.items():
                verified_acts: dict[str, Any] = {}
                for aname, acand in (spec.get("actions") or {}).items():
                    if str(acand.get("side_effect") or "read") != "read":
                        verified_acts[aname] = acand
                        continue
                    probe_raw = execute_via_daemon(
                        {
                            "headlessify": {
                                "op": "probe",
                                "url": (acand.get("request") or {}).get("url"),
                                "domain": dom,
                                "action": aname,
                                "save": True,
                                "allowSensitive": args.allow_sensitive,
                            }
                        },
                        entry,
                    )
                    try:
                        pres = json.loads(probe_raw)
                        if pres.get("ok") and pres.get("saved_path"):
                            saved_paths.append(str(pres["saved_path"]))
                    except ValueError:
                        pass
        summary: dict[str, Any] = {"ok": True, "captured_records": len(records), "domains": sorted(synthesized.keys()), "saved": sorted(set(saved_paths))}
        if har_meta is not None:
            summary["har_run_id"] = har_meta["run_id"]
            summary["har_path"] = har_meta["path"]
            summary["har_scrubbed"] = har_meta["scrubbed"]
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        return 0

    if sub == "analyze":
        p = argparse.ArgumentParser(prog="fmu headlessify analyze")
        p.add_argument("trace", help="Path to captured JSONL or HAR file")
        p.add_argument("--probe", action="store_true", help="Auto-probe synthesized read-only endpoints")
        p.add_argument("--save", action="store_true", help="Save synthesized adapters to ~/.fmu/sites/")
        p.add_argument("--allow-sensitive", action="store_true")
        p.add_argument("--json", action="store_true", dest="json_output")
        args = p.parse_args(rest)
        src = Path(args.trace).expanduser()
        raw_txt = src.read_text(encoding="utf-8")
        events: list[dict[str, Any]] = []
        parsed_whole: Any = None
        try:
            parsed_whole = json.loads(raw_txt)
        except ValueError:
            parsed_whole = None
        if isinstance(parsed_whole, dict) and isinstance(parsed_whole.get("log"), dict) and isinstance(parsed_whole["log"].get("entries"), list):
            for ent in parsed_whole["log"]["entries"]:
                rq = ent.get("request") or {}
                rs = ent.get("response") or {}
                events.append(
                    {
                        "url": rq.get("url", ""),
                        "method": rq.get("method", "GET"),
                        "status": rs.get("status", 200),
                        "mime_type": (rs.get("content") or {}).get("mimeType", ""),
                        "resource_type": "fetch",
                        "request_headers": {h["name"]: h["value"] for h in (rq.get("headers") or []) if "name" in h},
                        "request_body": (rq.get("postData") or {}).get("text"),
                        "response_body": (rs.get("content") or {}).get("text"),
                    }
                )
        elif isinstance(parsed_whole, dict) and isinstance(parsed_whole.get("records"), list):
            events = parsed_whole["records"]
        elif isinstance(parsed_whole, dict) and parsed_whole.get("url"):
            events = [parsed_whole]
        elif isinstance(parsed_whole, list):
            events = [x for x in parsed_whole if isinstance(x, dict)]
        else:
            for line in raw_txt.splitlines():
                line = line.strip()
                if line:
                    try:
                        rec = json.loads(line)
                        if isinstance(rec, dict):
                            events.append(rec)
                    except ValueError:
                        pass
        synthesized = synthesize_actions_from_trace(events, allow_sensitive=args.allow_sensitive)
        saved_paths: list[str] = []
        for dom, spec in synthesized.items():
            if args.probe:
                for aname, acand in list((spec.get("actions") or {}).items()):
                    if str(acand.get("side_effect") or "read") == "read":
                        pr = probe_and_verify_action(dom, acand, allow_write=False)
                        if pr.get("ok"):
                            spec["actions"][aname] = pr["action"]
            if args.save:
                saved_paths.append(str(save_adapter(spec, merge=True)))
        out_obj = {"ok": True, "events_in": len(events), "sites": synthesized, "saved": saved_paths}
        sys.stdout.write(json.dumps(out_obj, ensure_ascii=False, indent=2) + "\n")
        return 0

    sys.stderr.write(f"Unknown headlessify subcommand: {sub}\n{usage}")
    return 2


_SHELL_VERBS = ("open", "snap", "snapshot", "diff", "click", "fill", "app", "close", "repl", "annotate")


def _run_shell(command: str, args: list[str], entry: Path) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog=f"fmu {command}", allow_abbrev=False)
    req: dict[str, Any] = {"session": "shell", "mode": "current"}
    if command == "annotate":
        parser.add_argument("--clear", action="store_true", required=True)
        target = parser.add_mutually_exclusive_group()
        target.add_argument("--app")
        target.add_argument("--session", help="Open browser session, e.g. shell")
        opts = parser.parse_args(args)
        req = {"clearAnnotations": True, "surface": "app"}
        if opts.app:
            req["app"] = opts.app
        elif opts.session:
            req = {"clearAnnotations": True, "session": opts.session}
    elif command == "open":
        parser.add_argument("url")
        target = parser.add_mutually_exclusive_group()
        target.add_argument("--chrome", action="store_true", help="Use logged-in Chrome via the extension")
        target.add_argument("--headless", action="store_true", help="Use isolated Chromium (default)")
        opts = parser.parse_args(args)
        from fmu.request import _normalize_nav_url

        req.update(url=_normalize_nav_url(opts.url), mode="extension" if opts.chrome else "headless", diff=False)
    elif command == "repl":
        parser.add_argument("code", nargs="?", help="Inline Python, @file, or - for stdin (default when piped)")
        parser.add_argument("-s", "--session-label", help="Chrome Agent tab group label")
        parser.add_argument("--timeout", type=float, help="Pass a timeout in seconds with the REPL request")
        opts = parser.parse_args(args)
        code = opts.code
        if code is None and sys.stdin.isatty():
            parser.error("provide Python code, @file, or - for stdin")
        if code is None or code == "-":
            code = sys.stdin.read()
        elif code.startswith("@"):
            try:
                code = Path(code[1:]).expanduser().read_text(encoding="utf-8")
            except (OSError, UnicodeError, RuntimeError) as exc:
                parser.error(f"cannot read {code[1:]}: {exc}")
        if not code.strip():
            parser.error("REPL code cannot be empty")
        req = {"code": code}
        if opts.session_label is not None:
            req["sessionLabel"] = opts.session_label
        if opts.timeout is not None:
            req["timeout"] = opts.timeout
    elif command == "app":
        parser.add_argument("app")
        parser.add_argument("action", choices=["click"])
        parser.add_argument("targets", nargs="+")
        opts = parser.parse_args(args)
        req = {"surface": "app", "app": opts.app, "steps": [
            {"op": "click", "name": target} for target in opts.targets
        ]}
    elif command in ("snap", "snapshot", "diff"):
        if command != "diff":
            parser.add_argument("-i", action="store_true", help="Only show interactive elements")
        opts = parser.parse_args(args)
        req["diff"] = command == "diff"
    elif command == "close":
        parser.parse_args(args)
        req["steps"] = [{"op": "close"}]
    else:
        parser.add_argument("target", help="@uid or visible label")
        if command == "fill":
            parser.add_argument("value")
        opts = parser.parse_args(args)
        req["steps"] = [{"op": command, **vars(opts)}]

    out = execute_traced(req, lambda r: execute_via_daemon(r, entry))
    if out.startswith("Error:") or "! errors:" in out:
        print(out, file=sys.stderr)
        return 1
    if command in ("snap", "snapshot") and opts.i:
        out = "\n".join(line for line in out.splitlines()
                        if re.match(r"^@u\d+ (?!heading|row |text |canvas|iframe)", line))
    print(out)
    return 0


def _dispatch_cli(bin_path: Path | None, *, help_requested: bool) -> int:
    command = sys.argv[1] if len(sys.argv) >= 2 else ""
    args = ["--help"] if help_requested else sys.argv[2:]
    if command == "--peaks":
        if sys.platform != "darwin":
            print("CPU peak reporting is only supported on macOS", file=sys.stderr)
            return 1
        # A diagnostic must never start or upgrade a runtime.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            try:
                conn.connect(DEFAULT_RUNTIME_SOCK)
                conn.sendall(b'{"runtimeHandshake":true,"peakReport":true}\n')
                with conn.makefile("r", encoding="utf-8") as response:
                    report = json.loads(response.readline())
            except (FileNotFoundError, ConnectionError, TimeoutError):
                print("No reachable FMU daemon", file=sys.stderr)
                return 1
        if "windows" not in report:
            print("Running daemon does not support --peaks", file=sys.stderr)
            return 1
        print(json.dumps(report))
        return 0
    if command == "isolated":
        from fmu.isolated_chrome import run

        return run(sys.argv[2:])
    if command == "diff" and args[:1] == ["screenshot"]:
        import argparse
        from fmu.visual_diff import diff_screenshots

        p = argparse.ArgumentParser(prog="fmu diff screenshot")
        p.add_argument("before")
        p.add_argument("after")
        p.add_argument("--out", default=None)
        p.add_argument("--threshold", type=int, default=10)
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(args[1:])
        try:
            res = diff_screenshots(a.before, a.after, out_path=a.out, threshold=a.threshold)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0
    if command in _SHELL_VERBS:
        return _run_shell(command, args, bin_path or Path(__file__).resolve())
    if command in ("doctor", "extension", "onboard"):
        from fmu.onboarding import run_onboarding

        return run_onboarding(command, args, bin_path or Path(__file__).resolve())
    if command in ("update", "--update"):
        return _run_update_cli(args)
    if command in ("report-issue", "--report-issue"):
        return _run_report_issue_cli(args)
    if command in ("setup", "install-skill", "--install-skill"):
        from fmu.setup_cmd import run_setup

        return run_setup(args)
    if command in ("autofill-plan", "--autofill-plan"):
        return _run_autofill_plan_cli(args, bin_path=bin_path)
    if command == "do":
        import argparse
        from fmu.site_router import route_goal

        p = argparse.ArgumentParser(prog="fmu do")
        p.add_argument("target", help="Target URL or installed site slug")
        p.add_argument("goal", nargs="?", default="", help="Natural-language goal or action name")
        p.add_argument("--action", default="")
        p.add_argument("--args", default="{}")
        p.add_argument("--max-age-ms", type=int, default=0)
        p.add_argument("--max-chars", type=int, default=16000)
        p.add_argument("--confirm-write", action="store_true")
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(args)
        parsed_args = json.loads(a.args) if a.args else {}
        if can_connect_runtime_daemon() and not (os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR")):
            entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
            out_str = execute_via_daemon({
                "do": {
                    "target": a.target, "goal": a.goal, "action": a.action,
                    "args": parsed_args, "maxAgeMs": a.max_age_ms,
                    "maxChars": a.max_chars, "confirmWrite": a.confirm_write,
                }
            }, entry)
            sys.stdout.write(out_str + "\n")
            try:
                return 0 if json.loads(out_str).get("ok") else 1
            except ValueError:
                return 0 if not out_str.startswith("Error:") else 1
        res = route_goal(
            a.target, a.goal, action=a.action, args=parsed_args,
            max_age_ms=a.max_age_ms, max_chars=a.max_chars, confirm_write=a.confirm_write,
        )
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        return 0 if res.get("ok") else 1

    if command == "webmcp":
        import argparse

        p = argparse.ArgumentParser(prog="fmu webmcp")
        p.add_argument("op", choices=("list", "schema", "invoke", "cancel"))
        p.add_argument("--url", default="")
        p.add_argument("--tab", default="")
        p.add_argument("--name", default="")
        p.add_argument("--args", default="{}")
        p.add_argument("--id", dest="inv_id", default="")
        p.add_argument("--json", action="store_true", dest="json_output")
        a = p.parse_args(args)
        entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
        out_str = execute_via_daemon({
            "webmcp": {
                "op": a.op, "url": a.url, "tabId": a.tab or None,
                "name": a.name, "args": json.loads(a.args) if a.args else {}, "id": a.inv_id,
            }
        }, entry)
        sys.stdout.write(out_str + "\n")
        try:
            return 0 if json.loads(out_str).get("ok") else 1
        except ValueError:
            return 0 if not out_str.startswith("Error:") else 1

    if command in ("learn", "--learn"):
        return _run_site_cli(["learn", *args], bin_path=bin_path)
    if command in ("bench", "--bench"):
        from fmu.site_bench import run_bench_cli

        return run_bench_cli(args)
    if command in ("site", "--site"):
        if help_requested and sys.argv[2:3] in (
            ["heal"], ["mcp"], ["search"], ["install"], ["share"],
            ["re-engineer"], ["captures"], ["preflight"], ["list"], ["show"],
        ):
            args = [sys.argv[2], "--help"]
        return _run_site_cli(args, bin_path=bin_path)
    if command in ("opencli", "--opencli"):
        return _run_opencli_cli(args, bin_path=bin_path)
    if command in ("headlessify", "--headlessify"):
        if help_requested:
            args = sys.argv[2:3] + ["--help"]
        return _run_headlessify_cli(args, bin_path=bin_path)
    if command in ("replay", "--replay", "trace-html"):
        if help_requested or "help" in args:
            sys.stdout.write(
                "Usage: fmu replay <trace.jsonl> [-o out.html|out.svg]\n"
                "  Render an FMU_TRACE=<file> (or perf log) run as an HTML/animated-SVG replay\n"
                "  with @uid bounds, +/~/- diff counts, and per-step ms HUD.\n"
            )
            return 0
        from fmu.replay import render_trace

        out_path = None
        if "-o" in args:
            i = args.index("-o")
            out_path = args[i + 1] if i + 1 < len(args) else None
            args = args[:i] + args[i + 2 :]
        if len(args) != 1 or (("-o" in sys.argv[2:]) and not out_path):
            sys.stderr.write("Usage: fmu replay <trace.jsonl> [-o out.html|out.svg]\n")
            return 2
        try:
            dest = render_trace(args[0], out_path)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        sys.stdout.write(f'# fmu-replay out="{dest}"\n')
        return 0
    if help_requested:
        sys.stdout.write(USAGE_TEXT)
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("-v", "--version", "version"):
        sys.stdout.write(f"faster-mac-use {__version__}\n{ATTRIBUTION}\nLicense: AGPL-3.0-only with Section 7 attribution terms (ATTRIBUTION.md)\n")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--status", "status", "--menubar"):
        _run_status_cli(sys.argv[2:])
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--highlight", "highlight"):
        from fmu.stop_control import highlight_target_window

        print(highlight_target_window())
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--stop", "stop"):
        from fmu.stop_control import engage_user_stop

        print(engage_user_stop())
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--resume", "resume"):
        from fmu.stop_control import clear_user_stop

        print(clear_user_stop())
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--preview", "preview"):
        from fmu.browser_cdp import _preview_enabled, _preview_watching_file
        from fmu.mac_engine import MacNativeEngine, _menubar_socket_path
        from fmu.prefs import load_prefs, save_prefs

        op = sys.argv[2].lower() if len(sys.argv) >= 3 else "status"
        if len(sys.argv) > 3 or op not in ("on", "off", "status"):
            bad_val = " ".join(sys.argv[2:])
            sys.stderr.write(
                f"Error: Invalid preview subcommand {bad_val!r}: expected 'off', 'on', or 'status'.\n"
                "Usage: fmu preview off|on|status\n"
            )
            return 2
        sock_path = _menubar_socket_path()
        if op in ("on", "off"):
            enabled = op == "on"
            updates: dict[str, Any] = {"livePreview": enabled}
            if not enabled:
                updates["liveView"] = False
            prefs = save_prefs(updates)
            if not enabled:
                _preview_watching_file().unlink(missing_ok=True)
            if Path(sock_path).exists():
                try:
                    print(MacNativeEngine(socket_path=sock_path).execute({"livePreview": enabled}))
                    return 0
                except (OSError, RuntimeError, TimeoutError):
                    pass
            watching = _preview_watching_file().exists()
            print(
                f"# fmu-preview livePreview={str(prefs.get('livePreview', True) is not False).lower()} "
                f"liveView={str(prefs.get('liveView', False) is True).lower()} "
                f"watching={str(watching).lower()} enabled={str(_preview_enabled()).lower()}"
            )
            return 0
        prefs = load_prefs()
        watching = _preview_watching_file().exists()
        print(
            f"# fmu-preview livePreview={str(prefs.get('livePreview', True) is not False).lower()} "
            f"liveView={str(prefs.get('liveView', False) is True).lower()} "
            f"watching={str(watching).lower()} enabled={str(_preview_enabled()).lower()}"
        )
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--live-view", "live-view"):
        if len(sys.argv) == 3 and sys.argv[2] in ("on", "off"):
            from fmu.platform import get_platform_backend

            print(get_platform_backend().desktop.execute({"liveView": sys.argv[2] == "on"}))
            return 0
        if len(sys.argv) < 3:
            sys.stderr.write("Error: --live-view requires a value: expected 'on' or 'off'.\nUsage: fmu --live-view on|off\n")
        else:
            bad_val = " ".join(sys.argv[2:])
            sys.stderr.write(
                f"Error: Invalid --live-view value {bad_val!r}: expected 'on' or 'off'.\nUsage: fmu --live-view on|off\n"
            )
        return 2
    if len(sys.argv) >= 2 and sys.argv[1] in ("--clear-logs", "clear-logs"):
        from fmu.telemetry import clear_perf_logs, get_log_dir

        removed = clear_perf_logs()
        sys.stdout.write(f'# fmu-perf cleared={removed} logs="{get_log_dir()}"\n')
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--perf", "--stats", "perf", "stats"):
        from fmu.telemetry import build_perf_report, clear_perf_logs, get_log_dir

        if "--clear" in sys.argv[2:] or "clear" in sys.argv[2:]:
            removed = clear_perf_logs()
            sys.stdout.write(f'# fmu-perf cleared={removed} logs="{get_log_dir()}"\n')
            return 0
        days = 7
        fmt = "json" if "--json" in sys.argv[2:] else "markdown"
        for arg in sys.argv[2:]:
            if arg.isdigit():
                days = max(1, int(arg))
        sys.stdout.write(build_perf_report(days=days, fmt=fmt) + "\n")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("mcp", "--mcp"):
        serve_mcp(bin_path)
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--daemon", "daemon"):
        from fmu.cua_runtime import serve_runtime_daemon

        sock = sys.argv[2] if len(sys.argv) >= 3 else None
        serve_runtime_daemon(sock)
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--reset", "reset"):
        from fmu.stop_control import clear_user_stop

        clear_user_stop()
        req: dict[str, object] = {"reset": True, "resume": True}
    elif len(sys.argv) >= 2 and sys.argv[1] in ("--cleanup-tabs", "cleanup-tabs"):
        flags = set(sys.argv[2:])
        spec: dict[str, object] = {}
        if "--dry-run" in flags or "-n" in flags:
            spec["dryRun"] = True
        if "--force" in flags or "--safe-reap" in flags:
            spec["forceSafeReap"] = True
        if "--json" in flags:
            spec["format"] = "json"
        req = {"cleanupTabs": spec or True}
    elif len(sys.argv) >= 2 and sys.argv[1] == "tabs":
        import argparse

        tabs_parser = argparse.ArgumentParser(prog="fmu tabs")
        tabs_parser.add_argument("op", choices=("status", "cleanup", "close"), nargs="?", default="status")
        tabs_parser.add_argument("--json", action="store_true")
        tabs_parser.add_argument("--dry-run", "-n", action="store_true")
        tabs_parser.add_argument("--idle-minutes", type=float)
        tabs_parser.add_argument("--orphans-only", action="store_true")
        tabs_parser.add_argument("--item", type=int, help="Orca item number")
        tabs_parser.add_argument("--session", type=str, help="Orca session, dispatch, or FMU agent session ID")
        tabs_parser.add_argument("--stale", action="store_true", help="Target stale/idle/orphaned FMU tabs")
        tabs_parser.add_argument("--force", action="store_true", help="Also close keep/user-touched FMU tabs (never human tabs)")
        tabs_args = tabs_parser.parse_args(sys.argv[2:])
        if tabs_args.op == "close" and tabs_args.item is None and not tabs_args.session and not tabs_args.stale:
            sys.stderr.write("Error: `fmu tabs close` requires at least one of --item <N>, --session <ID>, or --stale.\n")
            return 2
        tabs_spec: dict[str, object] = {
            "op": tabs_args.op,
            "dryRun": tabs_args.dry_run,
            "orphansOnly": tabs_args.orphans_only,
            "format": "json" if tabs_args.json else "text",
        }
        if tabs_args.idle_minutes is not None:
            tabs_spec["idleMinutes"] = tabs_args.idle_minutes
        if tabs_args.item is not None:
            tabs_spec["item"] = tabs_args.item
        if tabs_args.session:
            tabs_spec["session"] = tabs_args.session
        if tabs_args.stale:
            tabs_spec["stale"] = True
        if tabs_args.force:
            tabs_spec["force"] = True
        req = {"agentTabs": tabs_spec}
    elif len(sys.argv) >= 2 and sys.argv[1] in ("--reopen-tab", "reopen-tab"):
        idx = int(sys.argv[2]) if len(sys.argv) >= 3 and sys.argv[2].isdigit() else 0
        req = {"reopenClosedTab": {"index": idx, "active": True}}
    elif len(sys.argv) >= 2 and sys.argv[1] in ("--shutdown", "shutdown"):
        req = {"shutdown_daemon": True, "force": True, "clientVersion": __version__}
    elif len(sys.argv) >= 2:
        try:
            req = json.loads(sys.argv[1])
        except ValueError as exc:
            sys.stderr.write(f"Error: Invalid JSON argument: {exc}\n{USAGE_TEXT}")
            return 2
    elif not sys.stdin.isatty():
        raw_stdin = sys.stdin.read().strip()
        if not raw_stdin:
            sys.stderr.write(USAGE_TEXT)
            return 2
        try:
            req = json.loads(raw_stdin)
        except ValueError as exc:
            sys.stderr.write(f"Error: Invalid JSON on stdin: {exc}\n{USAGE_TEXT}")
            return 2
    else:
        sys.stderr.write(USAGE_TEXT)
        return 2

    if not isinstance(req, dict):
        sys.stderr.write("Error: Request payload must be a JSON object.\n")
        return 2

    surface = req.get("surface") or ("app" if "app" in req else "web")
    if (
        surface == "app"
        and "code" not in req
        and "parallel" not in req
        and not req.get("getCursors")
        and not req.get("reset")
        and not req.get("stop")
        and not req.get("resume")
        and not req.get("statusBar")
        and not req.get("getStatus")
        and not req.get("clickStatusBar")
        and not req.get("shutdown_daemon")
    ):
        from fmu.platform import get_platform_backend

        print(execute_traced(req, get_platform_backend().desktop.execute))
        return 0

    entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
    out = execute_traced(req, lambda r: execute_via_daemon(r, entry))
    print(out)
    return int(out.startswith("Error: [WAIT_FAILED]"))


def main(bin_path: Path | None = None) -> None:
    _ensure_utf8_stdio()
    args = sys.argv[1:]
    help_requested = args[:1] == ["help"] or "-h" in args or "--help" in args
    rc = _dispatch_cli(bin_path, help_requested=help_requested)
    if rc == 0 and not help_requested and _should_emit_tty_update_notice(sys.argv):
        from fmu.update import update_hint

        if hint := update_hint():
            print(hint, file=sys.stderr)
    if rc != 0:
        sys.exit(rc)


if __name__ == "__main__":
    main()

