# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""User preferences shared by the Python runtime and the fmu-ax menu bar app (`~/.fmu/prefs.json`)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_cache: tuple[float, dict[str, Any]] = (-1.0, {})


def prefs_path() -> Path:
    return Path(os.environ.get("FMU_PREFS") or Path.home() / ".fmu" / "prefs.json")


DEFAULT_TAB_CLEANUP_POLICY: dict[str, Any] = {
    "mode": "safe-reap",
    "blankIdleSec": 180,
    "parkIdleSec": 1200,
    "reapIdleSec": 3600,
    "handoffCollapseIdleSec": 1800,
    "maxIdleAgentTabs": 12,
    "headlessIdleSec": 900,
    "maxHeadlessTabs": 8,
    "sessionIdleSec": 1800,
}

_VALID_CLEANUP_MODES = ("off", "park", "safe-reap")


def get_tab_cleanup_policy(override: dict[str, Any] | None = None) -> dict[str, Any]:
    prefs = load_prefs()
    policy = dict(DEFAULT_TAB_CLEANUP_POLICY)
    nested = prefs.get("tabCleanup")
    if isinstance(nested, dict):
        for key in DEFAULT_TAB_CLEANUP_POLICY:
            if key in nested and nested[key] is not None:
                policy[key] = nested[key]
    top_mode = prefs.get("tabCleanupMode")
    if isinstance(top_mode, str) and top_mode.strip().lower() in _VALID_CLEANUP_MODES:
        policy["mode"] = top_mode.strip().lower()
    env_mode = os.environ.get("FMU_TAB_CLEANUP_MODE", "").strip().lower()
    if env_mode in _VALID_CLEANUP_MODES:
        policy["mode"] = env_mode
    if isinstance(override, dict):
        for key in DEFAULT_TAB_CLEANUP_POLICY:
            if key in override and override[key] is not None:
                policy[key] = override[key]
    mode = str(policy.get("mode") or "safe-reap").strip().lower()
    policy["mode"] = mode if mode in _VALID_CLEANUP_MODES else "safe-reap"
    for key, default_val in DEFAULT_TAB_CLEANUP_POLICY.items():
        if key == "mode":
            continue
        try:
            num = int(policy.get(key, default_val))
            policy[key] = max(0, num)
        except (TypeError, ValueError):
            policy[key] = default_val
    return policy


def load_prefs() -> dict[str, Any]:
    global _cache
    try:
        mtime = prefs_path().stat().st_mtime
    except OSError:
        return {}
    if mtime != _cache[0]:
        try:
            data = json.loads(prefs_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _cache = (mtime, data if isinstance(data, dict) else {})
    return _cache[1]
