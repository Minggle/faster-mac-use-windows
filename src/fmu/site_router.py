# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[3.1] Goal-first unified routing + seamless Rung 0-5 fallback + transparent receipt.

Rungs:
  0: snapshot_cache  — local sealed snapshot within `max_age_ms` (<2ms)
  1: t1_http         — 0-tab curl_cffi HTTP/2
  2: t2_mv3_fetch    — 0-tab Chrome MV3 bg_fetch
  3: t3_page_webmcp  — warm-slot page_fetch / SPA Store Tap / WebMCP
  4: browser_cua     — background Chrome CUA (browser_engine.py)
  5: native_mac      — native macOS AX/GUI (mac_engine.py)

Never silently masks degradation: every response returns structured telemetry
`{rung, rung_name, initial_rung, fell_back, fallback_reason, attempted_rungs, ms, tokens_saved}`.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time
from typing import Any, Callable
from urllib.parse import urlparse

from fmu import headlessify as hf
from fmu.site_url_match import match_url

RUNG_NAMES: dict[int, str] = {
    0: "snapshot_cache",
    1: "t1_http",
    2: "t2_mv3_fetch",
    3: "t3_page_webmcp",
    4: "browser_cua",
    5: "native_mac",
}

_TIER_TO_RUNG: dict[str, int] = {
    "http": 1,
    "mv3_fetch": 2,
    "page_fetch": 3,
    "spa_tap": 3,
    "webmcp": 3,
    "dom_macro": 4,
}

_BROWSER_ONLY_KEYWORDS = frozenset({
    "click", "screenshot", "drag", "hover", "upload", "fill", "submit",
    "login", "captcha", "canvas", "scroll", "dialog", "checkout",
})

_NATIVE_ONLY_KEYWORDS = frozenset({
    "macos", "finder", "calculator", "notes", "terminal", "xcode", "system_dialog",
})

_WORD_RE = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


def match_action_for_goal(adapter: dict[str, Any], goal: str) -> str | None:
    """Resolve an action from a natural-language goal via token overlap & sibling matching."""
    actions = adapter.get("actions")
    if not isinstance(actions, dict) or not actions:
        return None
    clean_goal = goal.strip()
    if not clean_goal:
        return hf.select_default_read_action(adapter)
    if clean_goal in actions:
        return clean_goal
    goal_toks = _tokens(clean_goal)
    if not goal_toks:
        return hf.select_default_read_action(adapter)

    scored: list[tuple[int, str]] = []
    for name, spec in actions.items():
        if not isinstance(spec, dict):
            continue
        blob = " ".join([
            str(name),
            str(spec.get("description") or ""),
            str((spec.get("request") or {}).get("url") or ""),
            " ".join(str(k) for k in (spec.get("args") or {})),
        ])
        overlap = len(goal_toks & _tokens(blob))
        if overlap == 0:
            continue
        score = overlap * 10
        if str(spec.get("side_effect") or "read").lower() == "read":
            score += 3
        if spec.get("verified"):
            score += 2
        scored.append((-score, str(name)))
    if scored:
        scored.sort()
        return scored[0][1]
    return hf.select_default_read_action(adapter)


