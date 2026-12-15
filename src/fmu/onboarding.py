# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Install the unpacked Chrome bridge and check local FMU components."""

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

from fmu import __version__
from fmu.cli import DEFAULT_RUNTIME_SOCK, execute_via_daemon

STAR_HINT_LINE = (
    "★ Saved you a focus steal? Star & grab 186 site recipes: "
    "https://github.com/lifan-builds/faster-mac-use"
)
_STAR_HINT_SUPPRESS_ENVS = (
    "CI",
    "GITHUB_ACTIONS",
    "BUILDKITE",
    "JENKINS_URL",
    "FMU_NO_STAR_HINT",
)


def maybe_print_star_hint(
    home: Path | None = None,
    *,
    is_json: bool = False,
    dry_run: bool = False,
) -> bool:
    """Print a one-time GitHub star hint only on interactive human TTY runs."""
    if is_json or dry_run:
        return False
    if any(os.environ.get(k, "").strip() not in ("", "0", "false", "False") for k in _STAR_HINT_SUPPRESS_ENVS):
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
    print(STAR_HINT_LINE)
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


def _install(entry: Path) -> int:
    dest = copy_extension(Path.home())
    print(
        f"Enable Developer mode in Chrome, then choose Load unpacked and select {dest}",
        flush=True,
    )
    subprocess.run(["open", "-a", "Google Chrome", "chrome://extensions"], check=True)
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


_AX_SETTINGS_HINT = (
    "System Settings > Privacy & Security > Accessibility "
    "(or System & App Protection Overrides if macOS routes there)"
)


def _doctor(entry: Path, args: argparse.Namespace) -> int:
    from fmu.browser_engine import headless_executable
    from fmu.captcha_vision import vision_available
    from fmu.cdp_relay import resolve_opencli_command
    from fmu.mac_engine import (
        DEFAULT_SOCK,
        get_menubar_status,
        parse_menubar_ax_trusted,
        request_accessibility_permission,
    )
    from fmu.update import _detect_installed_setup_targets
    from playwright.sync_api import Error, sync_playwright

    home = Path.home()
    checks = {}

    def check(name: str, ok: bool, detail: str) -> None:
        checks[name] = {"ok": ok, "detail": detail}

    if sys.platform != "darwin":
        check("Swift AX", False, f"macOS only ({sys.platform})")
        check("Accessibility", False, f"macOS only ({sys.platform})")
    else:
        start = time.monotonic()
        ax = get_menubar_status()
        ax_elapsed_ms = (time.monotonic() - start) * 1000
        trusted = parse_menubar_ax_trusted(ax)
        ax_available = trusted is not None
        check(
            "Swift AX",
            ax_available,
            f"{DEFAULT_SOCK} · {ax_elapsed_ms:.1f} ms"
            if ax_available
            else f"{DEFAULT_SOCK} unavailable (run xcode-select --install if swiftc is missing)",
        )
        if trusted is None:
            check(
                "Accessibility",
                False,
                "Unavailable until Swift AX helper reports trust status (install Xcode Command Line Tools if needed)",
            )
        elif trusted:
            check("Accessibility", True, "granted")
        elif not args.fix:
            check(
                "Accessibility",
                False,
                "Not granted (run fmu doctor --fix to request macOS Accessibility access)",
            )
        else:
            req_status, req_detail = request_accessibility_permission()
            if req_status == "trusted":
                check("Accessibility", True, "granted")
            elif req_status == "requested":
                check(
                    "Accessibility",
                    False,
                    "Requested via fmu-ax (async; macOS may not show a dialog). "
                    f"Check {_AX_SETTINGS_HINT}, verify the app macOS identifies "
                    "(possibly your terminal or IDE) and allow it only if trusted, "
                    "restart it if needed, then run fmu doctor.",
                )
            elif req_status == "unsupported_helper":
                check(
                    "Accessibility",
                    False,
                    "Running fmu-ax helper does not support Accessibility requests. "
                    f"Update or restart fmu-ax, check {_AX_SETTINGS_HINT} for the app "
                    "macOS identifies (allow only if trusted), then run fmu doctor.",
                )
            elif req_status == "missing_helper":
                check(
                    "Accessibility",
                    False,
                    f"Swift AX helper unavailable ({req_detail or 'fmu-ax helper unavailable'}); "
                    "install Xcode Command Line Tools if needed and retry.",
                )
            else:
                check(
                    "Accessibility",
                    False,
                    f"Still untrusted. Check {_AX_SETTINGS_HINT}, verify the app macOS "
                    "identifies (possibly your terminal or IDE) and allow it only if trusted, "
                    "restart it if needed, then run fmu doctor.",
                )
    try:
        status = _bridge(entry)
        version = status["runtimeVersion"]
        check("Runtime", version == __version__, f"{DEFAULT_RUNTIME_SOCK} · v{version}")
        check(
            "Chrome MV3",
            status["connected"],
            _bridge_label(status)
            if status["connected"]
            else "Run fmu extension install",
        )
    except (OSError, RuntimeError, ValueError) as exc:
        check("Runtime", False, str(exc))

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True, executable_path=headless_executable()
            )
            check("Headless Chromium", True, browser.version)
            browser.close()
    except Error as exc:
        check(
            "Headless Chromium",
            False,
            f"{str(exc).splitlines()[0]} · Run uvx playwright install chromium",
        )

    targets = _detect_installed_setup_targets(home)
    installed = [
        name for name, ready in targets.items() if ready and name != "use_installed_bin"
    ]
    optional = {
        "curl_cffi": find_spec("curl_cffi") is not None,
        "agent-autofill": bool(shutil.which("agent-autofill-server")),
        "captcha-vision": vision_available(),
    }
    try:
        optional["OpenCLI"] = len(resolve_opencli_command()) == 1
    except FileNotFoundError:
        optional["OpenCLI"] = False

    ok = checks["Runtime"]["ok"] and (not args.fix or checks["Accessibility"]["ok"])
    if args.json:
        print(
            json.dumps(
                {
                    "version": __version__,
                    "checks": checks,
                    "optional": optional,
                    "setup": installed,
                }
            )
        )
    else:
        print(f"Faster Mac Use v{__version__}")
        for name, result in checks.items():
            print(f"[{'✓' if result['ok'] else '–'}] {name}  {result['detail']}")
        print(
            "Optional  "
            + ", ".join(
                f"{name} {'available' if ok else 'missing'}"
                for name, ok in optional.items()
            )
        )
        print(
            "Skills and plugins  "
            + (", ".join(installed) or "none detected · fmu setup --all")
        )
        if ok:
            maybe_print_star_hint(home=home, is_json=False)
    return 0 if ok else 1


def run_onboarding(command: str, argv: list[str], entry: Path) -> int:
    parser = argparse.ArgumentParser(prog=f"fmu {command}", allow_abbrev=False)
    if command == "extension":
        parser.add_argument("action", choices=["install"])
    else:
        parser.add_argument("--json", action="store_true")
        parser.add_argument(
            "--fix",
            action="store_true",
            help="Request macOS Accessibility permission via fmu-ax if missing",
        )
    args = parser.parse_args(argv)
    try:
        return _install(entry) if command == "extension" else _doctor(entry, args)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
