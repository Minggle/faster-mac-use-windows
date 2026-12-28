# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Install the Chrome bridge, inspect task-scoped permissions, and run onboarding."""

from __future__ import annotations

import argparse
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.parse import urlsplit

from fmu import __version__
from fmu.cli import DEFAULT_RUNTIME_SOCK, execute_via_daemon
from fmu.site_browser import autofill_installed
from fmu.permissions import (
    APPLE_EVENTS_NOTE,
    AX_SETTINGS_HINT,
    CAPTURE_RECONFIRM_NOTE,
    CAPTURE_RESTART_NOTE,
    CAPTURE_SETTINGS_HINT,
    ONBOARD_TASK_IDS,
    SCOPE_GUARANTEES,
    TASK_CARDS,
    TASK_CHOICES,
    bounded_refresh,
    build_ax_requested_detail,
    build_capture_requested_detail,
    build_host_mismatch_detail,
    build_permission_entry,
    detect_caller_host,
    detect_fmu_ax_parent,
    hosts_mismatch,
)


STAR_HINT_LINE = (
    "★ First verified bench: 0 tabs, 0 cookies. If fmu saved you time, star it: "
    "https://github.com/lifan-builds/faster-mac-use"
)
_STAR_HINT_SUPPRESS_ENVS = (
    "CI",
    "GITHUB_ACTIONS",
    "BUILDKITE",
    "JENKINS_URL",
    "FMU_NO_STAR_HINT",
)
_AX_SETTINGS_HINT = AX_SETTINGS_HINT
CWS_EXTENSION_URL = ""  # Set to the public listing once published.


def maybe_print_star_hint(
    home: Path | None = None,
    *,
    is_json: bool = False,
    dry_run: bool = False,
) -> bool:
    """Print a once-per-machine GitHub star hint to stderr, only on interactive human TTY runs.

    Called solely after the first verified `fmu bench`; stdout stays untouched.
    """
    if is_json or dry_run:
        return False
    if any(
        os.environ.get(k, "").strip() not in ("", "0", "false", "False")
        for k in _STAR_HINT_SUPPRESS_ENVS
    ):
        return False
    try:
        if not (sys.stdout.isatty() and sys.stdin.isatty()):
            return False
    except (OSError, ValueError):
        return False
    base = (home or Path.home()) / ".fmu"
    marker = base / ".star_hint_shown"
    if marker.exists():
        return False
    try:
        base.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{__version__}\n", encoding="utf-8")
    except OSError:
        return False
    print(STAR_HINT_LINE, file=sys.stderr)
    return True


def copy_extension(home: Path, *, dry_run: bool = False) -> Path:
    dest = home / ".fmu" / "extension"
    if not dry_run:
        source = Path(__file__).resolve().parent / "extension"
        if not source.is_dir():
            source = source.parents[2] / "extension"
        shutil.copytree(
            source,
            dest,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", ".*"),
        )
    return dest


def _bridge(entry: Path) -> dict:
    raw = execute_via_daemon({"bridgeStatus": True, "format": "json"}, entry)
    if raw.startswith("# fmu-web bridge"):
        raise RuntimeError("Older runtime detected. Run fmu --shutdown and retry.")
    if raw.startswith("Error:"):
        raise RuntimeError(raw)
    return json.loads(raw)


def _bridge_label(status: dict) -> str:
    client = next((c for c in status["clients"] if c["isDefault"]), {})
    profile = client.get("profileLabel") or client.get("profileId", "")[:8]
    version = client.get("version", "unknown")
    return f"Connected to Chrome {profile} on {status['wsUrl']} (extension {version})"


