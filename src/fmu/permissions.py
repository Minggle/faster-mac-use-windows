# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Unified 10-state no-prompt permission protocol, host attribution, and bounded refresh."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import select
import subprocess
import sys
import time
from typing import Any, Callable, Mapping

PERMISSION_STATES: tuple[str, ...] = (
    "not_needed",
    "ready",
    "needs_action",
    "requested_pending",
    "denied",
    "restart_required",
    "host_mismatch",
    "unknown",
    "blocked_os_auth",
    "unsupported",
)

TASK_CHOICES: tuple[str, ...] = ("all", "site", "web", "chrome", "native", "capture")
ONBOARD_TASK_IDS: tuple[str, ...] = ("site", "web", "chrome", "native", "capture")

AX_SETTINGS_HINT = (
    "System Settings > Privacy & Security > Accessibility "
    "(or System & App Protection Overrides if macOS routes there)"
)
CAPTURE_SETTINGS_HINT = (
    "System Settings > Privacy & Security > Screen & System Audio Recording"
)
CAPTURE_RECONFIRM_NOTE = (
    "macOS 15+ may periodically ask you to reconfirm Screen Recording access (roughly monthly)."
)
CAPTURE_RESTART_NOTE = (
    "If status stays not granted after allowing access, restart the host app or run fmu --reset, then recheck."
)
APPLE_EVENTS_NOTE = (
    "FMU does not use Apple Events and never requests Automation permission."
)

SCOPE_GUARANTEES: tuple[dict[str, str], ...] = (
    {
        "id": "no_apple_events",
        "title": "No Apple Events / Automation",
        "detail": APPLE_EVENTS_NOTE,
        "state": "not_needed",
    },
    {
        "id": "zero_tcc_web_chrome",
        "title": "0 macOS TCC grants for Web & Chrome",
        "detail": "Public web (--headless) and logged-in Chrome (--chrome) never require Accessibility or Screen Recording.",
        "state": "not_needed",
    },
    {
        "id": "optional_screen_recording",
        "title": "Screen Recording is strictly optional",
        "detail": "Only needed for window screenshots, blind-spot Vision OCR, and Live View. Declining falls back gracefully to partial @ax-text.",
        "state": "not_needed",
    },
    {
        "id": "no_automated_consent",
        "title": "No background prompts, no automated consent",
        "detail": "Read-only diagnostics never show system dialogs. Each permission request runs once only on an explicit click or --fix command.",
        "state": "ready",
    },
)

TASK_CARDS: tuple[dict[str, Any], ...] = (
    {
        "id": "site",
        "number": 1,
        "title": "Zero-Tab Site CLIs",
        "badge": "0 permissions · 0 browser",
        "tcc_required": [],
        "eta": "~10s",
        "value": "Site2CLI includes 16 sites. Read Hacker News, GitHub, Wikipedia or arXiv without opening a tab.",
        "first_win": "fmu site install --pack starter",
        "required_permissions": [],
    },
    {
        "id": "web",
        "number": 2,
        "title": "Public Web / Local Dev",
        "badge": "0 macOS permissions",
        "tcc_required": [],
        "eta": "~15s",
        "value": "Background headless browser with 0 focus steal and 0 px cursor drift.",
        "first_win": "fmu open https://example.com --headless",
        "required_permissions": ["runtime", "headless_chromium"],
    },
    {
        "id": "chrome",
        "number": 3,
        "title": "Logged-in Chrome Extension",
        "badge": "0 macOS TCC",
        "tcc_required": [],
        "eta": "~45s",
        "value": "Reuse signed-in sessions inside background \"Agent\" tab groups without remote-debugging modals.",
        "first_win": "fmu extension install",
        "required_permissions": ["runtime", "chrome_mv3"],
    },
    {
        "id": "native",
        "number": 4,
        "title": "Native macOS Apps",
        "badge": "Accessibility",
        "tcc_required": ["accessibility"],
        "eta": "~1 min",
        "value": "Drive macOS app controls via Swift fmu-ax in the background without moving your cursor.",
        "first_win": "fmu doctor --task native --fix --only ax",
        "required_permissions": ["swift_ax", "accessibility"],
    },
    {
        "id": "capture",
        "number": 5,
        "title": "Window Screenshots / Blind-spot OCR / Live View",
        "badge": "Screen Recording · optional",
        "tcc_required": ["screen_capture"],
        "eta": "~1 min",
        "value": "Apple Silicon Vision OCR and Live View pixels. Declining keeps standard AX and partial @ax-text fallback.",
        "first_win": "fmu doctor --task capture --fix --only capture",
        "required_permissions": ["swift_ax", "screen_capture"],
    },
)


