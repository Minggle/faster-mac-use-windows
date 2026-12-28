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


DEFAULT_TAB_CLEANUP_POLICY: dict[str, Any] = {
    "mode": "safe-reap",
    "blankIdleSec": 180,
    "parkIdleSec": 1200,
    "reapIdleSec": 1800,
    "handoffCollapseIdleSec": 1800,
    "maxIdleAgentTabs": 12,
    "headlessIdleSec": 900,
    "maxHeadlessTabs": 8,
    "sessionIdleSec": 1800,
    "orphanGraceSec": 120,
    "sessionEndGraceSec": 30,
    "orcaCardCloseGraceSec": 15,
    "keepTtlSec": 2700,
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
    env_ttl = os.environ.get("FMU_TAB_IDLE_TTL_MIN", "").strip()
    if env_ttl.replace(".", "", 1).isdigit():
        policy["reapIdleSec"] = int(float(env_ttl) * 60)
    env_keep_ttl = os.environ.get("FMU_TAB_KEEP_TTL_MIN", "").strip()
    if env_keep_ttl.replace(".", "", 1).isdigit():
        policy["keepTtlSec"] = int(float(env_keep_ttl) * 60)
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


def save_prefs(updates: dict[str, Any]) -> dict[str, Any]:
    global _cache
    path = prefs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    merged: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                merged = loaded
        except (OSError, ValueError):
            merged = {}
    for k, v in updates.items():
        if v is None:
            merged.pop(k, None)
        else:
            merged[k] = v
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    _cache = (str(path), path.stat().st_mtime, dict(merged))
    return merged


def get_profile_prefs() -> tuple[str, dict[str, str]]:
    """Return (default_profile_id_or_label, {profile_id: label}) from ~/.fmu/prefs.json + env."""
    prefs = load_prefs()
    env_default = os.environ.get("FMU_DEFAULT_PROFILE_ID", "").strip()
    raw_default = env_default or str(prefs.get("defaultProfileId") or "").strip()
    raw_profiles = prefs.get("profiles")
    labels: dict[str, str] = {}
    if isinstance(raw_profiles, dict):
        for k, v in raw_profiles.items():
            ks = str(k or "").strip()
            vs = str(v or "").strip()
            if ks and vs:
                labels[ks] = vs
    return raw_default, labels