def _estimate_tokens(data: Any) -> int:
    encoded = json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data
    return max(1, (len(encoded) + 3) // 4)


def _make_receipt(
    *,
    ok: bool,
    rung: int,
    initial_rung: int,
    attempted: list[dict[str, Any]],
    fallback_reason: str,
    started: float,
    data: Any = None,
    baseline_tokens: int = 2500,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ms = round((time.perf_counter() - started) * 1000.0, 2)
    est = _estimate_tokens(data) if data is not None else 0
    tokens_saved = max(0, baseline_tokens - est) if (ok and rung <= 3) else 0
    out: dict[str, Any] = {
        "ok": ok,
        "rung": rung,
        "rung_name": RUNG_NAMES.get(rung, f"rung_{rung}"),
        "initial_rung": initial_rung,
        "fell_back": rung > initial_rung,
        "fallback_reason": fallback_reason if rung > initial_rung or not ok else "",
        "attempted_rungs": attempted,
        "ms": ms,
        "est_tokens": est,
        "tokens_saved": tokens_saved,
    }
    if data is not None:
        out["data"] = data
    if extra:
        out.update(extra)
    return out


def route_goal(
    target: str,
    goal: str = "",
    *,
    action: str = "",
    args: dict[str, Any] | None = None,
    max_age_ms: int = 0,
    max_chars: int = 16000,
    sites_dir: Path | str | None = None,
    bg_fetch_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    tab_fetch_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    webmcp_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    browser_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    mac_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    allow_browser_fallback: bool = True,
    confirm_write: bool = False,
) -> dict[str, Any]:
    """Route a URL or site slug + goal across Rungs 0..5 with transparent fallback."""
    t0 = time.perf_counter()
    attempted: list[dict[str, Any]] = []
    call_args = dict(args or {})
    goal_toks = _tokens(goal)

    # Explicit native macOS target or capability keyword -> start at Rung 5
    is_url = target.startswith(("http://", "https://"))
    if (not is_url and goal_toks & _NATIVE_ONLY_KEYWORDS) or (mac_fn is not None and not is_url and not hf.load_adapter(target, sites_dir=sites_dir) and "." not in target):
        if mac_fn is None:
            return _make_receipt(
                ok=False, rung=5, initial_rung=5, attempted=attempted,
                fallback_reason="native_mac_unavailable", started=t0,
                extra={"error": "Native macOS runner unavailable"},
            )
        mres = mac_fn(target, goal, call_args)
        attempted.append({"rung": 5, "name": RUNG_NAMES[5], "ok": bool(mres.get("ok"))})
        return _make_receipt(
            ok=bool(mres.get("ok")), rung=5, initial_rung=5, attempted=attempted,
            fallback_reason=str(mres.get("error") or ""), started=t0, data=mres.get("data"),
            extra={k: v for k, v in mres.items() if k not in ("ok", "data")},
        )

    # Browser-only interactive steps bypass headless HTTP rungs cleanly
    if goal_toks & _BROWSER_ONLY_KEYWORDS:
        if browser_fn is None:
            return _make_receipt(
                ok=False, rung=4, initial_rung=4, attempted=attempted,
                fallback_reason="browser_only_step_without_browser_runner", started=t0,
                extra={"error": "Goal requires interactive browser CUA runner"},
            )
        bres = browser_fn(target, goal, call_args)
        attempted.append({"rung": 4, "name": RUNG_NAMES[4], "ok": bool(bres.get("ok"))})
        return _make_receipt(
            ok=bool(bres.get("ok")), rung=4, initial_rung=4, attempted=attempted,
            fallback_reason=str(bres.get("error") or ""), started=t0, data=bres.get("data"),
            extra={k: v for k, v in bres.items() if k not in ("ok", "data")},
        )

    # Resolve adapter + action via URL reverse matcher first, then domain/slug lookup
    adapter: dict[str, Any] | None = None
    resolved_action = action
    matched_template = ""
    if is_url:
        url_matches = match_url(target, sites_dir=sites_dir)
        if url_matches:
            top = url_matches[0]
            adapter = hf.load_adapter(top.site, sites_dir=sites_dir)
            if not resolved_action:
                resolved_action = top.action
            for k, v in top.args.items():
                call_args.setdefault(k, v)
            matched_template = top.template
        if adapter is None:
            host = urlparse(target).hostname or ""
            adapter = hf.load_adapter(host, sites_dir=sites_dir)
    else:
        adapter = hf.load_adapter(target, sites_dir=sites_dir)

    if adapter is not None and not resolved_action:
        resolved_action = match_action_for_goal(adapter, goal) or ""

    action_spec = (adapter.get("actions") or {}).get(resolved_action) if (adapter and resolved_action) else None
    last_reason = ""
    primary_rung = (
        _TIER_TO_RUNG.get(str((action_spec or {}).get("tier") or "http").lower(), 1) if action_spec else 4
    )
    initial_rung = primary_rung

    # Rung 0: Cached snapshot
    if max_age_ms > 0 and adapter and resolved_action:
        from fmu.site_snapshots import get_cached_snapshot

        cached = get_cached_snapshot(adapter["site"], resolved_action, call_args, max_age_ms=max_age_ms)
        if cached is not None:
            attempted.append({"rung": 0, "name": RUNG_NAMES[0], "ok": True, "age_ms": cached["age_ms"]})
            return _make_receipt(
                ok=True, rung=0, initial_rung=0, attempted=attempted,
                fallback_reason="", started=t0, data=cached["data"],
                extra={"site": adapter["site"], "action": resolved_action, "cached": True, "age_ms": cached["age_ms"]},
            )
        attempted.append({"rung": 0, "name": RUNG_NAMES[0], "ok": False, "reason": "cache_miss"})

    # Rungs 1 -> 2 -> 3 via Site2CLI adapter ladder
    if adapter and action_spec:
        start_tier = str(action_spec.get("tier") or "http").lower()
        rung_plan: list[tuple[int, str]] = []
        if start_tier == "http":
            rung_plan = [(1, "http"), (2, "mv3_fetch"), (3, "page_fetch")]
        elif start_tier == "mv3_fetch":
            rung_plan = [(2, "mv3_fetch"), (3, "page_fetch")]
        elif start_tier in ("page_fetch", "spa_tap", "webmcp"):
            rung_plan = [(3, start_tier)]

        for rung_id, tier_name in rung_plan:
            if tier_name == "mv3_fetch" and bg_fetch_fn is None:
                last_reason = "mv3_bridge_unavailable"
                attempted.append({"rung": rung_id, "name": RUNG_NAMES[rung_id], "ok": False, "reason": last_reason})
                continue
            if tier_name == "page_fetch" and tab_fetch_fn is None:
                last_reason = "page_fetch_unavailable"
                attempted.append({"rung": rung_id, "name": RUNG_NAMES[rung_id], "ok": False, "reason": last_reason})
                continue
            res = hf._run_site_action_once(
                adapter, resolved_action, call_args,
                tier=tier_name, confirm_write=confirm_write, raw=False,
                bg_fetch_fn=bg_fetch_fn, tab_fetch_fn=tab_fetch_fn, macro_fn=None,
                max_chars=max_chars,
            )
            if res.get("ok"):
                if max_age_ms > 0:
                    from fmu.site_snapshots import put_snapshot
                    put_snapshot(adapter["site"], resolved_action, call_args, res.get("data"))
                attempted.append({"rung": rung_id, "name": RUNG_NAMES[rung_id], "ok": True, "ms": res.get("ms", 0)})
                extra: dict[str, Any] = {
                    "site": adapter["site"],
                    "domain": adapter["domain"],
                    "action": resolved_action,
                    "tier": tier_name,
                    "status": res.get("status", 200),
                    "output_truncated": res.get("output_truncated", False),
                }
                if matched_template:
                    extra["matched_template"] = matched_template
                if res.get("result_id"):
                    extra["result_id"] = res["result_id"]
                if res.get("other_fields"):
                    extra["other_fields"] = res["other_fields"]
                return _make_receipt(
                    ok=True, rung=rung_id, initial_rung=initial_rung, attempted=attempted,
                    fallback_reason=last_reason, started=t0, data=res.get("data"), extra=extra,
                )
            if res.get("requires_confirmation"):
                attempted.append({"rung": rung_id, "name": RUNG_NAMES[rung_id], "ok": False, "reason": "requires_confirmation"})
                return _make_receipt(
                    ok=False, rung=rung_id, initial_rung=initial_rung, attempted=attempted,
                    fallback_reason="requires_confirmation", started=t0, extra=res,
                )
            last_reason = str(res.get("failure_class") or res.get("reason") or res.get("error") or f"rung_{rung_id}_failed")
            attempted.append({"rung": rung_id, "name": RUNG_NAMES[rung_id], "ok": False, "reason": last_reason})
    elif is_url:
        last_reason = "no_matching_adapter"

    # Rung 3 WebMCP fallback if runner provided
    if webmcp_fn is not None and is_url:
        wres = webmcp_fn(target, goal or resolved_action, call_args)
        if wres.get("ok"):
            attempted.append({"rung": 3, "name": RUNG_NAMES[3], "ok": True, "via": "webmcp"})
            return _make_receipt(
                ok=True, rung=3, initial_rung=initial_rung, attempted=attempted,
                fallback_reason=last_reason, started=t0, data=wres.get("data"),
                extra={"via": "webmcp", "tool": wres.get("tool")},
            )
        last_reason = str(wres.get("error") or last_reason or "webmcp_unavailable")
        attempted.append({"rung": 3, "name": RUNG_NAMES[3], "ok": False, "reason": last_reason})

    # Rung 4: Background Chrome CUA fallback
    if allow_browser_fallback and browser_fn is not None:
        nav_target = target if is_url else (f"https://{adapter['domain']}" if adapter else target)
        bres = browser_fn(nav_target, goal or resolved_action, call_args)
        attempted.append({"rung": 4, "name": RUNG_NAMES[4], "ok": bool(bres.get("ok"))})
        if bres.get("ok"):
            return _make_receipt(
                ok=True, rung=4, initial_rung=initial_rung, attempted=attempted,
                fallback_reason=last_reason or "escalated_to_browser", started=t0,
                data=bres.get("data"),
                extra={k: v for k, v in bres.items() if k not in ("ok", "data")},
            )
        last_reason = str(bres.get("error") or last_reason or "browser_cua_failed")

    # Rung 5: Native macOS fallback
    if mac_fn is not None:
        mres = mac_fn(target, goal or resolved_action, call_args)
        attempted.append({"rung": 5, "name": RUNG_NAMES[5], "ok": bool(mres.get("ok"))})
        if mres.get("ok"):
            return _make_receipt(
                ok=True, rung=5, initial_rung=initial_rung, attempted=attempted,
                fallback_reason=last_reason or "escalated_to_native", started=t0,
                data=mres.get("data"),
                extra={k: v for k, v in mres.items() if k not in ("ok", "data")},
            )
        last_reason = str(mres.get("error") or last_reason or "native_mac_failed")

    final_rung = attempted[-1]["rung"] if attempted else initial_rung
    return _make_receipt(
        ok=False, rung=final_rung, initial_rung=initial_rung, attempted=attempted,
        fallback_reason=last_reason or "all_rungs_exhausted", started=t0,
        extra={"error": last_reason or "No capable rung succeeded"},
    )
