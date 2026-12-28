# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Multi-site auth status audit (`fmu site auth status [--full]`) and 24h throttled keep-alive (`auth refresh`) ([2.6])."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError, as_completed
import json
from pathlib import Path
import time
from typing import Any, Callable

from fmu import headlessify as hf
from fmu import site_classify

AUTH_REFRESH_INTERVAL_S = 24 * 3600
_IDENTITY_KEYS = ("username", "login", "handle", "screen_name", "display_name", "name", "user", "uid", "account")


def _auth_refresh_state_path() -> Path:
    return hf.get_headlessify_dir() / "auth_refresh.json"


def _load_refresh_state() -> dict[str, float]:
    path = _auth_refresh_state_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_refresh_state(state: dict[str, float]) -> None:
    hf._write_private_text(_auth_refresh_state_path(), json.dumps(state, indent=2) + "\n")


def _site_requires_auth(adapter: dict[str, Any]) -> bool:
    for act in (adapter.get("actions") or {}).values():
        if not isinstance(act, dict):
            continue
        auth_kind = str(((act.get("request") or {}).get("auth") or {}).get("kind") or "public")
        tier = str(act.get("tier") or "http").lower()
        if auth_kind != "public" or tier in ("mv3_fetch", "page_fetch"):
            return True
    return False


def _detect_identity(payload: Any) -> str | None:
    if isinstance(payload, dict):
        for k in _IDENTITY_KEYS:
            v = payload.get(k)
            if isinstance(v, str) and 1 <= len(v.strip()) <= 64 and not hf._looks_like_secret_value(v):
                return v.strip()
            if isinstance(v, dict):
                nested = _detect_identity(v)
                if nested:
                    return nested
        if isinstance(payload.get("data"), dict):
            return _detect_identity(payload["data"])
    return None


def _recovery_hint(adapter: dict[str, Any], status: str) -> str:
    slug = str(adapter.get("site") or adapter.get("domain") or "")
    if status == "logged_in":
        return "none"
    if adapter.get("login_url") and adapter.get("autofill_service"):
        return f"fmu site heal {slug} (Agent Autofill auto-relogin configured)"
    return f"Sign in to https://{adapter.get('domain')} in Chrome (human login / 2FA), then re-run `fmu site auth status --full`"


