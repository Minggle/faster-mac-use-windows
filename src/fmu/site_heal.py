# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Verified self-healing for Site2CLI adapters:
- [2.2] Browserless static HTML + JS bundle rescan (`rescan_action`)
- [2.3] Write-protected background-Chrome recapture (`ReadGuard` / `WriteGuard` + `becameWrite` abort)
- [2.4] Verify-before-commit atomic swap + versioned `.history/` heal log + `revert_heal` + cooldown
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

from fmu import headlessify as hf
from fmu import site_classify

MAX_RESCAN_BUNDLES = 40
DEFAULT_HEAL_COOLDOWN_S = 300.0
MAX_CONSECUTIVE_FAILURES = 2

_SCRIPT_SRC_RE = re.compile(r"<script\b[^>]*\bsrc\s*=\s*['\"]([^'\"]+)['\"]", re.I)
_NEXT_BUILD_ID_RE = re.compile(r'"buildId"\s*:\s*"([A-Za-z0-9_-]{6,64})"|/_next/data/([A-Za-z0-9_-]{6,64})/')
_VERSION_SEG_RE = re.compile(r"(/v)(\d+)(/)")
_SHA256_RE = re.compile(r"\b([0-9a-f]{64})\b")
_API_KEY_LIT_RE = re.compile(
    r"""(?:x-api-key|api[_-]?key|client[_-]?id|app[_-]?key|public[_-]?key)['"]?\s*[:=]\s*['"]([A-Za-z0-9._-]{12,64})['"]""",
    re.I,
)
_READ_ALLOWED_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


# --- [2.4] History, Cooldown, Verify-Before-Commit & Rollback ------------------------------------

def history_dir(domain: str, *, sites_dir: Path | str | None = None) -> Path:
    sdir = hf.get_sites_dir(sites_dir)
    dom = hf.normalize_domain(domain) or hf.site_slug(domain)
    hdir = sdir / ".history" / dom
    hdir.mkdir(parents=True, exist_ok=True)
    return hdir


def _cooldown_file(domain: str, *, sites_dir: Path | str | None = None) -> Path:
    return history_dir(domain, sites_dir=sites_dir) / "cooldown.json"


def check_heal_cooldown(
    domain: str,
    action: str | None = None,
    *,
    sites_dir: Path | str | None = None,
    cooldown_s: float = DEFAULT_HEAL_COOLDOWN_S,
    now: float | None = None,
) -> dict[str, Any]:
    """Return cooldown state so permanently broken endpoints cannot thrash self-healing."""
    cfile = _cooldown_file(domain, sites_dir=sites_dir)
    if not cfile.is_file():
        return {"cooling_down": False, "failures": 0, "remaining_s": 0.0}
    try:
        state = json.loads(cfile.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"cooling_down": False, "failures": 0, "remaining_s": 0.0}
    key = action or "__site__"
    entry = state.get(key) if isinstance(state, dict) else None
    if not isinstance(entry, dict):
        return {"cooling_down": False, "failures": 0, "remaining_s": 0.0}
    failures = int(entry.get("failures") or 0)
    last_ts = float(entry.get("last_failed_at") or 0.0)
    cur = now if now is not None else time.time()
    elapsed = cur - last_ts
    if failures >= MAX_CONSECUTIVE_FAILURES and elapsed < cooldown_s:
        return {"cooling_down": True, "failures": failures, "remaining_s": round(cooldown_s - elapsed, 1)}
    return {"cooling_down": False, "failures": failures, "remaining_s": 0.0}


