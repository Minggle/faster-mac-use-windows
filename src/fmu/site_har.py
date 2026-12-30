# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Local redacted HAR capture store and offline Site2CLI re-engineering."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from fmu import headlessify as hf
from fmu import site_compiler
from fmu import site_privacy
from fmu import site_vet

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


def get_captures_dir(captures_dir: Path | str | None = None) -> Path:
    if captures_dir is not None:
        base = Path(captures_dir).expanduser()
    else:
        custom = os.environ.get("FMU_CAPTURES_DIR", "").strip()
        base = Path(custom).expanduser() if custom else (hf.get_fmu_home() / "captures")
    base.mkdir(parents=True, exist_ok=True)
    return base


def _make_run_id(source_url: str | None = None, name: str | None = None) -> str:
    stem = hf.site_slug(name or source_url or "capture")[:28] or "capture"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"{stem}_{stamp}_{secrets.token_hex(3)}"


def _validate_run_id(run_id: str) -> str:
    clean = str(run_id or "").strip()
    if not clean or ".." in clean or "/" in clean or "\\" in clean or not _RUN_ID_RE.fullmatch(clean):
        raise ValueError(f"Invalid capture run_id: {run_id!r}")
    return clean


def _extract_endpoints(har: dict[str, Any]) -> list[dict[str, Any]]:
    endpoints: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in (har.get("log") or {}).get("entries") or []:
        req = entry.get("request") or {}
        resp = entry.get("response") or {}
        meta = entry.get("_fmu") if isinstance(entry.get("_fmu"), dict) else {}
        ep = meta.get("endpoint") if isinstance(meta.get("endpoint"), dict) else {}
        parsed = urlparse(str(req.get("url") or ""))
        method = str(ep.get("method") or req.get("method") or "GET").upper()
        host = str(ep.get("host") or hf.normalize_domain(parsed.hostname))
        path = str(ep.get("path") or parsed.path or "/")
        key = (method, host, path)
        if key in seen:
            continue
        seen.add(key)
        endpoints.append(
            {
                "method": method,
                "host": host,
                "path": path,
                "status": int(resp.get("status") or 0),
                "mime_type": str((resp.get("content") or {}).get("mimeType") or ""),
                "auth_scheme": str(meta.get("auth_scheme") or "none"),
                "cookie_names": list(meta.get("cookie_names") or []),
                "query_keys": list(ep.get("query_keys") or []),
                "request_body_keys": list(ep.get("request_body_keys") or []),
                "response_shape": ep.get("response_shape"),
            }
        )
    return endpoints


