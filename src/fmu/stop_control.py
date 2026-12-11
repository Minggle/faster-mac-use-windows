# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Cross-platform user stop-latch and status notification controls for Faster Mac Use."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

from fmu.platform import get_platform_backend

USER_STOPPED_ERROR = (
    "Error: [USER_STOPPED] User stopped fmu. "
    "Do NOT retry or call fmu again; stop immediately and report to the user. "
    "(Use the fmu Resume control or run 'fmu --resume' to re-enable.)"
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
    explicit = os.environ.get("FMU_STOP_FILE", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    fmu_home = os.environ.get("FMU_HOME", "").strip()
    if fmu_home:
        return Path(fmu_home).expanduser() / "stop.json"
    return get_platform_backend().status_notifier.default_stop_file()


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
    """Publish real-time working/idle status & live window preview to the active platform notifier."""
    notifier = get_platform_backend().status_notifier
    if not notifier.available():
        return
    detail: dict[str, Any] = {
        "surface": surface,
        "target": target,
        "op": op,
        "agent": agent,
        "stepCount": step_count,
        "sync": sync,
    }
    if cursor_x is not None:
        detail["cursorX"] = cursor_x
    if cursor_y is not None:
        detail["cursorY"] = cursor_y
    if cursor_label:
        detail["cursorLabel"] = cursor_label
    if win_w is not None:
        detail["winW"] = win_w
    if win_h is not None:
        detail["winH"] = win_h
    if preview_path:
        detail["previewPath"] = preview_path
    if preview_nodes:
        detail["previewNodes"] = preview_nodes
    if is_headless is not None:
        detail["isHeadless"] = is_headless
    notifier.notify_status(state, detail)


def highlight_target_window(socket_path: str | None = None) -> str:
    res = get_platform_backend().status_notifier.status_action(
        {"highlightWindow": True},
        socket_path=socket_path,
    )
    if res is not None:
        return res
    return '# fmu-menubar state="idle" title="fmu Idle" stopped=false highlight=false'


def engage_user_stop(
    reason: str = "User stopped fmu",
    socket_path: str | None = None,
) -> str:
    stop_file = get_stop_file()
    file_err: OSError | None = None
    try:
        stop_file.parent.mkdir(parents=True, exist_ok=True)
        stop_file.write_text(
            json.dumps({"stopped": True, "ts": time.time(), "reason": reason}) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        file_err = exc
    res = get_platform_backend().status_notifier.status_action(
        {"stop": True},
        socket_path=socket_path,
    )
    if res is not None:
        return res
    if file_err is not None:
        raise RuntimeError(f"Failed to engage stop: file error ({file_err}); RPC unavailable") from file_err
    return '# fmu-menubar state="stopped" title="fmu Stopped · Resume" stopped=true'


def clear_user_stop(socket_path: str | None = None) -> str:
    file_err: OSError | None = None
    try:
        get_stop_file().unlink(missing_ok=True)
    except OSError as exc:
        file_err = exc
    res = get_platform_backend().status_notifier.status_action(
        {"resume": True},
        socket_path=socket_path,
    )
    if res is not None:
        return res
    if file_err is not None:
        raise RuntimeError(f"Failed to clear stop: file error ({file_err}); RPC unavailable") from file_err
    return '# fmu-menubar state="idle" title="fmu Idle" stopped=false'


def get_menubar_status(socket_path: str | None = None) -> str:
    res = get_platform_backend().status_notifier.status_action(
        {"statusBar": True},
        socket_path=socket_path,
    )
    if res is not None:
        return res
    stopped = is_user_stopped()
    state = "stopped" if stopped else "idle"
    title = "fmu Stopped · Resume" if stopped else "fmu Idle"
    return f'# fmu-menubar state="{state}" title="{title}" stopped={str(stopped).lower()}'