def record_heal_outcome(
    domain: str,
    action: str | None,
    *,
    succeeded: bool,
    sites_dir: Path | str | None = None,
    now: float | None = None,
) -> None:
    cfile = _cooldown_file(domain, sites_dir=sites_dir)
    try:
        state = json.loads(cfile.read_text(encoding="utf-8")) if cfile.is_file() else {}
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    key = action or "__site__"
    if succeeded:
        state.pop(key, None)
    else:
        prev = state.get(key) if isinstance(state.get(key), dict) else {}
        state[key] = {
            "failures": int(prev.get("failures") or 0) + 1,
            "last_failed_at": float(now if now is not None else time.time()),
        }
    hf._write_private_text(cfile, json.dumps(state, indent=2) + "\n")


def append_heal_log(
    domain: str,
    entry: dict[str, Any],
    *,
    sites_dir: Path | str | None = None,
) -> Path:
    hdir = history_dir(domain, sites_dir=sites_dir)
    log_path = hdir / "heal_log.jsonl"
    record = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **entry}
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return log_path


def list_heal_history(domain: str, *, sites_dir: Path | str | None = None) -> list[dict[str, Any]]:
    hdir = history_dir(domain, sites_dir=sites_dir)
    log_path = hdir / "heal_log.jsonl"
    if not log_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return entries


