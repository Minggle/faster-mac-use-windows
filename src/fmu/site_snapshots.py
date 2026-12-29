# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[4.3] Snapshot cache (`maxAgeMs`), structured incremental diff (`--changes-only`),
FNV-1a change hashing, edge-triggered watch thresholds, and `<untrusted-site-text>` fencing.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from fmu import headlessify as hf
from fmu.site_results import _load_or_create_key, seal_bytes, unseal_bytes

_PK_CANDIDATES = ("id", "objectID", "slug", "url", "html_url", "name", "sha", "number", "key", "sku")
_THRESHOLD_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]*)\s*(>=|<=|==|!=|>|<|contains)\s*(.+?)\s*$", re.I)


def _snapshots_dir(base_dir: Path | str | None = None) -> Path:
    root = Path(base_dir).expanduser() if base_dir is not None else (hf.get_headlessify_dir().parent / "snapshots")
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def fnv1a_64(value: Any) -> str:
    """Fast deterministic 64-bit FNV-1a hash over canonical JSON."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    h = 0xCBF29CE484222325
    for byte in raw:
        h ^= byte
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def fence_untrusted(text: str, *, source: str = "") -> str:
    """Wrap untrusted site payload text so prompt-injection tags cannot escape the fence."""
    escaped = text.replace("</untrusted-site-text>", "</untrusted-site-text-escaped>")
    attr = f' source="{source}"' if source else ""
    return f"<untrusted-site-text{attr}>\n{escaped}\n</untrusted-site-text>"


def _snapshot_key(site: str, action: str, args: dict[str, Any] | None) -> str:
    canon = json.dumps({"site": site, "action": action, "args": args or {}}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24]


def put_snapshot(
    site: str,
    action: str,
    args: dict[str, Any] | None,
    data: Any,
    *,
    snapshots_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Store a sealed snapshot for `(site, action, args)`."""
    sdir = _snapshots_dir(snapshots_dir)
    key = _load_or_create_key(sdir)
    skey = _snapshot_key(site, action, args)
    now_ms = int(time.time() * 1000)
    digest = fnv1a_64(data)
    payload = json.dumps({"site": site, "action": action, "ts_ms": now_ms, "hash": digest, "data": data}, ensure_ascii=False).encode("utf-8")
    sealed = seal_bytes(payload, key)
    path = sdir / f"snap_{skey}.seal"
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(sealed)
    return {"key": skey, "ts_ms": now_ms, "hash": digest}