def _build_capture_metadata(
    har: dict[str, Any],
    *,
    run_id: str,
    har_path: Path,
    source_url: str | None = None,
    name: str | None = None,
    captured_at: str | None = None,
) -> dict[str, Any]:
    log_meta = (har.get("log") or {}).get("_fmu") if isinstance((har.get("log") or {}).get("_fmu"), dict) else {}
    entries = (har.get("log") or {}).get("entries") or []
    endpoints = _extract_endpoints(har)
    domains = sorted(set(log_meta.get("domains") or [e["host"] for e in endpoints if e.get("host")]))
    return {
        "run_id": run_id,
        "path": str(har_path),
        "captured_at": captured_at or str(log_meta.get("captured_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        "source_url": source_url or log_meta.get("source_url") or "",
        "name": name or log_meta.get("name") or "",
        "domains": domains,
        "entry_count": len(entries),
        "endpoint_count": len(endpoints),
        "endpoints": endpoints,
        "scrubbed": bool(log_meta.get("scrubbed")),
        "scrubber": str(log_meta.get("scrubber") or ""),
        "stats": dict(log_meta.get("stats") or {}),
    }


def save_capture(
    events_or_har: list[dict[str, Any]] | dict[str, Any],
    *,
    run_id: str | None = None,
    source_url: str | None = None,
    name: str | None = None,
    out_path: Path | str | None = None,
    captures_dir: Path | str | None = None,
    drop_noise: bool = False,
) -> dict[str, Any]:
    """Scrub once at the capture boundary, verify zero leaks, and persist HAR + searchable metadata."""
    captured_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(events_or_har, dict) and isinstance(events_or_har.get("log"), dict):
        har = site_privacy.scrub_har(events_or_har, drop_noise=drop_noise)
    elif isinstance(events_or_har, list):
        har = site_privacy.events_to_har(
            events_or_har,
            source_url=source_url,
            title=name or source_url,
            scrub=True,
            drop_noise=drop_noise,
        )
    else:
        raise ValueError("save_capture requires a HAR dict or list of network events")

    leaks = site_privacy.verify_har_scrubbed(har)
    if leaks:
        raise ValueError(f"Scrubbed HAR failed privacy verification ({len(leaks)} findings: {leaks[0]['kind']})")

    rid = _validate_run_id(run_id) if run_id else _make_run_id(source_url=source_url, name=name)
    cdir = get_captures_dir(captures_dir)
    if out_path is not None and str(out_path).strip() and str(out_path).strip().lower() != "auto":
        har_path = Path(out_path).expanduser().resolve()
        meta_path: Path | None = None
    else:
        har_path = (cdir / f"{rid}.har").resolve()
        meta_path = (cdir / f"{rid}.meta.json").resolve()

    log_meta = har["log"].setdefault("_fmu", {})
    log_meta["run_id"] = rid
    log_meta["captured_at"] = captured_at
    if source_url:
        log_meta["source_url"] = source_url
    if name:
        log_meta["name"] = name

    hf._write_private_text(har_path, json.dumps(har, ensure_ascii=False, indent=2) + "\n")
    metadata = _build_capture_metadata(
        har,
        run_id=rid,
        har_path=har_path,
        source_url=source_url,
        name=name,
        captured_at=captured_at,
    )
    if meta_path is not None:
        hf._write_private_text(meta_path, json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    return metadata


def resolve_capture_path(har_or_run_id: str | Path, *, captures_dir: Path | str | None = None) -> tuple[Path, str]:
    """Resolve either an explicit `.har` path or a stored `run_id` inside captures_dir."""
    raw = str(har_or_run_id or "").strip()
    if not raw:
        raise ValueError("Provide a HAR file path or capture run_id")
    candidate = Path(raw).expanduser()
    if candidate.is_file():
        return candidate.resolve(), candidate.stem
    cdir = get_captures_dir(captures_dir).resolve()
    rid = _validate_run_id(raw.removesuffix(".har"))
    stored = (cdir / f"{rid}.har").resolve()
    if not stored.is_relative_to(cdir) or not stored.is_file():
        raise FileNotFoundError(f"Capture not found: {raw}")
    return stored, rid


def list_captures(
    *,
    domain: str | None = None,
    query: str | None = None,
    captures_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """List saved redacted HAR captures with searchable metadata, newest first."""
    cdir = get_captures_dir(captures_dir)
    dom_filter = hf.normalize_domain(domain) if domain else ""
    q_filter = str(query or "").strip().casefold()

    rows: list[dict[str, Any]] = []
    for har_path in sorted(cdir.glob("*.har"), key=lambda p: p.stat().st_mtime, reverse=True):
        rid = har_path.stem
        meta_path = cdir / f"{rid}.meta.json"
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["path"] = str(har_path)
        else:
            har = json.loads(har_path.read_text(encoding="utf-8"))
            meta = _build_capture_metadata(har, run_id=rid, har_path=har_path)
        if dom_filter:
            doms = [hf.normalize_domain(d) for d in (meta.get("domains") or [])]
            if dom_filter not in doms and not any(d.endswith("." + dom_filter) for d in doms):
                continue
        if q_filter:
            haystack = " ".join(
                [
                    str(meta.get("run_id") or ""),
                    str(meta.get("name") or ""),
                    str(meta.get("source_url") or ""),
                    " ".join(meta.get("domains") or []),
                    " ".join(str(ep.get("path") or "") for ep in (meta.get("endpoints") or [])),
                ]
            ).casefold()
            if q_filter not in haystack:
                continue
        rows.append(meta)
    return rows


def show_capture(
    har_or_run_id: str | Path,
    *,
    include_entries: bool = False,
    captures_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Return structured metadata (and optionally redacted entries) for a saved capture or HAR path."""
    har_path, rid = resolve_capture_path(har_or_run_id, captures_dir=captures_dir)
    har = json.loads(har_path.read_text(encoding="utf-8"))
    if not isinstance(har, dict) or not isinstance(har.get("log"), dict) or not isinstance(har["log"].get("entries"), list):
        raise ValueError(f"Invalid HAR file: {har_path}")
    meta = _build_capture_metadata(har, run_id=rid, har_path=har_path)
    if include_entries:
        meta["entries"] = har["log"]["entries"]
    return meta


def _diff_actions(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, list[str]]:
    prev_acts = (previous or {}).get("actions") or {}
    curr_acts = current.get("actions") or {}
    added: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    for key, spec in sorted(curr_acts.items()):
        if key not in prev_acts:
            added.append(key)
        elif prev_acts[key] != spec:
            updated.append(key)
        else:
            unchanged.append(key)
    return {"added": added, "updated": updated, "unchanged": unchanged}


def reengineer_from_har(
    har_or_run_id: str | Path,
    *,
    name: str | None = None,
    domain: str | None = None,
    url: str | None = None,
    endpoint_filter: str | None = None,
    action_filter: str | None = None,
    merge: bool = True,
    save: bool = True,
    dry_run: bool = False,
    allow_sensitive: bool = False,
    out_path: Path | str | None = None,
    sites_dir: Path | str | None = None,
    captures_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Offline Site2CLI re-engineering from a saved redacted HAR trace (0 browser tabs, 0 live HTTP hits)."""
    t0 = time.monotonic()
    har_path, rid = resolve_capture_path(har_or_run_id, captures_dir=captures_dir)
    raw_har = json.loads(har_path.read_text(encoding="utf-8"))
    if not isinstance(raw_har, dict) or not isinstance(raw_har.get("log"), dict) or not isinstance(raw_har["log"].get("entries"), list):
        raise ValueError("HAR requires log.entries")

    # Scrub once at the boundary if input HAR was not already scrubbed by site_privacy.
    already_scrubbed = bool(((raw_har.get("log") or {}).get("_fmu") or {}).get("scrubbed"))
    har = raw_har if already_scrubbed else site_privacy.scrub_har(raw_har, drop_noise=False)
    leaks = site_privacy.verify_har_scrubbed(har)
    if leaks:
        # Re-scrub if an external file claimed scrubbed=True but still had secrets.
        har = site_privacy.scrub_har(har, drop_noise=False)
        leaks = site_privacy.verify_har_scrubbed(har)
        if leaks:
            raise ValueError(f"HAR failed privacy verification: {leaks[0]['kind']} at {leaks[0]['location']}")

    dom_filter = hf.normalize_domain(domain) if domain else ""
    ep_needle = str(endpoint_filter or "").strip().casefold()

    entries = har["log"]["entries"]
    filtered_entries: list[dict[str, Any]] = []
    for entry in entries:
        req = entry.get("request") or {}
        parsed = urlparse(str(req.get("url") or ""))
        host = hf.normalize_domain(parsed.hostname)
        if dom_filter and host != dom_filter and not host.endswith("." + dom_filter):
            continue
        if ep_needle and ep_needle not in (parsed.path or "").casefold():
            continue
        filtered_entries.append(entry)

    # Convert HAR entries into compiler events offline (no network, no browser)
    events: list[dict[str, Any]] = []
    for entry in filtered_entries:
        req, resp = entry["request"], entry["response"]
        content = resp.get("content") or {}
        headers: dict[str, str] = {}
        for h in req.get("headers") or []:
            hname, hval = str(h["name"]), str(h["value"])
            existing_key = next((k for k in headers if k.lower() == hname.lower()), None)
            if existing_key is not None:
                sep = "; " if hname.lower() == "cookie" else ", "
                headers[existing_key] = f"{headers[existing_key]}{sep}{hval}"
            else:
                headers[hname] = hval
        events.append(
            {
                "url": req["url"],
                "method": req["method"],
                "status": resp["status"],
                "ms": entry.get("time"),
                "request_headers": headers,
                "request_body": (req.get("postData") or {}).get("text"),
                "response_body": content.get("text"),
                "mime_type": content.get("mimeType", ""),
                "resource_type": "fetch",
            }
        )

    observations: dict[tuple[str, str], dict[str, Any]] = {}
    compiled = site_compiler.compile_samples(
        events,
        name=name,
        url=url,
        allow_sensitive=allow_sensitive,
        observations=observations,
    )

    if action_filter:
        wanted = {a.strip() for a in str(action_filter).split(",") if a.strip()}
        for dom in list(compiled):
            kept_acts = {k: v for k, v in (compiled[dom].get("actions") or {}).items() if k in wanted}
            if kept_acts:
                compiled[dom]["actions"] = kept_acts
            else:
                del compiled[dom]

    if not compiled:
        raise ValueError("No compilable API endpoints found in HAR capture")

    # Security audit + pure-data vet every compiled adapter
    vet_reports: dict[str, dict[str, Any]] = {}
    diffs: dict[str, dict[str, list[str]]] = {}
    saved_paths: list[str] = []

    for dom, adapter in sorted(compiled.items()):
        leaks_adapter = hf.audit_adapter_for_secrets(adapter)
        if leaks_adapter:
            raise ValueError(f"Re-engineered adapter for {dom} failed secret audit: {leaks_adapter[0]}")
        vet_res = site_vet.vet_adapter(adapter, strict_pure_data=True, allow_sensitive_host=allow_sensitive)
        vet_reports[dom] = vet_res.to_dict()
        if not vet_res.ok:
            raise ValueError(f"Re-engineered adapter for {dom} failed security vetting: {'; '.join(vet_res.violations[:3])}")

        existing = hf.load_adapter(adapter["site"], sites_dir=sites_dir) or hf.load_adapter(dom, sites_dir=sites_dir)
        diffs[dom] = _diff_actions(existing, adapter)

        if save and not dry_run:
            if out_path is not None:
                dest = Path(out_path).expanduser().resolve()
                fmt = "json" if dest.suffix.lower() == ".json" else "yaml"
                hf._write_private_text(dest, hf._dump_adapter_text(adapter, fmt=fmt))
                saved_paths.append(str(dest))
            else:
                saved_paths.append(str(hf.save_adapter(adapter, sites_dir=sites_dir, merge=merge, backup=True)))

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "offline": True,
        "dry_run": bool(dry_run),
        "tabs_opened": 0,
        "network_hits": 0,
        "source": str(har_path),
        "run_id": rid,
        "scrubbed": True,
        "entries_scanned": len(filtered_entries),
        "ms": elapsed_ms,
        "sites": sorted(compiled.keys()),
        "actions": {dom: sorted((ad.get("actions") or {}).keys()) for dom, ad in sorted(compiled.items())},
        "diff": diffs,
        "vet": vet_reports,
        "saved": saved_paths,
        "adapters": {dom: ad for dom, ad in sorted(compiled.items())},
    }
