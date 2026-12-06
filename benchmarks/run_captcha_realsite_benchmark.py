#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Real-website CAPTCHA solve-rate benchmark on the production surface.

Drives the warm daemon + MV3 extension in the user's real visible Chrome
against public, real-scored CAPTCHA demo pages (Google, Cloudflare, hCaptcha
and solver-vendor demos). Each trial opens a fresh agent tab, waits for the
widget, records detection, runs the autonomous solveCaptcha pipeline, and
reports solve rate, method mix, latency, and agent-visible output tokens.

  python3 benchmarks/run_captcha_realsite_benchmark.py --trials 3 [--only recaptcha]
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
FMU_BIN = ROOT / "bin" / "fmu"
RESULTS = ROOT / "benchmarks" / "results"

SITES: list[tuple[str, str, str]] = [
    ("recaptcha", "google-demo", "https://www.google.com/recaptcha/api2/demo"),
    ("recaptcha", "appspot-demo", "https://recaptcha-demo.appspot.com/recaptcha-v2-checkbox.php"),
    ("recaptcha", "2captcha-demo", "https://2captcha.com/demo/recaptcha-v2"),
    ("recaptcha", "nopecha-demo", "https://nopecha.com/demo/recaptcha"),
    ("recaptcha", "patrickhlauke", "https://patrickhlauke.github.io/recaptcha/"),
    ("turnstile", "2captcha-turnstile", "https://2captcha.com/demo/cloudflare-turnstile"),
    ("turnstile", "seleniumbase-turnstile", "https://seleniumbase.io/apps/turnstile"),
    ("turnstile", "nopecha-turnstile", "https://nopecha.com/demo/cloudflare"),
    ("turnstile", "peet-turnstile", "https://peet.ws/turnstile-test/non-interactive.html"),
    ("turnstile", "2captcha-cf-challenge", "https://2captcha.com/demo/cloudflare-turnstile-challenge"),
    ("turnstile", "nopecha-turnstile-widget", "https://nopecha.com/demo/turnstile"),
    ("hcaptcha", "hcaptcha-demo", "https://accounts.hcaptcha.com/demo"),
    ("hcaptcha", "nopecha-hcaptcha", "https://nopecha.com/demo/hcaptcha"),
]
WIDGET_READY = (
    "!!document.querySelector(\"iframe[src*='recaptcha/api2/anchor'],iframe[src*='recaptcha/enterprise/anchor'],"
    "iframe[src*='hcaptcha.com'],iframe[src*='challenges.cloudflare.com'],.cf-turnstile iframe,[name='cf-turnstile-response']\")"
)


def fmu(payload: dict, timeout: float) -> str:
    proc = subprocess.run([str(FMU_BIN), json.dumps(payload)], capture_output=True, text=True, timeout=timeout)
    return (proc.stdout or "") + (proc.stderr or "")