def get_cached_snapshot(
    site: str,
    action: str,
    args: dict[str, Any] | None,
    *,
    max_age_ms: int,
    snapshots_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return cached snapshot if younger than `max_age_ms`, else None."""
    if max_age_ms <= 0:
        return None
    sdir = _snapshots_dir(snapshots_dir)
    path = sdir / f"snap_{_snapshot_key(site, action, args)}.seal"
    if not path.is_file():
        return None
    key = _load_or_create_key(sdir)
    try:
        raw = unseal_bytes(path.read_bytes(), key)
        record = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    age_ms = max(0, int(time.time() * 1000) - int(record.get("ts_ms", 0)))
    if age_ms > max_age_ms:
        return None
    return {"data": record["data"], "age_ms": age_ms, "hash": record.get("hash", "")}


def _detect_primary_key(items: list[dict[str, Any]]) -> str | None:
    for cand in _PK_CANDIDATES:
        if all(isinstance(row, dict) and row.get(cand) is not None for row in items):
            vals = [str(row[cand]) for row in items]
            if len(set(vals)) == len(vals):
                return cand
    return None


def _diff_dicts(old: dict[str, Any], new: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    added: dict[str, Any] = {}
    removed: dict[str, Any] = {}
    changed: list[dict[str, Any]] = []
    all_keys = sorted(set(old) | set(new))
    for k in all_keys:
        path = f"{prefix}.{k}" if prefix else str(k)
        if k not in old:
            added[path] = new[k]
        elif k not in new:
            removed[path] = old[k]
        elif old[k] != new[k]:
            if isinstance(old[k], dict) and isinstance(new[k], dict):
                sub = _diff_dicts(old[k], new[k], path)
                added.update(sub["added"])
                removed.update(sub["removed"])
                changed.extend(sub["changed"])
            else:
                changed.append({"path": path, "before": old[k], "after": new[k]})
    return {"added": added, "removed": removed, "changed": changed}


def diff_payloads(old: Any, new: Any, *, key_field: str | None = None) -> dict[str, Any]:
    """Compute structured semantic delta between two JSON snapshots."""
    old_hash = fnv1a_64(old)
    new_hash = fnv1a_64(new)
    if old_hash == new_hash:
        return {
            "changed": False,
            "hash": new_hash,
            "added": [],
            "removed": [],
            "modified": [],
        }

    if isinstance(old, list) and isinstance(new, list) and all(isinstance(x, dict) for x in old + new):
        pk = key_field or _detect_primary_key(old + new) or _detect_primary_key(new)
        if pk:
            old_map = {str(r[pk]): r for r in old if pk in r}
            new_map = {str(r[pk]): r for r in new if pk in r}
            added = [new_map[k] for k in new_map if k not in old_map]
            removed = [old_map[k] for k in old_map if k not in new_map]
            modified = [
                {"key": k, "diff": _diff_dicts(old_map[k], new_map[k])}
                for k in new_map
                if k in old_map and old_map[k] != new_map[k]
            ]
            unchanged = sum(1 for k in new_map if k in old_map and old_map[k] == new_map[k])
            return {
                "changed": bool(added or removed or modified),
                "hash": new_hash,
                "key_field": pk,
                "added": added,
                "removed": removed,
                "modified": modified,
                "unchanged_count": unchanged,
            }

    if isinstance(old, dict) and isinstance(new, dict):
        d = _diff_dicts(old, new)
        return {
            "changed": bool(d["added"] or d["removed"] or d["changed"]),
            "hash": new_hash,
            "added": d["added"],
            "removed": d["removed"],
            "modified": d["changed"],
        }

    return {
        "changed": True,
        "hash": new_hash,
        "before": old,
        "after": new,
    }


def evaluate_threshold(data: Any, expr: str) -> bool:
    """Evaluate a threshold condition like `price<100`, `count>5`, or `title contains release`."""
    m = _THRESHOLD_RE.match(expr)
    if not m:
        raise ValueError(f"Invalid threshold expression: {expr!r}")
    field, op, raw_rhs = m.group(1), m.group(2).lower(), m.group(3).strip().strip('"\'')
    if field == "count" and isinstance(data, list):
        lhs: Any = len(data)
    elif not field:
        lhs = data
    elif isinstance(data, list):
        return any(evaluate_threshold(item, expr) for item in data)
    else:
        lhs = hf._resolve_dotted(data, field) if isinstance(data, dict) else None
    if lhs is None:
        return False
    if op == "contains":
        return raw_rhs.lower() in str(lhs).lower()
    if op in ("==", "!="):
        eq = str(lhs).lower() == raw_rhs.lower()
        return eq if op == "==" else not eq
    lf, rf = float(lhs), float(raw_rhs)
    if op == ">":
        return lf > rf
    if op == ">=":
        return lf >= rf
    if op == "<":
        return lf < rf
    if op == "<=":
        return lf <= rf
    return False


def update_watch_baseline(
    watch_id: str,
    data: Any,
    *,
    source: str = "",
    threshold: str | None = None,
    key_field: str | None = None,
    snapshots_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compare live `data` against `watch_id` baseline, update baseline, and return fenced delta."""
    clean_id = re.sub(r"[^A-Za-z0-9._-]", "_", watch_id.strip())
    if not clean_id:
        raise ValueError("watch_id must be non-empty")
    sdir = _snapshots_dir(snapshots_dir)
    key = _load_or_create_key(sdir)
    wpath = sdir / f"watch_{clean_id}.seal"

    prev_record: dict[str, Any] | None = None
    if wpath.is_file():
        try:
            prev_record = json.loads(unseal_bytes(wpath.read_bytes(), key).decode("utf-8"))
        except (OSError, ValueError):
            prev_record = None

    new_hash = fnv1a_64(data)
    threshold_now = evaluate_threshold(data, threshold) if threshold else None
    prev_threshold = prev_record.get("threshold_met") if prev_record else None
    edge_triggered = bool(threshold_now and not prev_threshold) if threshold else None

    if prev_record is None:
        delta: dict[str, Any] = {
            "baseline_initialized": True,
            "changed": True,
            "hash": new_hash,
            "data": data,
        }
    else:
        delta = diff_payloads(prev_record.get("data"), data, key_field=key_field)
        delta["baseline_initialized"] = False

    record = {
        "watch_id": clean_id,
        "source": source,
        "ts_ms": int(time.time() * 1000),
        "hash": new_hash,
        "threshold_met": threshold_now,
        "data": data,
    }
    sealed = seal_bytes(json.dumps(record, ensure_ascii=False).encode("utf-8"), key)
    fd = os.open(str(wpath), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(sealed)

    delta["watch_id"] = clean_id
    if threshold:
        delta["threshold"] = threshold
        delta["threshold_met"] = threshold_now
        delta["edge_triggered"] = edge_triggered
    if delta.get("changed"):
        delta["fenced_text"] = fence_untrusted(
            json.dumps(delta.get("added") or delta.get("modified") or data, ensure_ascii=False),
            source=source or clean_id,
        )
    return delta
