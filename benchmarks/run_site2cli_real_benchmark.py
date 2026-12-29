#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Opt-in live Site2CLI smoke benchmark for five public read-only endpoints.

The benchmark deliberately requires ``--live``. It records one real response,
compiles it into an isolated adapter directory, replays the compiled action,
and reports latency and response-character/token reduction. Reddit bot blocks
are recorded as a classified failure instead of being hidden as a transport
error. No login, write, checkout, or tab selection is performed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

from fmu import headlessify as hf
from fmu import site_classify
from fmu.site_compiler import compile_samples


SITES: tuple[dict[str, Any], ...] = (
    {
        "name": "hn_algolia",
        "url": "https://hn.algolia.com/api/v1/search",
        "method": "GET",
        "headers": {"Accept": "application/json"},
    },
    {
        "name": "wikipedia",
        "url": "https://en.wikipedia.org/api/rest_v1/page/summary/Python_(programming_language)",
        "method": "GET",
        "headers": {"Accept": "application/json"},
    },
    {
        "name": "github",
        "url": "https://api.github.com/repos/lifan-builds/faster-mac-use",
        "method": "GET",
        "headers": {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    },
    {
        "name": "pypi",
        "url": "https://pypi.org/pypi/requests/json",
        "method": "GET",
        "headers": {"Accept": "application/json"},
    },
    {
        "name": "reddit",
        "url": "https://www.reddit.com/r/programming/.json?limit=5",
        "method": "GET",
        "headers": {"Accept": "application/json", "User-Agent": "fmu-site2cli-benchmark/1.0"},
    },
)


def _request(site: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    result = hf.execute_http_tier1(
        site["url"], method=site["method"], headers=site.get("headers"), body=site.get("body")
    )
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return result


def _tab_status() -> tuple[str, int | None]:
    cmd = [str(Path(__file__).resolve().parents[1] / "bin" / "fmu"), "tabs", "status", "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"tab_status_error: {exc}", None
    raw = (proc.stdout or proc.stderr).strip()
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw, None
    tabs = parsed.get("tabs") if isinstance(parsed, dict) else None
    if isinstance(tabs, list):
        audit = [tab for tab in tabs if "audit" in json.dumps(tab, ensure_ascii=False).lower()]
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True), len(audit)
    return json.dumps(parsed, ensure_ascii=False, sort_keys=True), 0


def _has_meaningful_data(data: Any) -> bool:
    if data is None:
        return False
    if isinstance(data, dict):
        return any(v not in (None, "", [], {}) for v in data.values())
    if isinstance(data, list):
        return any(_has_meaningful_data(item) for item in data)
    return bool(data)


def run(*, sites_dir: Path) -> dict[str, Any]:
    sites_dir.mkdir(parents=True, exist_ok=True)
    os.environ["FMU_SITES_DIR"] = str(sites_dir)
    rows: list[dict[str, Any]] = []
    for site in SITES:
        observed = _request(site)
        status = int(observed.get("status") or 0)
        payload = observed.get("json")
        body_text = str(observed.get("body") or "")
        if payload is None and body_text.lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(body_text)
            except ValueError:
                payload = None
        raw_chars = len(json.dumps(payload, ensure_ascii=False)) if payload is not None else len(body_text)
        classify = site_classify.classify_response(
            status, payload, headers=observed.get("headers") or {}, body_text=body_text,
            content_type=str(observed.get("contentType") or ""),
            contract={"status": 200, "content_type": "json"},
        )
        compiled = None
        replay = {"ok": False, "reason": "not compiled"}
        if 200 <= status < 300 and payload is not None:
            event = {
                "url": site["url"], "method": site["method"], "status": status,
                "mime_type": str(observed.get("contentType") or "application/json"),
                "request_headers": site.get("headers") or {}, "request_body": site.get("body"),
                "response_json": payload, "ms": observed.get("ms"), "resource_type": "fetch",
            }
            try:
                compiled_sites = compile_samples([event], name=None)
                compiled = next(iter(compiled_sites.values()))
                hf.save_adapter(compiled, sites_dir=sites_dir, merge=False)
                action_name, action = next(iter(compiled["actions"].items()))
                replay_started = time.perf_counter()
                replay = hf.run_site_action(compiled["domain"], action_name, sites_dir=sites_dir)
                replay["elapsed_ms"] = round((time.perf_counter() - replay_started) * 1000, 2)
            except (OSError, RuntimeError, ValueError) as exc:
                replay = {"ok": False, "reason": f"compile/replay: {exc}"}
        projected = replay.get("data") if replay.get("ok") else None
        meaningful = _has_meaningful_data(projected) if replay.get("ok") else False
        passed = bool(replay.get("ok")) and meaningful
        projected_chars = len(json.dumps(projected, ensure_ascii=False)) if projected is not None else raw_chars
        rows.append({
            "site": site["name"], "url": site["url"], "status": status,
            "classification": classify.category, "pass": passed,
            "latency_ms": replay.get("elapsed_ms", observed.get("elapsed_ms")),
            "raw_chars": raw_chars, "projected_chars": projected_chars,
            "char_savings": max(0, raw_chars - projected_chars),
            "token_savings": max(0, (raw_chars - projected_chars + 3) // 4),
            "reason": replay.get("reason") or ("" if passed else ("empty projected payload" if replay.get("ok") else classify.reason)),
        })
    tab_output, leaked = _tab_status()
    return {"sites": rows, "passed": sum(row["pass"] for row in rows), "total": len(rows),
            "pass_rate": sum(row["pass"] for row in rows) / len(rows),
            "leaked_audit_tabs": leaked, "tabs_status": tab_output}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Confirm that public network calls are intended")
    parser.add_argument("--sites-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not args.live:
        parser.error("live network benchmark requires --live")
    with tempfile.TemporaryDirectory(prefix="fmu-site2cli-") as temp:
        result = run(sites_dir=args.sites_dir or Path(temp) / "sites")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] >= 4 and result["leaked_audit_tabs"] in (0, None) else 1


if __name__ == "__main__":
    raise SystemExit(main())