def _install(entry: Path, *, dry_run: bool = False) -> int:
    url = os.environ.get("FMU_CWS_EXTENSION_URL", CWS_EXTENSION_URL).strip()
    if url:
        listing = urlsplit(url)
        if (
            listing.scheme != "https"
            or listing.netloc != "chromewebstore.google.com"
            or not listing.path.startswith("/detail/")
            or listing.path.rstrip("/") == "/detail"
        ):
            raise ValueError("FMU_CWS_EXTENSION_URL must be a Chrome Web Store listing URL")
        print(f"Choose Add to Chrome at {url}", flush=True)
    else:
        dest = copy_extension(Path.home(), dry_run=dry_run)
        print(
            f"Enable Developer mode in Chrome, then choose Load unpacked and select {dest}",
            flush=True,
        )
    if dry_run:
        return 0
    subprocess.run(["open", "-a", "Google Chrome", url or "chrome://extensions"], check=True)
    if not url:
        subprocess.run(["open", "-R", str(dest)], check=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = _bridge(entry)
        if status["connected"]:
            print(_bridge_label(status))
            return 0
        time.sleep(0.5)
    print(
        "No connection after 30 seconds. Finish loading the extension and run fmu doctor.",
        file=sys.stderr,
    )
    return 1


def _resolve_fmu_ax_path_readonly() -> str:
    """Best-effort read-only lookup of existing fmu-ax binary without compiling."""
    pkg_dir = Path(__file__).resolve().parent
    candidates = [
        pkg_dir.parents[1] / "bin" / "fmu-ax",
        pkg_dir.parent / "fmu-ax",
        Path(os.environ.get("FMU_HOME", str(Path.home() / ".fmu"))).expanduser()
        / "bin"
        / "fmu-ax",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    which = shutil.which("fmu-ax")
    return which or str(candidates[0])


def site2cli_status() -> dict[str, Any]:
    """Read-only Site2CLI readiness: installed adapters, bundled starter pack and curl_cffi."""
    from fmu.site_registry import bundled_index, load_index

    custom = os.environ.get("FMU_SITES_DIR", "").strip()
    fmu_home = Path(os.environ.get("FMU_HOME", "").strip() or Path.home() / ".fmu").expanduser()
    sites = Path(custom).expanduser() if custom else fmu_home / "sites"
    installed = sum(1 for p in sites.iterdir() if p.suffix in (".yaml", ".yml", ".json")) if sites.is_dir() else 0
    entries, packs, _ = load_index(bundled_index())
    return {
        "installed": installed,
        "bundled": len(entries),
        "starter_pack": len(packs["starter"]),
        "curl_cffi": find_spec("curl_cffi") is not None,
        "sites_dir": str(sites),
    }


def collect_doctor_report(
    entry: Path,
    *,
    task: str = "all",
    fix: bool = False,
    only: str | None = None,
    wait: bool = False,
    home: Path | None = None,
    clock: Callable[[], float] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    key_reader: Callable[[float], str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Run task-scoped read-only diagnostics (and optional explicit single-shot fix).

    Invariants:
      - Never prompts macOS TCC unless ``fix=True`` for the explicit target.
      - ``task="web"`` and ``task="chrome"`` never start ``fmu-ax``.
      - ``task="native"``, ``task="capture"``, and ``task="chrome"`` never launch Playwright.
      - Apple Events is always ``not_needed``.
    """
    from fmu.captcha_vision import vision_available
    from fmu.cdp_relay import resolve_opencli_command
    from fmu.mac_engine import (
        DEFAULT_SOCK,
        get_menubar_status,
        parse_menubar_ax_trusted,
        parse_menubar_pid,
        parse_menubar_screen_capture,
        request_accessibility_permission,
        request_screen_capture_permission,
    )
    from fmu.update import _detect_installed_setup_targets

    if task not in TASK_CHOICES:
        raise ValueError(f"Unsupported task: {task!r}")

    resolved_home = home or Path.home()
    checks: dict[str, dict[str, Any]] = {}
    permissions: dict[str, dict[str, Any]] = {}
    refresh_meta: dict[str, Any] | None = None

    def check(name: str, ok: bool, detail: str) -> None:
        checks[name] = {"ok": ok, "detail": detail}

    check_native = task in ("all", "native", "capture")
    check_capture = task in ("all", "capture")
    check_runtime = task in ("all", "web", "chrome")
    check_chrome = task in ("all", "chrome")
    check_headless = task in ("all", "web")

    fix_target: str | None = None
    if fix:
        if only in ("ax", "capture"):
            fix_target = only
        elif task == "capture":
            fix_target = "capture"
        else:
            fix_target = "ax"

    caller_host = detect_caller_host()
    fmu_ax_parent: str | None = None
    fmu_ax_path = _resolve_fmu_ax_path_readonly()

    # Apple Events is permanently out of scope.
    permissions["apple_events"] = build_permission_entry(
        state="not_needed",
        ok=True,
        optional=True,
        detail=APPLE_EVENTS_NOTE,
    )

    if not check_native:
        permissions["accessibility"] = build_permission_entry(
            state="not_needed",
            ok=True,
            optional=True,
            detail=f"Not needed for --task {task} (0 macOS TCC grants required).",
            settings_path=AX_SETTINGS_HINT,
        )
        permissions["screen_capture"] = build_permission_entry(
            state="not_needed",
            ok=True,
            optional=True,
            detail=f"Not needed for --task {task} (0 macOS TCC grants required).",
            settings_path=CAPTURE_SETTINGS_HINT,
        )
    elif sys.platform != "darwin":
        check("Swift AX", False, f"macOS only ({sys.platform})")
        check("Accessibility", False, f"macOS only ({sys.platform})")
        permissions["accessibility"] = build_permission_entry(
            state="unsupported",
            ok=False,
            detail=f"macOS only ({sys.platform})",
            settings_path=AX_SETTINGS_HINT,
        )
        if check_capture:
            check("Screen Recording", False, f"macOS only ({sys.platform})")
            permissions["screen_capture"] = build_permission_entry(
                state="unsupported",
                ok=False,
                optional=True,
                detail=f"macOS only ({sys.platform})",
                settings_path=CAPTURE_SETTINGS_HINT,
            )
        else:
            permissions["screen_capture"] = build_permission_entry(
                state="not_needed",
                ok=True,
                optional=True,
                detail="Optional; only needed for window screenshots, blind-spot OCR, and Live View.",
                settings_path=CAPTURE_SETTINGS_HINT,
            )
    else:
        start = time.monotonic()
        ax_line = get_menubar_status()
        ax_elapsed_ms = (time.monotonic() - start) * 1000
        trusted = parse_menubar_ax_trusted(ax_line)
        screen_cap = parse_menubar_screen_capture(ax_line)
        ax_pid = parse_menubar_pid(ax_line)
        fmu_ax_parent = detect_fmu_ax_parent(ax_pid)
        mismatch = hosts_mismatch(caller_host, fmu_ax_parent)

        ax_available = trusted is not None
        check(
            "Swift AX",
            ax_available,
            f"{DEFAULT_SOCK} · {ax_elapsed_ms:.1f} ms"
            if ax_available
            else f"{DEFAULT_SOCK} unavailable (run xcode-select --install if swiftc is missing)",
        )

        # --- Accessibility ---
        if trusted is None:
            detail = "Unavailable until Swift AX helper reports trust status (install Xcode Command Line Tools if needed)"
            check("Accessibility", False, detail)
            permissions["accessibility"] = build_permission_entry(
                state="unknown",
                ok=False,
                detail=detail,
                next_action="Install Xcode Command Line Tools or restart fmu-ax, then run fmu doctor.",
                settings_path=AX_SETTINGS_HINT,
            )
        elif trusted:
            check("Accessibility", True, "granted")
            permissions["accessibility"] = build_permission_entry(
                state="ready",
                ok=True,
                detail="granted",
                settings_path=AX_SETTINGS_HINT,
            )
        elif fix_target != "ax":
            if mismatch and fmu_ax_parent:
                detail = build_host_mismatch_detail(
                    "Accessibility", caller_host, fmu_ax_parent, AX_SETTINGS_HINT
                )
                check("Accessibility", False, detail)
                permissions["accessibility"] = build_permission_entry(
                    state="host_mismatch",
                    ok=False,
                    detail=detail,
                    next_action="Verify the current host app in System Settings, allow only if trusted, then restart the host or run fmu --reset.",
                    settings_path=AX_SETTINGS_HINT,
                    extra={
                        "caller_host": caller_host,
                        "fmu_ax_parent": fmu_ax_parent,
                    },
                )
            else:
                detail = "Not granted (run fmu doctor --fix to request macOS Accessibility access)"
                check("Accessibility", False, detail)
                permissions["accessibility"] = build_permission_entry(
                    state="needs_action",
                    ok=False,
                    detail=detail,
                    next_action="fmu doctor --task native --fix --only ax",
                    settings_path=AX_SETTINGS_HINT,
                )
        else:
            req_status, req_detail = request_accessibility_permission()
            if req_status == "trusted":
                check("Accessibility", True, "granted")
                permissions["accessibility"] = build_permission_entry(
                    state="ready",
                    ok=True,
                    detail="granted",
                    settings_path=AX_SETTINGS_HINT,
                )
            elif req_status == "requested":
                if wait:
                    interactive = False
                    if key_reader is not None:
                        interactive = True
                    else:
                        try:
                            interactive = sys.stdin.isatty() and sys.stdout.isatty()
                        except (OSError, ValueError):
                            interactive = False
                    refresh = bounded_refresh(
                        lambda: parse_menubar_ax_trusted(get_menubar_status()) is True,
                        clock=clock or time.monotonic,
                        sleep_fn=sleep_fn or time.sleep,
                        interactive_tty=interactive,
                        key_reader=key_reader,
                    )
                    refresh_meta = {
                        "target": "accessibility",
                        "ready": refresh.ready,
                        "probes": refresh.probes,
                        "elapsed_s": round(refresh.elapsed_s, 3),
                        "timed_out": refresh.timed_out,
                        "user_action": refresh.user_action,
                    }
                    if refresh.ready:
                        check("Accessibility", True, "granted")
                        permissions["accessibility"] = build_permission_entry(
                            state="ready",
                            ok=True,
                            detail="granted",
                            settings_path=AX_SETTINGS_HINT,
                        )
                    else:
                        detail = (
                            f"Still untrusted after waiting ({refresh.probes} probes). "
                            f"Check {AX_SETTINGS_HINT}, verify the app macOS identifies "
                            "(possibly your terminal or IDE) and allow it only if trusted, "
                            "restart the host or run fmu --reset, then run fmu doctor."
                        )
                        state = (
                            "restart_required"
                            if refresh.timed_out
                            else "requested_pending"
                        )
                        check("Accessibility", False, detail)
                        permissions["accessibility"] = build_permission_entry(
                            state=state,
                            ok=False,
                            detail=detail,
                            next_action="Restart host app or run fmu --reset, then recheck with fmu doctor --task native.",
                            settings_path=AX_SETTINGS_HINT,
                        )
                else:
                    detail = build_ax_requested_detail()
                    check("Accessibility", False, detail)
                    permissions["accessibility"] = build_permission_entry(
                        state="requested_pending",
                        ok=False,
                        detail=detail,
                        next_action="Allow the app macOS identifies (only if trusted), then run fmu doctor.",
                        settings_path=AX_SETTINGS_HINT,
                    )
            elif req_status == "unsupported_helper":
                detail = (
                    "Running fmu-ax helper does not support Accessibility requests. "
                    f"Update or restart fmu-ax, check {AX_SETTINGS_HINT} for the app "
                    "macOS identifies (allow only if trusted), then run fmu doctor."
                )
                check("Accessibility", False, detail)
                permissions["accessibility"] = build_permission_entry(
                    state="unknown",
                    ok=False,
                    detail=detail,
                    next_action="Update or restart fmu-ax (fmu --reset) and retry.",
                    settings_path=AX_SETTINGS_HINT,
                )
            elif req_status == "missing_helper":
                detail = (
                    f"Swift AX helper unavailable ({req_detail or 'fmu-ax helper unavailable'}); "
                    "install Xcode Command Line Tools if needed and retry."
                )
                check("Accessibility", False, detail)
                permissions["accessibility"] = build_permission_entry(
                    state="unknown",
                    ok=False,
                    detail=detail,
                    next_action="xcode-select --install",
                    settings_path=AX_SETTINGS_HINT,
                )
            else:
                detail = (
                    f"Still untrusted. Check {AX_SETTINGS_HINT}, verify the app macOS "
                    "identifies (possibly your terminal or IDE) and allow it only if trusted, "
                    "restart it if needed, then run fmu doctor."
                )
                check("Accessibility", False, detail)
                permissions["accessibility"] = build_permission_entry(
                    state="host_mismatch" if mismatch else "denied",
                    ok=False,
                    detail=detail,
                    next_action="Check System Settings and allow only if trusted, then restart host or run fmu --reset.",
                    settings_path=AX_SETTINGS_HINT,
                )

        # --- Screen Recording (optional) ---
        if not check_capture:
            permissions["screen_capture"] = build_permission_entry(
                state="not_needed",
                ok=True,
                optional=True,
                detail="Optional; not required for standard native AX controls.",
                settings_path=CAPTURE_SETTINGS_HINT,
            )
        elif screen_cap is None:
            detail = (
                "Unknown (fmu-ax did not report screenCapture; optional — standard AX "
                "and web tasks work without Screen Recording)"
            )
            check("Screen Recording", False, detail)
            permissions["screen_capture"] = build_permission_entry(
                state="unknown",
                ok=False,
                optional=True,
                detail=detail,
                next_action="Update or restart fmu-ax (fmu --reset), then recheck.",
                settings_path=CAPTURE_SETTINGS_HINT,
            )
        elif screen_cap:
            detail = f"granted ({CAPTURE_RECONFIRM_NOTE})"
            check("Screen Recording", True, detail)
            permissions["screen_capture"] = build_permission_entry(
                state="ready",
                ok=True,
                optional=True,
                detail=detail,
                settings_path=CAPTURE_SETTINGS_HINT,
            )
        elif fix_target != "capture":
            if mismatch and fmu_ax_parent:
                detail = build_host_mismatch_detail(
                    "Screen Recording", caller_host, fmu_ax_parent, CAPTURE_SETTINGS_HINT
                )
                check("Screen Recording", False, detail)
                permissions["screen_capture"] = build_permission_entry(
                    state="host_mismatch",
                    ok=False,
                    optional=True,
                    detail=detail,
                    next_action="Verify the current host app in System Settings, allow only if trusted, then restart the host or run fmu --reset.",
                    settings_path=CAPTURE_SETTINGS_HINT,
                    extra={
                        "caller_host": caller_host,
                        "fmu_ax_parent": fmu_ax_parent,
                    },
                )
            else:
                detail = (
                    "Not granted (optional — standard AX and partial @ax-text fallback work without it; "
                    "run fmu doctor --task capture --fix --only capture to request)"
                )
                check("Screen Recording", False, detail)
                permissions["screen_capture"] = build_permission_entry(
                    state="needs_action",
                    ok=False,
                    optional=True,
                    detail=detail,
                    next_action="fmu doctor --task capture --fix --only capture",
                    settings_path=CAPTURE_SETTINGS_HINT,
                )
        else:
            req_status, req_detail = request_screen_capture_permission()
            if req_status == "granted":
                check("Screen Recording", True, "granted")
                permissions["screen_capture"] = build_permission_entry(
                    state="ready",
                    ok=True,
                    optional=True,
                    detail="granted",
                    settings_path=CAPTURE_SETTINGS_HINT,
                )
            elif req_status == "requested":
                if wait:
                    interactive = False
                    if key_reader is not None:
                        interactive = True
                    else:
                        try:
                            interactive = sys.stdin.isatty() and sys.stdout.isatty()
                        except (OSError, ValueError):
                            interactive = False
                    refresh = bounded_refresh(
                        lambda: parse_menubar_screen_capture(get_menubar_status()) is True,
                        clock=clock or time.monotonic,
                        sleep_fn=sleep_fn or time.sleep,
                        interactive_tty=interactive,
                        key_reader=key_reader,
                    )
                    refresh_meta = {
                        "target": "screen_capture",
                        "ready": refresh.ready,
                        "probes": refresh.probes,
                        "elapsed_s": round(refresh.elapsed_s, 3),
                        "timed_out": refresh.timed_out,
                        "user_action": refresh.user_action,
                    }
                    if refresh.ready:
                        check("Screen Recording", True, "granted")
                        permissions["screen_capture"] = build_permission_entry(
                            state="ready",
                            ok=True,
                            optional=True,
                            detail="granted",
                            settings_path=CAPTURE_SETTINGS_HINT,
                        )
                    else:
                        detail = build_capture_requested_detail(after_wait=True)
                        check("Screen Recording", False, detail)
                        permissions["screen_capture"] = build_permission_entry(
                            state="restart_required",
                            ok=False,
                            optional=True,
                            detail=detail,
                            next_action="Restart host app or run fmu --reset, then recheck.",
                            settings_path=CAPTURE_SETTINGS_HINT,
                        )
                else:
                    detail = build_capture_requested_detail(after_wait=False)
                    check("Screen Recording", False, detail)
                    permissions["screen_capture"] = build_permission_entry(
                        state="requested_pending",
                        ok=False,
                        optional=True,
                        detail=detail,
                        next_action=CAPTURE_RESTART_NOTE,
                        settings_path=CAPTURE_SETTINGS_HINT,
                    )
            elif req_status == "unsupported_helper":
                detail = (
                    "Running fmu-ax helper does not support Screen Recording requests. "
                    f"Update or restart fmu-ax, check {CAPTURE_SETTINGS_HINT} for the app "
                    "macOS identifies (allow only if trusted), then restart the host or run fmu --reset."
                )
                check("Screen Recording", False, detail)
                permissions["screen_capture"] = build_permission_entry(
                    state="unknown",
                    ok=False,
                    optional=True,
                    detail=detail,
                    next_action="Update or restart fmu-ax (fmu --reset) and retry.",
                    settings_path=CAPTURE_SETTINGS_HINT,
                )
            elif req_status == "missing_helper":
                detail = (
                    f"Swift AX helper unavailable ({req_detail or 'fmu-ax helper unavailable'}); "
                    "install Xcode Command Line Tools if needed and retry."
                )
                check("Screen Recording", False, detail)
                permissions["screen_capture"] = build_permission_entry(
                    state="unknown",
                    ok=False,
                    optional=True,
                    detail=detail,
                    next_action="xcode-select --install",
                    settings_path=CAPTURE_SETTINGS_HINT,
                )
            else:
                detail = build_capture_requested_detail(after_wait=True)
                check("Screen Recording", False, detail)
                permissions["screen_capture"] = build_permission_entry(
                    state="restart_required",
                    ok=False,
                    optional=True,
                    detail=detail,
                    next_action="Restart host app or run fmu --reset, then recheck.",
                    settings_path=CAPTURE_SETTINGS_HINT,
                )

    # --- Runtime & Chrome MV3 ---
    if check_runtime:
        try:
            status = _bridge(entry)
            version = status["runtimeVersion"]
            rt_ok = version == __version__
            check("Runtime", rt_ok, f"{DEFAULT_RUNTIME_SOCK} · v{version}")
            permissions["runtime"] = build_permission_entry(
                state="ready" if rt_ok else "restart_required",
                ok=rt_ok,
                detail=f"{DEFAULT_RUNTIME_SOCK} · v{version}"
                if rt_ok
                else f"Runtime version mismatch (v{version} != v{__version__}); run fmu --shutdown",
                next_action="" if rt_ok else "fmu --shutdown",
            )
            if check_chrome:
                connected = bool(status["connected"])
                chrome_detail = (
                    _bridge_label(status) if connected else "Run fmu extension install"
                )
                check("Chrome MV3", connected, chrome_detail)
                permissions["chrome_mv3"] = build_permission_entry(
                    state="ready" if connected else "needs_action",
                    ok=connected,
                    optional=(task != "chrome"),
                    detail=chrome_detail,
                    next_action="" if connected else "fmu extension install",
                )
            else:
                permissions["chrome_mv3"] = build_permission_entry(
                    state="not_needed",
                    ok=True,
                    optional=True,
                    detail=f"Not needed for --task {task}.",
                )
        except (OSError, RuntimeError, ValueError) as exc:
            check("Runtime", False, str(exc))
            permissions["runtime"] = build_permission_entry(
                state="unknown",
                ok=False,
                detail=str(exc),
                next_action="fmu --shutdown",
            )
            if check_chrome:
                permissions["chrome_mv3"] = build_permission_entry(
                    state="unknown",
                    ok=False,
                    optional=(task != "chrome"),
                    detail="Runtime unavailable; restart runtime and retry.",
                    next_action="fmu --shutdown",
                )
    else:
        permissions["runtime"] = build_permission_entry(
            state="not_needed",
            ok=True,
            optional=True,
            detail=f"Skipped for --task {task}.",
        )
        permissions["chrome_mv3"] = build_permission_entry(
            state="not_needed",
            ok=True,
            optional=True,
            detail=f"Not needed for --task {task}.",
        )

    # --- Headless Chromium (ONLY for --task web or --task all) ---
    if check_headless:
        from fmu.browser_engine import headless_executable
        from playwright.sync_api import Error, sync_playwright

        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    headless=True, executable_path=headless_executable()
                )
                check("Headless Chromium", True, browser.version)
                permissions["headless_chromium"] = build_permission_entry(
                    state="ready",
                    ok=True,
                    detail=browser.version,
                )
                browser.close()
        except Error as exc:
            detail = f"{str(exc).splitlines()[0]} · Run uvx playwright install chromium"
            check("Headless Chromium", False, detail)
            permissions["headless_chromium"] = build_permission_entry(
                state="needs_action",
                ok=False,
                detail=detail,
                next_action="uvx playwright install chromium",
            )
    else:
        permissions["headless_chromium"] = build_permission_entry(
            state="not_needed",
            ok=True,
            optional=True,
            detail=f"Skipped for --task {task} (no Playwright cold start).",
        )

    if task in ("all", "site"):
        site2cli = site2cli_status()
        if site2cli["installed"]:
            detail = (
                f"{site2cli['installed']} adapters installed · {site2cli['bundled']} bundled · "
                f"curl_cffi {'ok' if site2cli['curl_cffi'] else 'missing'} · try: fmu bench hn-algolia front_page"
            )
        else:
            detail = (
                f"0 installed · {site2cli['bundled']} bundled offline · "
                f"curl_cffi {'ok' if site2cli['curl_cffi'] else 'missing'} · run: fmu site install --pack starter"
            )
        check("Site2CLI", site2cli["curl_cffi"] and bool(site2cli["installed"]), detail)

    targets = _detect_installed_setup_targets(resolved_home)
    installed = [
        name for name, ready in targets.items() if ready and name != "use_installed_bin"
    ]
    optional = {
        "curl_cffi": find_spec("curl_cffi") is not None,
        "agent-autofill": autofill_installed(),
        "captcha-vision": vision_available(),
    }
    try:
        optional["OpenCLI"] = len(resolve_opencli_command()) == 1
    except FileNotFoundError:
        optional["OpenCLI"] = False

    if task == "all":
        ok = checks["Runtime"]["ok"]
        if fix_target == "ax":
            ok = ok and checks["Accessibility"]["ok"]
        elif fix_target == "capture":
            ok = ok and checks["Screen Recording"]["ok"]
    elif task == "site":
        ok = site2cli["curl_cffi"]
    elif task == "web":
        ok = checks["Runtime"]["ok"] and checks["Headless Chromium"]["ok"]
    elif task == "chrome":
        ok = checks["Runtime"]["ok"] and checks["Chrome MV3"]["ok"]
    elif task == "native":
        ok = checks["Swift AX"]["ok"] and checks["Accessibility"]["ok"]
    else:  # capture
        ok = checks["Swift AX"]["ok"] and checks["Screen Recording"]["ok"]

    report: dict[str, Any] = {
        "version": __version__,
        "task": task,
        "caller_host": caller_host,
        "fmu_ax_parent": fmu_ax_parent,
        "fmu_ax_path": fmu_ax_path,
        "checks": checks,
        "permissions": permissions,
        "scope_guarantees": list(SCOPE_GUARANTEES),
        "tasks": list(TASK_CARDS),
        "optional": optional,
        "setup": installed,
    }
    if task in ("all", "site"):
        report["site2cli"] = site2cli
    if refresh_meta is not None:
        report["refresh"] = refresh_meta
    return report, ok


def _doctor(entry: Path, args: argparse.Namespace) -> int:
    home = Path.home()
    report, ok = collect_doctor_report(
        entry,
        task=getattr(args, "task", "all"),
        fix=bool(getattr(args, "fix", False)),
        only=getattr(args, "only", None),
        wait=bool(getattr(args, "wait", False)),
        home=home,
    )
    if args.json:
        print(json.dumps(report))
    else:
        task_label = f" · task={report['task']}" if report["task"] != "all" else ""
        print(f"Faster Mac Use v{__version__}{task_label}")
        print(
            f"Host  {report['caller_host']}"
            + (
                f" (fmu-ax parent: {report['fmu_ax_parent']})"
                if report.get("fmu_ax_parent")
                else ""
            )
        )
        for name, result in report["checks"].items():
            print(f"[{'✓' if result['ok'] else '–'}] {name}  {result['detail']}")
        print(f"Scope  {APPLE_EVENTS_NOTE}")
        print(
            "Optional  "
            + ", ".join(
                f"{name} {'available' if avail else 'missing'}"
                for name, avail in report["optional"].items()
            )
        )
        print(
            "Skills and plugins  "
            + (", ".join(report["setup"]) or "none detected · fmu setup --all")
        )
    return 0 if ok else 1


def _onboard_cli(
    entry: Path,
    args: argparse.Namespace,
    *,
    input_fn: Callable[[str], str] = input,
) -> int:
    if getattr(args, "web", False):
        from fmu.setup_web import serve_setup_workbench

        return serve_setup_workbench(
            entry=entry,
            host=getattr(args, "host", "127.0.0.1"),
            port=int(getattr(args, "port", 0)),
            open_browser=not bool(getattr(args, "no_open", False)),
        )

    selected_task = getattr(args, "task", None)
    if selected_task is None:
        if getattr(args, "json", False):
            print(
                json.dumps(
                    {
                        "version": __version__,
                        "caller_host": detect_caller_host(),
                        "tasks": list(TASK_CARDS),
                        "scope_guarantees": list(SCOPE_GUARANTEES),
                    }
                )
            )
            return 0
        print(f"Faster Mac Use v{__version__} — Task-first Setup")
        print(
            "Start with what you need first. Public web and logged-in Chrome require "
            "0 macOS privacy grants."
        )
        print(f"Guarantee: {APPLE_EVENTS_NOTE}\n")
        for card in TASK_CARDS:
            print(
                f"  [{card['number']}] {card['title']}  ({card['badge']} · {card['eta']})"
            )
            print(f"      {card['value']}")
        print("\n  [s] Skip onboarding (run fmu doctor)")
        print("  [w] Open local /setup web workbench (127.0.0.1)")
        print("  [q] Quit")

        try:
            is_tty = sys.stdin.isatty()
        except (OSError, ValueError):
            is_tty = False
        if not is_tty and input_fn is input:
            print("\nRun `fmu onboard --task <site|web|chrome|native|capture>` or `fmu onboard --web`.")
            return 0
        choice = input_fn("\nChoose a task [1-5, s, w, q] (default 1): ").strip().lower()
        if choice == "q":
            return 0
        if choice == "s":
            ns = argparse.Namespace(
                task="all", fix=False, only=None, wait=False, json=False
            )
            return _doctor(entry, ns)
        if choice == "w":
            from fmu.setup_web import serve_setup_workbench

            return serve_setup_workbench(
                entry=entry,
                host=getattr(args, "host", "127.0.0.1"),
                port=int(getattr(args, "port", 0)),
                open_browser=not bool(getattr(args, "no_open", False)),
            )
        choice_map = {"": "site", "1": "site", "2": "web", "3": "chrome", "4": "native", "5": "capture"}
        selected_task = choice_map.get(choice, choice if choice in ONBOARD_TASK_IDS else "site")

    report, ok = collect_doctor_report(entry, task=selected_task, fix=False)
    if getattr(args, "json", False):
        print(json.dumps(report))
        return 0 if ok else 1

    card = next((c for c in TASK_CARDS if c["id"] == selected_task), TASK_CARDS[0])
    print(f"\nTask: {card['title']} ({card['badge']})")
    print(f"Value: {card['value']}")
    for name, res in report["checks"].items():
        print(f"  [{'✓' if res['ok'] else '–'}] {name}  {res['detail']}")
    print(f"First win: {card['first_win']}")
    if not ok:
        if selected_task == "native":
            print("Next step: fmu doctor --task native --fix --only ax --wait")
        elif selected_task == "capture":
            print("Next step: fmu doctor --task capture --fix --only capture --wait")
        elif selected_task == "chrome":
            print("Next step: fmu extension install")
        elif selected_task == "site":
            print("Next step: uv pip install curl-cffi (Site2CLI needs curl_cffi), then fmu site install --pack starter")
        elif selected_task == "web":
            print("Next step: uvx playwright install chromium")
    return 0 if ok else 1


def run_onboarding(command: str, argv: list[str], entry: Path) -> int:
    parser = argparse.ArgumentParser(prog=f"fmu {command}", allow_abbrev=False)
    if command == "extension":
        parser.add_argument("action", choices=["install"])
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Show install instructions without opening Chrome or copying files",
        )
    elif command == "onboard":
        parser.add_argument(
            "--task",
            choices=list(ONBOARD_TASK_IDS),
            default=None,
            help="Run read-only task-scoped onboarding for one task card",
        )
        parser.add_argument(
            "--web",
            action="store_true",
            help="Launch the loopback-only Light/Dark /setup onboarding workbench",
        )
        parser.add_argument(
            "--host",
            default="127.0.0.1",
            help="Loopback bind host for --web (127.0.0.1, localhost, or ::1)",
        )
        parser.add_argument(
            "--port",
            type=int,
            default=0,
            help="Loopback port for --web (0 picks an ephemeral port)",
        )
        parser.add_argument(
            "--no-open",
            action="store_true",
            help="Do not auto-open a browser tab when starting --web",
        )
        parser.add_argument("--json", action="store_true")
    else:
        parser.add_argument("--json", action="store_true")
        parser.add_argument(
            "--task",
            choices=list(TASK_CHOICES),
            default="all",
            help="Scope diagnostics to a single workflow (web|chrome|native|capture|all)",
        )
        parser.add_argument(
            "--fix",
            action="store_true",
            help="Request the missing macOS permission once via fmu-ax",
        )
        parser.add_argument(
            "--only",
            choices=["ax", "capture"],
            default=None,
            help="Limit --fix to a single macOS permission (ax or capture)",
        )
        parser.add_argument(
            "--wait",
            action="store_true",
            help="After --fix, run bounded <=30s backoff refresh until granted or skipped",
        )
    args = parser.parse_args(argv)
    try:
        if command == "extension":
            return _install(entry, dry_run=args.dry_run)
        if command == "onboard":
            return _onboard_cli(entry, args)
        return _doctor(entry, args)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
