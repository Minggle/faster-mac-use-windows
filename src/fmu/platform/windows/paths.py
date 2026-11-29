# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Windows browser discovery, temp paths, socket exclusivity, and reserved filename sanitization."""

from __future__ import annotations

import os
from pathlib import Path
import re
import socket
import tempfile

_WIN_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_WIN_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*]+')
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _local_app_data() -> Path:
    raw = os.environ.get("LOCALAPPDATA", "").strip()
    return Path(raw) if raw else (Path.home() / "AppData" / "Local")


def _lookup_app_paths_registry(exe_name: str) -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                if isinstance(val, str) and val.strip():
                    cand = Path(val.strip().strip('"'))
                    if cand.is_file():
                        return str(cand)
        except OSError:
            continue
    return None


class WindowsBrowserPaths:
    """Windows BrowserPaths implementation for Playwright, Chrome/Edge, and NTFS filename safety."""

    def temp_dir(self) -> Path:
        return Path(tempfile.gettempdir())

    def find_playwright_headless_shell(self) -> str | None:
        pw_env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
        if pw_env and pw_env != "0":
            base = Path(pw_env).expanduser()
        else:
            base = _local_app_data() / "ms-playwright"
        if not base.is_dir():
            return None
        for pattern in (
            "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe",
            "chromium_headless_shell-*/chrome-headless-shell-win32/chrome-headless-shell.exe",
        ):
            matches = sorted(base.glob(pattern))
            if matches:
                return str(matches[-1])
        return None

    def find_browser_executable(self, browser: str = "chrome") -> str | None:
        low = str(browser or "chrome").strip().lower()
        targets: list[tuple[str, Path]] = []
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        lad = str(_local_app_data())

        if low in ("chrome", "auto"):
            reg = _lookup_app_paths_registry("chrome.exe")
            if reg:
                return reg
            for base in (pf, pf86, lad):
                if base:
                    targets.append(("chrome.exe", Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        if low in ("edge", "msedge", "auto"):
            reg = _lookup_app_paths_registry("msedge.exe")
            if reg:
                return reg
            for base in (pf, pf86, lad):
                if base:
                    targets.append(("msedge.exe", Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
        for _, cand in targets:
            if cand.is_file():
                return str(cand)
        return None

    def find_browser_preferences(self, browser: str = "chrome") -> Path | None:
        low = str(browser or "chrome").strip().lower()
        lad = _local_app_data()
        if low in ("edge", "msedge"):
            return lad / "Microsoft" / "Edge" / "User Data" / "Default" / "Preferences"
        return lad / "Google" / "Chrome" / "User Data" / "Default" / "Preferences"

    def sanitize_download_filename(self, name: str) -> str:
        raw = str(name or "").replace("\\", "/")
        base = raw.rsplit("/", 1)[-1].strip()
        base = _CTRL_CHARS_RE.sub("", base)
        base = _WIN_ILLEGAL_CHARS_RE.sub("_", base)
        base = base.strip().rstrip(". ")
        if not base or base in (".", ".."):
            return "download"

        head, sep, rest = base.partition(".")
        head_clean = head.strip().rstrip(". ")
        rest_clean = rest.rstrip(". ")
        if head_clean.upper() in _WIN_RESERVED_NAMES:
            head_clean = f"_{head_clean}"
        sanitized = f"{head_clean}{sep}{rest_clean}" if sep else head_clean
        sanitized = sanitized.strip().rstrip(". ")
        if not sanitized or sanitized in (".", ".."):
            return "download"
        return sanitized

    def cmd_or_ctrl_cdp_modifier(self) -> int:
        return 2

    def select_all_chord(self) -> str:
        return "Control+a"

    def configure_exclusive_tcp_socket(self, sock: socket.socket) -> None:
        opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if opt is not None:
            sock.setsockopt(socket.SOL_SOCKET, opt, 1)
