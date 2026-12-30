# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Install test-only paths before importing FMU, including for child CLI processes."""

import atexit
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# Keep AF_UNIX paths below macOS's 104-byte limit. Path.home() also covers
# extension setup, solver config and other tools with their own home defaults.
_scratch = tempfile.TemporaryDirectory(prefix="fmu-test-", dir="/tmp")
home = Path(_scratch.name)
ax_sock = home / "ax.sock"
if sys.platform == "darwin":
    cache = Path.home() / "Library/Caches"
elif sys.platform == "win32":
    cache = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
else:
    cache = Path.home() / ".cache"
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(cache / "ms-playwright"))
for name in ("FMU_CDP_URL", "FMU_CHROME_CDP_URL", "FMU_TRACE", "FMU_MACROS_DIR", "FMU_SITES_DIR",
             "FMU_DOWNLOAD_DIR", "FMU_CACHE_DIR", "ORCA_AGENT_SESSION_ID", "ORCA_TERMINAL_HANDLE",
             "ORCA_USER_DATA_PATH", "ORCA_DISPATCH_ID", "ORCA_ITEM_NUMBER", "ORCA_ITEM_ID"):
    os.environ.pop(name, None)
os.environ.update(
    HOME=str(home),
    FMU_HOME=str(home / ".fmu"),
    FMU_AX_SOCK=str(ax_sock),
    FMU_RUNTIME_SOCK=str(home / "runtime.sock"),
    FMU_STOP_FILE=str(home / "stop.json"),
    FMU_PREVIEW_WATCHING_FILE=str(home / "watching"),
    FMU_LOG_DIR=str(home / "logs"),
    FMU_TAB_LEDGER=str(home / "agent-tabs.json"),
    FMU_CLOSED_TABS_LOG=str(home / "closed_tabs.jsonl"),
    FMU_PREFS=str(home / "prefs.json"),
    FMU_BRIDGE_PORT="0",
    FMU_NO_CACHE_SYNC="1",
    FMU_NO_UPDATE_CHECK="1",
    FMU_CODESIGN_IDENTITY="-",
    FMU_PARENT_PID=str(os.getpid()),
)


@atexit.register
def _cleanup() -> None:
    if ax_sock.exists():
        from fmu.mac_engine import _pkill_daemon_pattern

        subprocess.run(["pkill", "-f", _pkill_daemon_pattern(str(ax_sock))], check=False)
    _scratch.cleanup()