def verify_and_commit_adapter(
    adapter: dict[str, Any],
    action_name: str,
    candidate_action: dict[str, Any],
    *,
    reason: str,
    level: str,
    example_args: dict[str, Any] | None = None,
    verify_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    sites_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Verify candidate action against failure classifier + shape baseline BEFORE atomic commit and history archival."""
    domain = hf.normalize_domain(adapter.get("domain"))
    if not domain:
        raise ValueError("Adapter requires a valid domain")

    clean_cand = copy.deepcopy(candidate_action)
    merged_adapter = copy.deepcopy({k: v for k, v in adapter.items() if not str(k).startswith("_")})
    merged_adapter.setdefault("actions", {})[action_name] = clean_cand

    violations = hf.audit_adapter_for_secrets(merged_adapter)
    if violations:
        return {"ok": False, "committed": False, "reason": "Secret audit failed: " + "; ".join(violations[:3])}

    if callable(verify_fn):
        vres = verify_fn(clean_cand, dict(example_args or {}))
        status = int(vres.get("status") or 0)
        payload = vres.get("json")
        if payload is None and isinstance(vres.get("body"), str) and vres["body"].lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(vres["body"])
            except ValueError:
                payload = None
        baseline_shape = ((adapter.get("actions") or {}).get(action_name) or {}).get("contract", {}).get("shape_baseline")
        clf = site_classify.classify_response(
            status,
            payload,
            headers=vres.get("headers") or {},
            body_text=str(vres.get("body") or ""),
            content_type=str(vres.get("contentType") or vres.get("content_type") or ""),
            contract=clean_cand.get("contract"),
            baseline_shape=baseline_shape,
        )
        if clf.category != "ok":
            return {
                "ok": False,
                "committed": False,
                "classification": clf.to_dict(),
                "reason": f"Candidate verification rejected ({clf.category}): {clf.reason}",
            }

    # Archive previous adapter snapshot into ~/.fmu/sites/.history/<domain>/ before atomic swap
    sdir = hf.get_sites_dir(sites_dir)
    raw_path = adapter.get("_path")
    active_path = Path(raw_path) if raw_path and Path(raw_path).is_file() else (sdir / f"{domain}.yaml")
    snapshot_path: Path | None = None
    if active_path.is_file():
        hdir = history_dir(domain, sites_dir=sdir)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
        safe_reason = re.sub(r"[^a-zA-Z0-9_-]+", "_", reason)[:32] or "heal"
        snapshot_path = hdir / f"{stamp}_{safe_reason}.yaml"
        if active_path.suffix.lower() == ".json":
            snap_text = hf._dump_adapter_text({k: v for k, v in adapter.items() if not str(k).startswith("_")})
        else:
            snap_text = active_path.read_text(encoding="utf-8")
        hf._write_private_text(snapshot_path, snap_text)

    saved_path = hf.save_adapter(merged_adapter, sites_dir=sdir, merge=False, backup=active_path.is_file())
    append_heal_log(
        domain,
        {
            "event": "commit",
            "action": action_name,
            "level": level,
            "reason": reason,
            "previous_snapshot": str(snapshot_path) if snapshot_path else None,
            "adapter_path": str(saved_path),
        },
        sites_dir=sdir,
    )
    record_heal_outcome(domain, action_name, succeeded=True, sites_dir=sdir)
    return {
        "ok": True,
        "committed": True,
        "domain": domain,
        "action": action_name,
        "level": level,
        "saved_path": str(saved_path),
        "previous_snapshot": str(snapshot_path) if snapshot_path else None,
    }


def revert_heal(
    site: str,
    action: str | None = None,
    *,
    sites_dir: Path | str | None = None,
) -> dict[str, Any]:
    """One-command rollback (`fmu site revert <site> [action]`) restoring the most recent archived pre-heal snapshot."""
    sdir = hf.get_sites_dir(sites_dir)
    current = hf.load_adapter(site, sites_dir=sdir)
    domain = hf.normalize_domain(current["domain"]) if current else hf.normalize_domain(site)
    hdir = history_dir(domain, sites_dir=sdir)

    snapshots = sorted(
        (p for p in hdir.iterdir() if p.is_file() and p.suffix == ".yaml"),
        key=lambda p: p.name,
        reverse=True,
    )
    if not snapshots:
        bak = sdir / f"{domain}.yaml.bak"
        if not bak.is_file():
            return {"ok": False, "error": f"No heal history snapshot found for '{site}'"}
        prev_path = bak
    else:
        prev_path = snapshots[0]

    prev_adapter = hf._parse_adapter_text(prev_path.read_text(encoding="utf-8"), suffix=".yaml")
    if action:
        if current is None:
            return {"ok": False, "error": f"Active adapter not found for '{site}'"}
        prev_actions = prev_adapter.get("actions") or {}
        if action not in prev_actions:
            return {"ok": False, "error": f"Action '{action}' not found in snapshot {prev_path.name}"}
        restored = {k: v for k, v in current.items() if not str(k).startswith("_")}
        restored["actions"] = {**restored.get("actions", {}), action: prev_actions[action]}
    else:
        restored = prev_adapter

    saved = hf.save_adapter(restored, sites_dir=sdir, merge=False, backup=False)
    append_heal_log(
        domain,
        {"event": "revert", "action": action, "restored_from": str(prev_path), "adapter_path": str(saved)},
        sites_dir=sdir,
    )
    return {
        "ok": True,
        "domain": domain,
        "action": action,
        "restored_from": str(prev_path),
        "saved_path": str(saved),
    }


# --- [2.2] Browserless Static HTML + JS Bundle Rescan Self-Healing -------------------------------

def _extract_script_urls(html_text: str, base_url: str, max_bundles: int = MAX_RESCAN_BUNDLES) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for match in _SCRIPT_SRC_RE.finditer(html_text):
        src = match.group(1).strip()
        if not src or src.startswith(("data:", "javascript:")):
            continue
        full = urljoin(base_url, src)
        if full not in seen and full.startswith(("http://", "https://")):
            seen.add(full)
            urls.append(full)
            if len(urls) >= max_bundles:
                break
    return urls


def _find_rotated_gql_hash(bundle_text: str, operation_name: str, old_hash: str) -> str | None:
    if not operation_name:
        return None
    for m in re.finditer(re.escape(operation_name), bundle_text):
        window = bundle_text[max(0, m.start() - 320):min(len(bundle_text), m.end() + 320)]
        for hm in _SHA256_RE.finditer(window):
            cand = hm.group(1)
            if cand != old_hash:
                return cand
    return None


def _patch_candidate_from_corpus(
    action: dict[str, Any],
    html_text: str,
    bundle_texts: list[str],
) -> tuple[dict[str, Any], list[str]]:
    """Patch Next.js buildId, GraphQL persisted hashes, versioned API paths, and rotated public bundle keys."""
    cand = copy.deepcopy(action)
    req = cand.setdefault("request", {})
    url = str(req.get("url") or "")
    patches: list[str] = []
    corpus = html_text + "\n" + "\n".join(bundle_texts)

    # 1. Next.js buildId rotation (`/_next/data/<buildId>/...`)
    if "/_next/data/" in url:
        m_old = re.search(r"/_next/data/([^/]+)/", url)
        if m_old:
            old_bid = m_old.group(1)
            for m_new in _NEXT_BUILD_ID_RE.finditer(corpus):
                new_bid = m_new.group(1) or m_new.group(2)
                if new_bid and new_bid != old_bid:
                    req["url"] = url.replace(f"/_next/data/{old_bid}/", f"/_next/data/{new_bid}/", 1)
                    url = req["url"]
                    patches.append(f"nextjs_build_id:{old_bid}->{new_bid}")
                    break

    # 2. GraphQL persisted-query SHA256 hash rotation
    body = req.get("body")
    if isinstance(body, dict):
        op_name = str(body.get("operationName") or (cand.get("contract") or {}).get("operation_name") or "")
        ext = body.get("extensions")
        pq = ext.get("persistedQuery") if isinstance(ext, dict) else None
        if isinstance(pq, dict) and isinstance(pq.get("sha256Hash"), str):
            old_hash = pq["sha256Hash"]
            new_hash = _find_rotated_gql_hash(corpus, op_name, old_hash)
            if new_hash:
                pq["sha256Hash"] = new_hash
                patches.append(f"graphql_hash:{op_name}")
        elif isinstance(body.get("queryId"), str):
            old_qid = body["queryId"]
            new_qid = _find_rotated_gql_hash(corpus, op_name, old_qid)
            if new_qid:
                body["queryId"] = new_qid
                patches.append(f"graphql_query_id:{op_name}")

    # 3. Versioned API path shift (`/v1/` -> `/v2/` -> `/v3/`)
    m_ver = _VERSION_SEG_RE.search(url)
    if m_ver:
        parsed_u = urlparse(url)
        tail = parsed_u.path[m_ver.end():]
        old_ver = int(m_ver.group(2))
        if tail:
            # Look for the same endpoint suffix under a newer version in bundles
            ver_pat = re.compile(rf"/v(\d+)/{re.escape(tail.lstrip('/'))}")
            for mv in ver_pat.finditer(corpus):
                new_ver = int(mv.group(1))
                if new_ver != old_ver:
                    req["url"] = url.replace(f"/v{old_ver}/", f"/v{new_ver}/", 1)
                    url = req["url"]
                    patches.append(f"api_version:v{old_ver}->v{new_ver}")
                    break

    # 4. Rotated public static bundle keys in non-secret headers/query (e.g. client_id / public app_key)
    headers = req.get("headers")
    if isinstance(headers, dict):
        for hk, hv in list(headers.items()):
            if str(hk).lower() in ("x-client-id", "x-app-key", "x-public-key") and isinstance(hv, str):
                for km in _API_KEY_LIT_RE.finditer(corpus):
                    cand_key = km.group(1)
                    if cand_key and cand_key != hv:
                        headers[hk] = cand_key
                        patches.append(f"bundle_key:{hk}")
                        break

    return cand, patches


def rescan_site_action(
    adapter: dict[str, Any],
    action_name: str,
    *,
    page_url: str | None = None,
    example_args: dict[str, Any] | None = None,
    fetch_fn: Callable[[str], dict[str, Any]] | None = None,
    verify_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    max_bundles: int = MAX_RESCAN_BUNDLES,
) -> dict[str, Any]:
    """[2.2] Browserless static HTML + JS bundle rescan (0 tabs opened).

    Fetches target page HTML + up to 40 linked `<script>` bundles over plain HTTP,
    locates rotated buildId / GraphQL hashes / API path versions / bundle keys,
    patches candidate action in memory, and verifies via live replay.
    """
    action = (adapter.get("actions") or {}).get(action_name)
    if not isinstance(action, dict):
        return {"ok": False, "reason": f"Unknown action '{action_name}'"}
    if action.get("side_effect", "read") != "read":
        return {"ok": False, "reason": "Rescan refuses non-read actions"}

    domain = hf.normalize_domain(adapter.get("domain"))
    target_page = page_url or f"https://{domain}/"
    getter = fetch_fn or (lambda u: hf.execute_http_tier1(u, method="GET", timeout_s=10.0))

    html_res = getter(target_page)
    html_text = str(html_res.get("body") or "")
    if not html_text:
        return {"ok": False, "reason": f"Rescan failed to fetch HTML from {target_page}", "bundles_scanned": 0}

    script_urls = _extract_script_urls(html_text, target_page, max_bundles=max_bundles)
    bundle_texts: list[str] = []
    for su in script_urls:
        bres = getter(su)
        btext = str(bres.get("body") or "")
        if btext:
            bundle_texts.append(btext)

    candidate, patches = _patch_candidate_from_corpus(action, html_text, bundle_texts)
    if not patches:
        return {
            "ok": False,
            "reason": "No rotated buildId, GraphQL hash, versioned path, or bundle key found",
            "bundles_scanned": len(bundle_texts),
        }

    # Verify candidate via live replay before returning ok
    def _default_verify(cand_act: dict[str, Any], args_d: dict[str, Any]) -> dict[str, Any]:
        m, u, h, b, _ = hf._build_request_url_and_payload(cand_act, args_d)
        return hf.execute_http_tier1(u, method=m, headers=h, body=b)

    checker = verify_fn or _default_verify
    vres = checker(candidate, dict(example_args or {}))
    status = int(vres.get("status") or 0)
    payload = vres.get("json")
    if payload is None and isinstance(vres.get("body"), str) and vres["body"].lstrip().startswith(("{", "[")):
        try:
            payload = json.loads(vres["body"])
        except ValueError:
            payload = None
    clf = site_classify.classify_response(
        status,
        payload,
        headers=vres.get("headers") or {},
        body_text=str(vres.get("body") or ""),
        content_type=str(vres.get("contentType") or vres.get("content_type") or ""),
        contract=candidate.get("contract"),
    )
    if clf.category != "ok":
        return {
            "ok": False,
            "patches": patches,
            "bundles_scanned": len(bundle_texts),
            "classification": clf.to_dict(),
            "reason": f"Patched candidate failed verification ({clf.category}): {clf.reason}",
        }

    return {
        "ok": True,
        "level": "L1_rescan",
        "action": candidate,
        "patches": patches,
        "bundles_scanned": len(bundle_texts),
    }


# --- [2.3] Write-Protected Background-Chrome Recapture (`ReadGuard` / `WriteGuard` / `becameWrite`) --

class ReadGuard:
    """Request-boundary firewall for read-only recapture: aborts unexpected mutating methods."""

    def __init__(self, *, allow_graphql_queries: bool = True) -> None:
        self.allow_graphql_queries = allow_graphql_queries
        self.blocked: list[dict[str, str]] = []

    def check(self, method: str, url: str, body: Any = None) -> bool:
        m = str(method or "GET").upper()
        if m in _READ_ALLOWED_METHODS:
            return True
        if m == "POST" and self.allow_graphql_queries:
            parsed_body = body
            if isinstance(body, str) and body.lstrip().startswith("{"):
                try:
                    parsed_body = json.loads(body)
                except ValueError:
                    parsed_body = None
            if isinstance(parsed_body, dict):
                q = str(parsed_body.get("query") or "").lstrip()
                op = str(parsed_body.get("operationName") or "")
                if q.startswith("query") and "mutation" not in q[:120].lower():
                    return True
                if op and not re.search(r"(?:mutation|create|update|delete|write|remove|submit)", op, re.I) and not q:
                    return True
        self.blocked.append({"method": m, "url": str(url)})
        return False


class WriteGuard:
    """Explicit write-authorization gate preventing accidental state mutation during healing."""

    def __init__(self, *, allow_write: bool = False) -> None:
        self.allow_write = bool(allow_write)
        self.blocked: list[dict[str, str]] = []

    def check(self, method: str, url: str) -> bool:
        m = str(method or "GET").upper()
        if m in _READ_ALLOWED_METHODS or self.allow_write:
            return True
        self.blocked.append({"method": m, "url": str(url)})
        return False


def recapture_site_action(
    adapter: dict[str, Any],
    action_name: str,
    *,
    capture_fn: Callable[[str, dict[str, Any]], list[dict[str, Any]]],
    page_url: str | None = None,
    allow_write: bool = False,
) -> dict[str, Any]:
    """[2.3] Write-protected background-Chrome recapture with `readGuard`/`writeGuard` and `becameWrite` abort."""
    action = (adapter.get("actions") or {}).get(action_name)
    if not isinstance(action, dict):
        return {"ok": False, "reason": f"Unknown action '{action_name}'"}

    original_side_effect = str(action.get("side_effect") or "read").lower()
    domain = hf.normalize_domain(adapter.get("domain"))
    target_url = page_url or f"https://{domain}/"
    read_guard = ReadGuard()
    write_guard = WriteGuard(allow_write=allow_write)

    capture_opts = {
        "readGuard": original_side_effect == "read",
        "writeGuard": not allow_write,
        "includeBodies": True,
    }
    raw_records = capture_fn(target_url, capture_opts) or []
    old_path = urlparse(str((action.get("request") or {}).get("url") or "")).path

    # Detect `becameWrite`: previously read endpoint now observed as mutating write
    old_norm = old_path.rstrip("/")
    old_tail = old_norm.rsplit("/", 1)[-1] if old_norm else ""
    safe_records: list[dict[str, Any]] = []
    for rec in raw_records:
        m = str(rec.get("method") or "GET").upper()
        u = str(rec.get("url") or "")
        b = rec.get("request_body")
        rec_path = urlparse(u).path
        rec_norm = rec_path.rstrip("/")
        is_same_route = bool(
            old_path
            and (
                rec_norm == old_norm
                or (old_tail and (rec_norm == f"/{old_tail}" or rec_norm.endswith(f"/{old_tail}")))
            )
        )

        if original_side_effect == "read":
            if not read_guard.check(m, u, b):
                if is_same_route:
                    return {
                        "ok": False,
                        "became_write": True,
                        "blocked_writes": read_guard.blocked,
                        "reason": f"Endpoint became a mutating write ({m} {rec_path}); aborting heal safely",
                    }
                continue
        elif not write_guard.check(m, u):
            continue
        safe_records.append(rec)

    if not safe_records:
        return {
            "ok": False,
            "blocked_writes": read_guard.blocked or write_guard.blocked,
            "reason": "Recapture captured no eligible read-safe records",
        }

    from fmu.site_compiler import compile_samples

    compiled = compile_samples(safe_records, url=target_url)
    site_out = compiled.get(domain)
    if not site_out or not site_out.get("actions"):
        return {"ok": False, "reason": f"Recapture produced no candidate actions for {domain}"}

    # Prefer exact action name match, else first read action
    cand = site_out["actions"].get(action_name)
    if cand is None:
        cand = next((a for a in site_out["actions"].values() if a.get("side_effect") == "read"), None)
    if cand is None:
        return {
            "ok": False,
            "became_write": True,
            "reason": "Recaptured candidate is not read-only; aborting heal safely",
        }

    return {
        "ok": True,
        "level": "L3_recapture",
        "action": cand,
        "blocked_writes": read_guard.blocked,
    }
