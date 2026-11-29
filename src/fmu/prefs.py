# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""User preferences shared by the Python runtime and the fmu-ax menu bar app (`~/.fmu/prefs.json`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_cache: tuple[str, float, dict[str, Any]] = ("", -1.0, {})


def prefs_path() -> Path:
    explicit = os.environ.get("FMU_PREFS", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    fmu_home = os.environ.get("FMU_HOME", "").strip()
    base = Path(fmu_home).expanduser() if fmu_home else (Path.home() / ".fmu")
    return base / "prefs.json"


def load_prefs() -> dict[str, Any]:
    global _cache
    path = prefs_path()
    path_key = str(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if path_key != _cache[0] or mtime != _cache[1]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _cache = (path_key, mtime, data if isinstance(data, dict) else {})
    return _cache[2]
