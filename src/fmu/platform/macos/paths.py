# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""macOS browser discovery, temp paths, socket exclusivity, and download filename helpers."""

from __future__ import annotations

import os
from pathlib import Path
import re
import socket


class MacBrowserPaths:
    """macOS BrowserPaths implementation preserving /tmp and ~/Library conventions."""

    def temp_dir(self) -> Path:
        return Path("/tmp")

    def find_playwright_headless_shell(self) -> str | None:
        pw_env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
        if pw_env and pw_env != "0":
            base = Path(pw_env).expanduser()
        else:
            base = Path.home() / "Library" / "Caches" / "ms-playwright"
        if not base.is_dir():
            return None
        matches = sorted(
            base.glob("chromium_headless_shell-*/chrome-headless-shell-mac-*/chrome-headless-shell")
        )
        return str(matches[-1]) if matches else None

    def find_browser_executable(self, browser: str = "chrome") -> str | None:
        low = str(browser or "chrome").strip().lower()
        candidates: list[Path] = []
        if low in ("chrome", "auto"):
            candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        if low in ("edge", "msedge", "auto"):
            candidates.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        return None

    def find_browser_preferences(self, browser: str = "chrome") -> Path | None:
        low = str(browser or "chrome").strip().lower()
        app_support = Path.home() / "Library" / "Application Support"
        if low in ("edge", "msedge"):
            return app_support / "Microsoft Edge" / "Default" / "Preferences"
        return app_support / "Google" / "Chrome" / "Default" / "Preferences"

    def sanitize_download_filename(self, name: str) -> str:
        base = os.path.basename(str(name or "").replace("\\", "/")).strip()
        base = re.sub(r"[\x00-\x1f\x7f]+", "", base)
        if not base or base in (".", ".."):
            return "download"
        return base

    def cmd_or_ctrl_cdp_modifier(self) -> int:
        return 4

    def select_all_chord(self) -> str:
        return "Meta+a"

    def configure_exclusive_tcp_socket(self, sock: socket.socket) -> None:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