def tokens(text: str) -> int:
    try:
        import tiktoken

        return len(tiktoken.get_encoding("o200k_base").encode(text))
    except ImportError:
        return max(1, len(text) // 4)


def trial(kind: str, url: str, session: str) -> dict:
    t0 = time.monotonic()
    out = fmu(
        {
            "agent": "realbench",
            "session": session,
            "steps": [
                {"op": "open", "url": url},
                {"op": "waitFor", "ms": 12000, "expr": WIDGET_READY, "optional": True, "captchaHandoff": False},
                {"op": "wait", "ms": 1500},
                {"op": "captchaStatus"},
                {"op": "eval", "expr": "'TITLE:' + document.title"},
                {"op": "solveCaptcha", "timeoutMs": 175000 if kind == "recaptcha" else 45000, "optional": True},
                {"op": "captchaStatus"},
            ],
        },
        timeout=260,
    )
    statuses = [json.loads(m) for m in re.findall(r"^> (\{\"detected\".*\})$", out, re.M)]
    solve = re.search(r"solveCaptcha: (solved via (\S+)|unsolved) in ([\d.]+)ms(?: — (.*))?", out) or re.search(
        r"solveCaptcha: (unsolved) after ([\d.]+)ms(?: — (.*))?", out
    )
    before = statuses[0] if statuses else {}
    after = statuses[-1] if len(statuses) > 1 else {}
    row = {
        "detected": before.get("kind") or ("none" if before else "no-status"),
        "solved": bool(after.get("solved")) or bool(before.get("solved")) or not after.get("humanRequired", True),
        "method": "",
        "ms": round((time.monotonic() - t0) * 1000, 1),
        "detail": "",
        "output_tokens": tokens(out),
    }
    if solve:
        g = solve.groups()
        if g[0].startswith("solved"):
            row.update(method=g[1], solve_ms=float(g[2]))
        else:
            row.update(method="unsolved", solve_ms=float(g[1] if len(g) == 3 else g[2]), detail=(g[-1] or "")[:200])
    if not before.get("detected"):
        title = (re.search(r"^> TITLE:(.*)$", out, re.M) or [None, ""])[1]
        blocked = title.startswith(("Attention Required!", "Access denied", "Just a moment"))
        row.update(method="site-blocked" if blocked else "no-widget", solved=False if blocked else row["solved"])
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=2)
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    for _ in range(30):
        if "connected=true" in fmu({"bridgeStatus": True}, timeout=20):
            break
        time.sleep(1.0)
    rows = []
    for kind, name, url in SITES:
        if args.only and kind not in args.only.split(",") and name not in args.only.split(","):
            continue
        for i in range(args.trials):
            session = f"realbench-{name}-{i}"
            try:
                row = trial(kind, url, session)
            except subprocess.TimeoutExpired:
                row = {"detected": "timeout", "solved": False, "method": "timeout", "ms": 260000.0, "detail": "", "output_tokens": 0}
            finally:
                fmu({"closeAgentTabs": {"all": True, "force": True}, "agent": "realbench"}, timeout=20)
            row.update(kind=kind, site=name, trial=i)
            rows.append(row)
            print(json.dumps(row), flush=True)
            time.sleep(2.0)
    rendered = [r for r in rows if r["method"] not in ("no-widget", "site-blocked", "timeout")]
    from fmu.captcha_solver import get_solver_config
    from fmu.captcha_vision import vision_available

    solver = get_solver_config() or {}
    summary = {
        "trials": len(rows),
        "rendered": len(rendered),
        "solved": sum(r["solved"] for r in rendered),
        "solver_service": solver.get("provider", "none"),
        "local_vision": vision_available(),
    }
    by_kind = {}
    for kind in sorted({r["kind"] for r in rows}):
        ks = [r for r in rendered if r["kind"] == kind]
        solved_ms = [r.get("solve_ms", r["ms"]) for r in ks if r["solved"]]
        by_kind[kind] = {
            "rendered": len(ks),
            "solved": sum(r["solved"] for r in ks),
            "median_solve_ms": round(statistics.median(solved_ms), 1) if solved_ms else None,
            "methods": {m: sum(r["method"] == m for r in ks) for m in sorted({r["method"] for r in ks})},
            "median_output_tokens": statistics.median([r["output_tokens"] for r in ks]) if ks else None,
        }
    summary["by_kind"] = by_kind
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "latest_captcha_realsite_benchmark.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    md = [
        "# Real-site CAPTCHA benchmark",
        "",
        f"- solver service: **{summary['solver_service']}**; local vision: **{'on' if summary['local_vision'] else 'off'}**",
        f"- rendered challenges solved: **{summary['solved']}/{summary['rendered']}** ({len(rows)} trials)",
        "",
        "| kind | solved | median solve ms | methods | median output tokens |",
        "| --- | ---: | ---: | --- | ---: |",
    ]
    for kind, k in by_kind.items():
        methods = ", ".join(f"{m} {n}" for m, n in k["methods"].items())
        md.append(f"| {kind} | {k['solved']}/{k['rendered']} | {k['median_solve_ms'] or '-'} | {methods} | {k['median_output_tokens'] or '-'} |")
    md += ["", "| site | trial | detected | method | ms | detail |", "| --- | ---: | --- | --- | ---: | --- |"]
    md += [f"| {r['site']} | {r['trial']} | {r['detected']} | {r['method']} | {r.get('solve_ms', r['ms'])} | {r['detail'][:60]} |" for r in rows]
    (RESULTS / "latest_captcha_realsite_benchmark.md").write_text("\n".join(md) + "\n")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
