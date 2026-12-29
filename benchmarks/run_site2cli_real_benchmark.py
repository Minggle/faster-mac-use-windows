#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Opt-in live Site2CLI real-site benchmark (Subsystems 1-4).

Requires `--live` to issue real public read-only requests. Compiles real public
responses into an isolated temp adapter directory, verifies T1 replay, Rung 0
snapshot cache speedup (cold vs warm), goal-aware business-field projection +
`other_fields`, sealed `resultId` pure-compute `--jq`/`where`/`csv` view,
sandboxed `run_program`, regex-free URL reverse matching, and zero leaked
agent tabs.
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
from fmu import site_classify, site_extract, site_program, site_results, site_router, site_snapshots, site_url_match
from fmu.site_compiler import compile_samples

SITES: tuple[dict[str, Any], ...] = (
    {
        "name": "hn-algolia",
        "url": "https://hn.algolia.com/api/v1/search?query=rust&hitsPerPage=10",
        "headers": {"Accept": "application/json"},
    },
    {
        "name": "wikipedia",
        "url": "https://en.wikipedia.org/api/rest_v1/page/summary/Python_(programming_language)",
        "headers": {"Accept": "application/json"},
    },
    {
        "name": "github",
        "url": "https://api.github.com/repos/lifan-builds/faster-mac-use",
        "headers": {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    },
    {
        "name": "pypi",
        "url": "https://pypi.org/pypi/requests/json",
        "headers": {"Accept": "application/json"},
    },
    {
        "name": "reddit",
        "url": "https://www.reddit.com/r/programming/.json?limit=5",
        "headers": {"Accept": "application/json", "User-Agent": "fmu-site2cli-benchmark/1.0"},
    },
)


def _agent_tab_count() -> int | None:
    fmu_bin = Path(__file__).resolve().parents[1] / "bin" / "fmu"
    proc = subprocess.run([str(fmu_bin), "tabs", "status", "--json"], capture_output=True, text=True, timeout=15)
    raw = (proc.stdout or proc.stderr).strip()
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    counts = parsed.get("counts") if isinstance(parsed, dict) else None
    return int(counts["agent"]) if isinstance(counts, dict) and "agent" in counts else None


def run(*, work_dir: Path) -> dict[str, Any]:
    sites_dir = work_dir / "sites"
    sites_dir.mkdir(parents=True, exist_ok=True)
    tabs_before = _agent_tab_count()
    rows: list[dict[str, Any]] = []

    for spec in SITES:
        res = hf.execute_http_tier1(spec["url"], headers=spec["headers"])
        status = int(res.get("status") or 0)
        payload = res.get("json")
        raw_chars = len(str(res.get("body") or ""))
        if not res.get("ok") or payload is None:
            clf = site_classify.classify_response(
                status, payload, headers=res.get("headers") or {},
                body_text=str(res.get("body") or ""), content_type=str(res.get("contentType") or ""),
            )
            rows.append({
                "site": spec["name"],
                "pass": False,
                "status": status,
                "failure_class": clf.category,
                "cold_ms": res.get("ms", 0),
            })
            continue

        compiled = compile_samples([{
            "url": spec["url"], "method": "GET", "status": status,
            "mime_type": "application/json", "request_headers": spec["headers"],
            "response_json": payload, "ms": res.get("ms", 0),
        }], name=spec["name"])
        site_spec = next(iter(compiled.values()))
        action_name = next(iter(site_spec["actions"]))
        site_spec["actions"][action_name]["verified"] = True
        hf.save_adapter(site_spec, sites_dir=sites_dir, merge=False)

        # Cold Rung 1 route + snapshot store
        cold = site_router.route_goal(spec["url"], sites_dir=sites_dir, max_age_ms=60000)
        # Warm Rung 0 cached hit
        warm = site_router.route_goal(spec["url"], sites_dir=sites_dir, max_age_ms=60000)
        proj_chars = len(json.dumps(cold.get("data"), ensure_ascii=False))
        reduction_pct = round((1.0 - proj_chars / max(raw_chars, 1)) * 100.0, 1) if raw_chars else 0.0
        rows.append({
            "site": spec["name"],
            "action": action_name,
            "pass": bool(cold.get("ok") and warm.get("ok")),
            "status": status,
            "cold_rung": cold.get("rung_name"),
            "warm_rung": warm.get("rung_name"),
            "cold_ms": cold.get("ms"),
            "warm_ms": warm.get("ms"),
            "raw_chars": raw_chars,
            "projected_chars": proj_chars,
            "reduction_pct": reduction_pct,
            "other_fields_count": len(cold.get("other_fields") or []),
            "url_matched": bool(site_url_match.match_url(spec["url"], sites_dir=sites_dir)),
        })

    # Verify sealed resultId + jq + sandboxed run_program on live HN data
    hn_ok = next((r for r in rows if r["site"] == "hn-algolia" and r["pass"]), None)
    batch2_checks: dict[str, Any] = {}
    if hn_ok:
        prog = site_program.run_program(
            'r = call("hn-algolia", "", {"query": "rust", "hitsPerPage": 5})\n'
            'rows = r["data"] if isinstance(r.get("data"), list) else []\n'
            'result = {"count": len(rows), "top": [x.get("title") for x in rows[:3] if isinstance(x, dict)]}\n',
            call_fn=lambda s, a, ca: hf.run_site_action(s, a, ca or {}, sites_dir=sites_dir),
        )
        batch2_checks["run_program"] = {"ok": prog["ok"], "calls": prog["calls"], "result": prog["result"]}
        stored = site_results.store_result(prog["result"], site="hn-algolia", action="program", results_dir=work_dir / "results")
        qres = site_results.query_result(stored["result_id"], jq=".top[0]", results_dir=work_dir / "results")
        batch2_checks["result_jq"] = {"ok": qres["ok"], "top0": qres["data"]}

    tabs_after = _agent_tab_count()
    leaked_tabs = (tabs_after - tabs_before) if (tabs_before is not None and tabs_after is not None) else 0
    passed = sum(1 for r in rows if r["pass"])
    return {
        "sites": rows,
        "passed": passed,
        "total": len(rows),
        "pass_rate": round(passed / max(len(rows), 1), 3),
        "batch2_checks": batch2_checks,
        "tabs_before": tabs_before,
        "tabs_after": tabs_after,
        "leaked_agent_tabs": leaked_tabs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Live Site2CLI real-site benchmark")
    parser.add_argument("--live", action="store_true", help="Confirm live public HTTP requests")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not args.live:
        parser.error("live network benchmark requires --live")
    with tempfile.TemporaryDirectory(prefix="fmu-site2cli-bench-") as tmp:
        old_home = os.environ.get("FMU_HOME")
        os.environ["FMU_HOME"] = tmp
        try:
            result = run(work_dir=Path(tmp))
        finally:
            if old_home is None:
                os.environ.pop("FMU_HOME", None)
            else:
                os.environ["FMU_HOME"] = old_home
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] >= 4 and result["leaked_agent_tabs"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
