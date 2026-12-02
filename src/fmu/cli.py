# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""CLI, Warm Daemon & MCP Server entrypoint for Faster Mac Use (fmu)."""

from __future__ import annotations
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

_SRC_DIR = str(Path(__file__).resolve().parents[1])
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

DEFAULT_RUNTIME_SOCK = os.environ.get("FMU_RUNTIME_SOCK", "/tmp/fmu-runtime.sock")
_CODE_WAIT_MS_RE = re.compile(
    r"(?:waitFor|wait_for|waitUntil|wait)\s*\([^)]*?(\b\d{3,6}\b)|timeoutMs\s*[:=]\s*(\d{3,6})"
)


def _estimate_request_wait_s(req: dict[str, Any]) -> float:
    extra_s = 0.0
    raw_steps = req.get("steps")
    if isinstance(raw_steps, list):
        for st_item in raw_steps:
            if isinstance(st_item, dict):
                raw_ms = (
                    st_item.get("timeoutMs")
                    or st_item.get("timeout")
                    or st_item.get("ms")
                    or st_item.get("wait")
                    or 0
                )
                try:
                    ms_val = float(raw_ms)
                except (TypeError, ValueError):
                    ms_val = 0.0
                if ms_val > 0 and ms_val != float("inf"):
                    extra_s += ms_val / 1000.0
    code_str = str(req.get("code") or "")
    if code_str:
        for m in _CODE_WAIT_MS_RE.finditer(code_str):
            raw_ms = m.group(1) or m.group(2)
            if raw_ms:
                extra_s += min(30.0, float(raw_ms) / 1000.0)
    par = req.get("parallel")
    if isinstance(par, list) and par:
        sub_waits = [_estimate_request_wait_s(sub) for sub in par if isinstance(sub, dict)]
        extra_s = max(extra_s, 30.0, (max(sub_waits) + 15.0) if sub_waits else 30.0)
    return extra_s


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
    )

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
                "agentSessions",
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

    if not ipc.is_daemon_running():
        if req.get("shutdown_daemon"):
            return "# fmu daemon stopped"
        if req.get("reset") and len(req) == 1 or (req.get("reset") and req.get("resume") and len(req) == 2):
            if req.get("resume"):
                clear_user_stop()
            backend.desktop.reset()
            return "# fmu runtime reset"

        spawn_lock = backend.make_file_lock(ipc.spawn_lock_path())
        if not spawn_lock.acquire(timeout=-1.0):
            raise RuntimeError('DAEMON_START_LOCK: could not acquire daemon spawn lock')
        try:
            if not ipc.is_daemon_running():
                t_spawn0 = time.perf_counter()
                log_dir = ipc.spawn_lock_path().parent / 'daemon-boot'
                log_dir.mkdir(parents=True, exist_ok=True)
                boot_log = log_dir / f'boot-{time.time_ns()}-{os.getpid()}.log'
                # A file cannot fill a pipe or block the daemon; preserve the
                # original traceback even when readiness is never published.
                with boot_log.open('ab') as boot_stream:
                    proc = subprocess.Popen(
                        ipc.daemon_cmd(fmu_bin_path),
                        stdout=subprocess.DEVNULL,
                        stderr=boot_stream,
                        stdin=subprocess.DEVNULL,
                        **backend.detached_popen_kwargs(),
                    )
                proc._child_created = False  # type: ignore[attr-defined]  # Detach from Popen finalizer.
                # Windows cold imports/antivirus scanning can exceed 1.2s.
                # Poll readiness, not a fixed count whose budget varies with
                # the transport probe cost. Warm calls never take this path.
                startup_deadline = time.monotonic() + 10.0
                while time.monotonic() < startup_deadline:
                    if ipc.is_daemon_running():
                        break
                    exit_code = proc.poll()
                    if exit_code is not None:
                        raise RuntimeError(f"DAEMON_START_EXITED: fmu daemon exited with code {exit_code} before readiness"
                                           + _boot_diagnostic(boot_log))
                    time.sleep(0.025)
                else:
                    raise TimeoutError("DAEMON_START_TIMEOUT: fmu daemon did not become ready"
                                       + _boot_diagnostic(boot_log))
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

    extra_wait_s = _estimate_request_wait_s(req)
    timeout_budget_s = min(180.0, max(45.0, 25.0 + extra_wait_s))
    abort_fn = None if is_control else (lambda: is_user_stopped() and not is_standalone_stop_control_request(req))
    try:
        resp = ipc.request(req, timeout=timeout_budget_s, abort_check=abort_fn)
        if resp.get("aborted"):
            return USER_STOPPED_ERROR
        return str(resp.get("text") or "")
    except RuntimeNotConnectedError:
        from fmu.cua_runtime import FasterMacUseRuntime

        rt = FasterMacUseRuntime()
        rt._is_mcp_stdio = False
        try:
            return rt.execute(req)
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