DEFAULT_REFRESH_INTERVALS: tuple[float, ...] = (
    1.0,
    1.0,
    2.0,
    2.0,
    2.0,
    3.0,
    3.0,
    4.0,
    4.0,
    4.0,
    4.0,
)
MAX_REFRESH_SECONDS = 30.0
MAX_REFRESH_PROBES = 15

_TERM_PROGRAM_MAP: dict[str, str] = {
    "Apple_Terminal": "Terminal",
    "iTerm.app": "iTerm2",
    "vscode": "VS Code",
    "WarpTerminal": "Warp",
    "ghostty": "Ghostty",
    "WezTerm": "WezTerm",
    "Alacritty": "Alacritty",
    "kitty": "kitty",
}

_KNOWN_APP_NAMES: tuple[tuple[str, str], ...] = (
    ("antigravity", "Antigravity"),
    ("cursor", "Cursor"),
    ("orca", "Orca"),
    ("claude", "Claude Desktop"),
    ("iterm2", "iTerm2"),
    ("iterm", "iTerm2"),
    ("terminal", "Terminal"),
    ("visual studio code", "VS Code"),
    ("code helper", "VS Code"),
    ("electron", "Electron"),
    ("warp", "Warp"),
    ("ghostty", "Ghostty"),
    ("wezterm", "WezTerm"),
    ("alacritty", "Alacritty"),
    ("kitty", "kitty"),
    ("codex", "Codex"),
    ("zed", "Zed"),
)

_GENERIC_PARENTS = frozenset(
    {
        "",
        "launchd",
        "init",
        "systemd",
        "sh",
        "zsh",
        "bash",
        "fish",
        "dash",
        "login",
        "python",
        "python3",
        "fmu",
        "fmu-ax",
        "launchctl",
        "tmux",
        "screen",
        "env",
        "uv",
        "uvx",
    }
)


def _normalize_host_name(name: str | None) -> str:
    raw = (name or "").strip()
    if not raw:
        return ""
    if raw.endswith(".app"):
        raw = raw[:-4]
    low = raw.lower()
    for needle, canonical in _KNOWN_APP_NAMES:
        if needle == low or needle in low:
            return canonical
    return raw