def _probe_single_site(
    adapter: dict[str, Any],
    *,
    full: bool,
    sites_dir: Path | str | None = None,
    bg_fetch_fn: Callable[..., dict[str, Any]] | None = None,
    tab_fetch_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    slug = str(adapter.get("site") or hf.site_slug(adapter.get("domain") or ""))
    domain = str(adapter.get("domain") or "")
    action_name = hf.select_default_read_action(adapter)
    row: dict[str, Any] = {
        "site": slug,
        "domain": domain,
        "action": action_name,
        "status": "unknown",
        "identity": None,
        "recovery": _recovery_hint(adapter, "unknown"),
    }
    if not action_name:
        row["status"] = "unknown"
        row["reason"] = "No default read action available"
        return row

    spec = (adapter.get("actions") or {}).get(action_name) or {}
    req_args = [
        k for k, v in (spec.get("args") or {}).items()
        if isinstance(v, dict) and v.get("required") and v.get("default") is None
    ]
    if req_args:
        row["status"] = "unknown"
        row["reason"] = f"Default read action requires args: {', '.join(req_args)}"
        return row

    if not full:
        # Quick mode: inspect verified metadata + configured auth transport without opening browser tabs
        if spec.get("verified") and (spec.get("tier") == "http" or bg_fetch_fn is not None):
            row["status"] = "logged_in" if bg_fetch_fn is not None else "unknown"
            row["recovery"] = _recovery_hint(adapter, row["status"])
            return row
        row["status"] = "unknown"
        return row

    res = hf.run_site_action(
        domain,
        action_name,
        {},
        sites_dir=sites_dir,
        bg_fetch_fn=bg_fetch_fn,
        tab_fetch_fn=tab_fetch_fn,
    )
    if res.get("ok"):
        row["status"] = "logged_in"
        row["identity"] = _detect_identity(res.get("data"))
        row["recovery"] = "none"
        return row

    clf = site_classify.classify_response(
        int(res.get("status") or 0),
        None,
        body_text=str(res.get("reason") or res.get("error") or ""),
    )
    fclass = str(res.get("failure_class") or clf.category)
    if fclass in ("auth_required", "waf_challenge"):
        row["status"] = "not_logged_in"
    elif res.get("error") and "requires" in str(res["error"]):
        row["status"] = "unknown"
    else:
        row["status"] = "error"
    row["reason"] = str(res.get("reason") or res.get("error") or fclass)
    row["recovery"] = _recovery_hint(adapter, row["status"])
    return row


def auth_status(
    sites: list[str] | None = None,
    *,
    full: bool = False,
    max_workers: int = 4,
    timeout_s: float = 8.0,
    sites_dir: Path | str | None = None,
    bg_fetch_fn: Callable[..., dict[str, Any]] | None = None,
    tab_fetch_fn: Callable[..., dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Concurrently check auth health across installed auth-requiring sites with bounded workers and timeout."""
    adapters = hf.list_adapters(sites_dir=sites_dir)
    wanted = {str(s).strip() for s in (sites or []) if str(s).strip()}
    targets = [
        a for a in adapters
        if _site_requires_auth(a) and (not wanted or a.get("site") in wanted or a.get("domain") in wanted)
    ]
    if not targets:
        return []

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(targets)))) as pool:
        future_map = {
            pool.submit(
                _probe_single_site,
                adapter,
                full=full,
                sites_dir=sites_dir,
                bg_fetch_fn=bg_fetch_fn,
                tab_fetch_fn=tab_fetch_fn,
            ): adapter
            for adapter in targets
        }
        try:
            for fut in as_completed(future_map, timeout=timeout_s):
                adapter = future_map[fut]
                try:
                    results.append(fut.result(timeout=0.1))
                except (OSError, RuntimeError, ValueError) as exc:
                    results.append({
                        "site": adapter.get("site"),
                        "domain": adapter.get("domain"),
                        "status": "error",
                        "identity": None,
                        "reason": str(exc),
                        "recovery": _recovery_hint(adapter, "error"),
                    })
        except FutureTimeoutError:
            for fut, adapter in future_map.items():
                if not fut.done():
                    fut.cancel()
                    results.append({
                        "site": adapter.get("site"),
                        "domain": adapter.get("domain"),
                        "status": "error",
                        "identity": None,
                        "reason": f"Auth probe timed out after {timeout_s}s",
                        "recovery": _recovery_hint(adapter, "error"),
                    })

    results.sort(key=lambda r: str(r.get("site") or r.get("domain") or ""))
    return results


def auth_refresh(
    sites: list[str] | None = None,
    *,
    force: bool = False,
    interval_s: float = AUTH_REFRESH_INTERVAL_S,
    now: float | None = None,
    sites_dir: Path | str | None = None,
    bg_fetch_fn: Callable[..., dict[str, Any]] | None = None,
    tab_fetch_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Proactively touch active authenticated sessions at most once per 24h to keep sliding cookies warm."""
    cur_ts = float(now if now is not None else time.time())
    state = _load_refresh_state()
    adapters = hf.list_adapters(sites_dir=sites_dir)
    wanted = {str(s).strip() for s in (sites or []) if str(s).strip()}
    targets = [
        a for a in adapters
        if _site_requires_auth(a) and (not wanted or a.get("site") in wanted or a.get("domain") in wanted)
    ]

    refreshed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for adapter in targets:
        domain = str(adapter.get("domain") or "")
        last = state.get(domain)
        if not force and last is not None and (cur_ts - last) < interval_s:
            skipped.append({
                "site": adapter.get("site"),
                "domain": domain,
                "reason": "throttled (<24h since last refresh)",
                "next_refresh_in_s": round(interval_s - (cur_ts - last), 1),
            })
            continue
        row = _probe_single_site(
            adapter,
            full=True,
            sites_dir=sites_dir,
            bg_fetch_fn=bg_fetch_fn,
            tab_fetch_fn=tab_fetch_fn,
        )
        refreshed.append(row)
        if row["status"] == "logged_in":
            state[domain] = cur_ts

    _save_refresh_state(state)
    return {"ok": True, "refreshed": refreshed, "skipped": skipped}