def serve_mcp(bin_path: Path | None = None) -> None:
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
        mid = msg.get("id")
        method = msg.get("method")
        if method == "initialize":
            from fmu import ATTRIBUTION, __version__

            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "faster-mac-use", "title": ATTRIBUTION, "version": __version__},
                },
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "tools/list":
            from fmu.cua_runtime import MCP_TOOL_SCHEMA

            resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [MCP_TOOL_SCHEMA]}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "ping":
            resp = {"jsonrpc": "2.0", "id": mid, "result": {}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
        elif method == "tools/call":
            params = msg.get("params", {})
            args = params.get("arguments", {})
            try:
                text = execute_traced(args, lambda r: execute_via_daemon(r, entry))
                is_err = any(line.startswith(("Error:", "! errors:")) for line in text.splitlines())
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
  fmu '<json>'            Execute a web, native desktop, REPL, or parallel CUA request
  '<json>' | fmu          Read JSON from stdin (recommended in Windows PowerShell)
  fmu mcp                 Run as an MCP stdio server
  fmu setup [flags]       Install the bundled browser-routing skill & Antigravity plugin (--antigravity|--claude|--codex|--cursor|--skill-only|--all)
  fmu --status            Show macOS menu bar & agent working/stopped status
  fmu --highlight         Flash neon highlight border around active target window on screen
  fmu --stop              Immediately stop active fmu agent work (same as menu bar Stop)
  fmu --resume            Clear user stop latch and resume fmu (same as menu bar Resume)
  fmu --live-view on|off  Show or permanently hide the floating Live View monitor (saved in ~/.fmu/prefs.json)
  fmu --perf [days]       Summarize recent fmu performance & error logs (~/.fmu/logs)
  fmu --perf --clear      Remove all recorded fmu session/perf logs (~/.fmu/logs/perf-*.jsonl)
  fmu replay <trace.jsonl> [-o out.html|out.svg]
                          Render an FMU_TRACE=<file> (or perf log) run as an HTML/animated-SVG replay
                          with @uid bounds, +/~/- diff counts, and per-step ms HUD
  fmu --reset             Reset warm browser & native desktop daemon state
  fmu --shutdown          Stop background runtime daemon
  fmu --daemon [sock]     Run the warm runtime socket daemon
  fmu --version           Show version
  fmu --help              Show this help message
"""


def main(bin_path: Path | None = None) -> None:
    _ensure_utf8_stdio()
    if len(sys.argv) >= 2 and sys.argv[1] in ("-h", "--help", "help"):
        sys.stdout.write(USAGE_TEXT)
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("-v", "--version", "version"):
        from fmu import ATTRIBUTION, __version__

        sys.stdout.write(f"faster-mac-use {__version__}\n{ATTRIBUTION}\nLicense: AGPL-3.0-only with Section 7 attribution terms (ATTRIBUTION.md)\n")
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--status", "status", "--menubar"):
        from fmu.stop_control import get_menubar_status

        print(get_menubar_status())
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--highlight", "highlight"):
        from fmu.stop_control import highlight_target_window

        print(highlight_target_window())
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--stop", "stop"):
        from fmu.stop_control import engage_user_stop

        print(engage_user_stop())
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--resume", "resume"):
        from fmu.stop_control import clear_user_stop

        print(clear_user_stop())
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--live-view", "live-view"):
        if len(sys.argv) == 3 and sys.argv[2] in ("on", "off"):
            from fmu.platform import get_platform_backend

            print(get_platform_backend().desktop.execute({"liveView": sys.argv[2] == "on"}))
            return
        if len(sys.argv) < 3:
            sys.stderr.write("Error: --live-view requires a value: expected 'on' or 'off'.\nUsage: fmu --live-view on|off\n")
        else:
            bad_val = " ".join(sys.argv[2:])
            sys.stderr.write(
                f"Error: Invalid --live-view value {bad_val!r}: expected 'on' or 'off'.\nUsage: fmu --live-view on|off\n"
            )
        sys.exit(2)
    if len(sys.argv) >= 2 and sys.argv[1] in ("--clear-logs", "clear-logs"):
        from fmu.telemetry import clear_perf_logs, get_log_dir

        removed = clear_perf_logs()
        sys.stdout.write(f'# fmu-perf cleared={removed} logs="{get_log_dir()}"\n')
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--perf", "--stats", "perf", "stats"):
        from fmu.telemetry import build_perf_report, clear_perf_logs, get_log_dir

        if "--clear" in sys.argv[2:] or "clear" in sys.argv[2:]:
            removed = clear_perf_logs()
            sys.stdout.write(f'# fmu-perf cleared={removed} logs="{get_log_dir()}"\n')
            return
        days = 7
        fmt = "json" if "--json" in sys.argv[2:] else "markdown"
        for arg in sys.argv[2:]:
            if arg.isdigit():
                days = max(1, int(arg))
        sys.stdout.write(build_perf_report(days=days, fmt=fmt) + "\n")
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("replay", "--replay", "trace-html"):
        args = sys.argv[2:]
        if any(a in ("-h", "--help", "help") for a in args):
            sys.stdout.write(
                "Usage: fmu replay <trace.jsonl> [-o out.html|out.svg]\n"
                "  Render an FMU_TRACE=<file> (or perf log) run as an HTML/animated-SVG replay\n"
                "  with @uid bounds, +/~/- diff counts, and per-step ms HUD.\n"
            )
            return
        from fmu.replay import render_trace

        out_path = None
        if "-o" in args:
            i = args.index("-o")
            out_path = args[i + 1] if i + 1 < len(args) else None
            args = args[:i] + args[i + 2 :]
        if len(args) != 1 or (("-o" in sys.argv[2:]) and not out_path):
            sys.stderr.write("Usage: fmu replay <trace.jsonl> [-o out.html|out.svg]\n")
            sys.exit(2)
        try:
            dest = render_trace(args[0], out_path)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"Error: {exc}\n")
            sys.exit(1)
        sys.stdout.write(f'# fmu-replay out="{dest}"\n')
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("setup", "install-skill", "--install-skill"):
        from fmu.setup_cmd import run_setup

        sys.exit(run_setup(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] in ("mcp", "--mcp"):
        serve_mcp(bin_path)
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--daemon", "daemon"):
        from fmu.cua_runtime import serve_runtime_daemon

        sock = sys.argv[2] if len(sys.argv) >= 3 else None
        serve_runtime_daemon(sock)
        return
    if len(sys.argv) >= 2 and sys.argv[1] in ("--reset", "reset"):
        from fmu.stop_control import clear_user_stop

        clear_user_stop()
        req: dict[str, object] = {"reset": True, "resume": True}
    elif len(sys.argv) >= 2 and sys.argv[1] in ("--shutdown", "shutdown"):
        req = {"shutdown_daemon": True}
    elif len(sys.argv) >= 2:
        try:
            req = json.loads(sys.argv[1])
        except ValueError as exc:
            sys.stderr.write(f"Error: Invalid JSON argument: {exc}\n{USAGE_TEXT}")
            sys.exit(2)
    elif not sys.stdin.isatty():
        raw_stdin = sys.stdin.read().strip()
        if not raw_stdin:
            sys.stderr.write(USAGE_TEXT)
            sys.exit(2)
        try:
            req = json.loads(raw_stdin)
        except ValueError as exc:
            sys.stderr.write(f"Error: Invalid JSON on stdin: {exc}\n{USAGE_TEXT}")
            sys.exit(2)
    else:
        sys.stderr.write(USAGE_TEXT)
        sys.exit(2)

    if not isinstance(req, dict):
        sys.stderr.write("Error: Request payload must be a JSON object.\n")
        sys.exit(2)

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
        return

    entry = bin_path if (bin_path and bin_path.is_file()) else Path(__file__).resolve()
    print(execute_traced(req, lambda r: execute_via_daemon(r, entry)))


if __name__ == "__main__":
    main()