def _read_process_ancestry(pid: int, *, max_depth: int = 8) -> list[str]:
    """Read-only process ancestry lookup via /bin/ps (no TCC prompts)."""
    if sys.platform != "darwin" or pid <= 1:
        return []
    names: list[str] = []
    cur = pid
    seen: set[int] = set()
    for _ in range(max_depth):
        if cur <= 1 or cur in seen:
            break
        seen.add(cur)
        try:
            res = subprocess.run(
                ["/bin/ps", "-o", "ppid=,comm=", "-p", str(cur)],
                capture_output=True,
                text=True,
                timeout=0.5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            break
        line = res.stdout.strip()
        if not line:
            break
        parts = line.split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            break
        ppid = int(parts[0])
        comm = parts[1].strip()
        app_match = _extract_app_name(comm)
        if app_match:
            names.append(app_match)
        else:
            names.append(Path(comm).name)
        cur = ppid
    return names


def _extract_app_name(path_str: str) -> str | None:
    for part in Path(path_str).parts:
        if part.endswith(".app"):
            return _normalize_host_name(part[:-4])
    return None


def _pick_host_from_ancestry(ancestry: list[str]) -> str | None:
    for entry in ancestry:
        norm = _normalize_host_name(entry)
        if norm.lower() not in _GENERIC_PARENTS:
            return norm
    return None


def detect_caller_host(
    *,
    env: Mapping[str, str] | None = None,
    ancestry_fn: Callable[[int], list[str]] | None = None,
) -> str:
    """Identify the calling terminal/IDE host without prompting macOS."""
    src = os.environ if env is None else env
    if src.get("FMU_CALLER_HOST"):
        return _normalize_host_name(src["FMU_CALLER_HOST"])
    if src.get("ORCA_SESSION_ID") or src.get("ORCA_WORKSPACE"):
        return "Orca"
    if src.get("CURSOR_TRACE_ID") or src.get("CURSOR_CLI"):
        return "Cursor"
    if any(k.startswith("ANTIGRAVITY_") for k in src):
        return "Antigravity"
    if src.get("CLAUDECODE") or src.get("CLAUDE_CODE_ENTRYPOINT"):
        return "Claude Code"
    term_prog = src.get("TERM_PROGRAM", "").strip()
    if term_prog:
        if term_prog in _TERM_PROGRAM_MAP:
            return _TERM_PROGRAM_MAP[term_prog]
        return _normalize_host_name(term_prog)
    lc_term = src.get("LC_TERMINAL", "").strip()
    if lc_term:
        return _normalize_host_name(lc_term)
    if ancestry_fn is not None:
        picked = _pick_host_from_ancestry(ancestry_fn(os.getpid()))
        if picked:
            return picked
    return "Terminal / Shell"


def detect_fmu_ax_parent(
    ax_pid: int | None,
    *,
    env: Mapping[str, str] | None = None,
    ancestry_fn: Callable[[int], list[str]] | None = None,
) -> str | None:
    """Best-effort read-only lookup of the host app that launched fmu-ax."""
    src = os.environ if env is None else env
    if src.get("FMU_AX_PARENT_HOST"):
        return _normalize_host_name(src["FMU_AX_PARENT_HOST"])
    if ax_pid is None or ax_pid <= 1:
        return None
    lookup = _read_process_ancestry if ancestry_fn is None else ancestry_fn
    ancestry = lookup(ax_pid)
    # Skip self (index 0 is fmu-ax itself when returned by ps).
    return _pick_host_from_ancestry(ancestry[1:] if len(ancestry) > 1 else ancestry)


def hosts_mismatch(caller_host: str | None, fmu_ax_parent: str | None) -> bool:
    """Return True when caller and fmu-ax parent are distinct concrete host apps."""
    left = _normalize_host_name(caller_host)
    right = _normalize_host_name(fmu_ax_parent)
    if not left or not right:
        return False
    if left.lower() in _GENERIC_PARENTS or right.lower() in _GENERIC_PARENTS:
        return False
    if left.lower() == "terminal / shell" or right.lower() == "terminal / shell":
        return False
    return left.lower() != right.lower()


def build_host_mismatch_detail(
    permission_label: str,
    caller_host: str,
    fmu_ax_parent: str,
    settings_hint: str,
) -> str:
    return (
        f"Host mismatch: current caller is {caller_host}, while running fmu-ax was launched by {fmu_ax_parent}. "
        f"macOS grants {permission_label} per responsible host app. Check {settings_hint}, "
        "verify the app macOS identifies and allow it only if trusted, then restart the host or run fmu --reset."
    )


def build_ax_requested_detail() -> str:
    return (
        "Requested via fmu-ax (async; macOS may not show a dialog). "
        f"Check {AX_SETTINGS_HINT}, verify the app macOS identifies "
        "(possibly your terminal or IDE) and allow it only if trusted, "
        "restart it if needed, then run fmu doctor."
    )


def build_capture_requested_detail(*, after_wait: bool = False) -> str:
    prefix = (
        "Still not granted after Screen Recording request."
        if after_wait
        else "Requested via fmu-ax (async; macOS may not show a dialog)."
    )
    return (
        f"{prefix} Check {CAPTURE_SETTINGS_HINT}, verify the app macOS identifies "
        "(possibly your terminal, IDE, or fmu-ax) and allow it only if trusted. "
        f"{CAPTURE_RESTART_NOTE} {CAPTURE_RECONFIRM_NOTE}"
    )


def build_permission_entry(
    *,
    state: str,
    ok: bool,
    detail: str,
    next_action: str = "",
    optional: bool = False,
    settings_path: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if state not in PERMISSION_STATES:
        raise ValueError(f"Unknown permission state: {state!r}")
    entry: dict[str, Any] = {
        "state": state,
        "ok": ok,
        "optional": optional,
        "detail": detail,
        "next_action": next_action,
    }
    if settings_path:
        entry["settings_path"] = settings_path
    if extra:
        entry.update(extra)
    return entry


@dataclass(frozen=True)
class RefreshResult:
    ready: bool
    probes: int
    elapsed_s: float
    timed_out: bool
    user_action: str = ""  # "", "skip", "quit"


def _poll_tty_key(wait_s: float, *, stream: Any = None) -> str:
    """Wait up to wait_s seconds, returning a pressed key ('r'/'s'/'q') on interactive TTY."""
    in_stream = sys.stdin if stream is None else stream
    try:
        if not in_stream.isatty():
            return ""
        fd = in_stream.fileno()
    except (AttributeError, OSError, ValueError):
        return ""
    ready, _, _ = select.select([fd], [], [], max(0.0, wait_s))
    if not ready:
        return ""
    try:
        line = in_stream.readline()
    except OSError:
        return ""
    ch = line.strip().lower()[:1]
    return ch if ch in ("r", "s", "q") else ""


def bounded_refresh(
    probe_fn: Callable[[], bool],
    *,
    max_seconds: float = MAX_REFRESH_SECONDS,
    max_probes: int = MAX_REFRESH_PROBES,
    intervals: tuple[float, ...] = DEFAULT_REFRESH_INTERVALS,
    clock: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    interactive_tty: bool = False,
    key_reader: Callable[[float], str] | None = None,
) -> RefreshResult:
    """Bounded backoff refresh (<=30s, <=15 probes) with zero background busy-looping."""
    start = clock()
    probes = 0
    idx = 0

    while probes < max_probes:
        probes += 1
        if probe_fn():
            return RefreshResult(
                ready=True,
                probes=probes,
                elapsed_s=max(0.0, clock() - start),
                timed_out=False,
            )
        elapsed = max(0.0, clock() - start)
        if elapsed >= max_seconds or probes >= max_probes:
            return RefreshResult(
                ready=False,
                probes=probes,
                elapsed_s=elapsed,
                timed_out=True,
            )
        step = intervals[min(idx, len(intervals) - 1)] if intervals else 2.0
        idx += 1
        wait_s = min(step, max(0.0, max_seconds - elapsed))
        if interactive_tty:
            reader = _poll_tty_key if key_reader is None else key_reader
            key = reader(wait_s)
            if key == "s":
                return RefreshResult(
                    ready=False,
                    probes=probes,
                    elapsed_s=max(0.0, clock() - start),
                    timed_out=False,
                    user_action="skip",
                )
            if key == "q":
                return RefreshResult(
                    ready=False,
                    probes=probes,
                    elapsed_s=max(0.0, clock() - start),
                    timed_out=False,
                    user_action="quit",
                )
            if key == "r":
                continue
        else:
            sleep_fn(wait_s)

    return RefreshResult(
        ready=False,
        probes=probes,
        elapsed_s=max(0.0, clock() - start),
        timed_out=True,
    )
