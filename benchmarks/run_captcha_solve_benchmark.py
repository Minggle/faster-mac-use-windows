#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Autonomous CAPTCHA solve-rate benchmark for Faster Mac Use.

Unlike run_captcha_benchmark.py (synthetic detection fixtures), this measures
the real end-to-end solving pipeline in visible Chrome:

- soft-solve pass rate (trusted checkbox click) against real rendered widgets
- solve latency distribution
- escalation path coverage (which layer actually solved)

Scenarios:
  testkey  - local HTTP server with Google's official always-pass reCAPTCHA
             test key: verifies the mechanism end-to-end (expected ~100%).
  demo     - recaptcha-demo.appspot.com real risk-scored checkbox: the honest
             real-world soft-solve pass rate (no claims, just measurement).

Each trial uses a fresh visible-Chrome tab which is closed afterwards.
Trial counts stay modest on purpose: these endpoints are public demos, not
load-test targets.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

GOOGLE_TEST_SITEKEY = "6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ_MXjiZKhI"

TESTKEY_PAGE = """<!doctype html><html><head><title>solve bench</title>
<script src="https://www.google.com/recaptcha/api.js" async defer></script>
</head><body><main>
<div class="g-recaptcha" data-sitekey="{key}" data-callback="onDone"></div>
<div id="out">waiting</div>
<script>
function onDone(t) {{
  document.getElementById('out').textContent = 'solved token length ' + t.length;
}}
</script>
</main></body></html>"""

HCAPTCHA_TEST_SITEKEY = "10000000-ffff-ffff-ffff-000000000001"

HCAPTCHA_PAGE = """<!doctype html><html><head><title>hcaptcha solve bench</title>
<script src="https://js.hcaptcha.com/1/api.js" async defer></script>
</head><body><main>
<div class="h-captcha" data-sitekey="{key}" data-callback="onDone"></div>
<div id="out">waiting</div>
<script>
function onDone(t) {{
  document.getElementById('out').textContent = 'solved token length ' + t.length;
}}
</script>
</main></body></html>"""


class _FixtureServer:
    def __init__(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                tpl = HCAPTCHA_PAGE if self.path.startswith("/hcaptcha") else TESTKEY_PAGE
                key = HCAPTCHA_TEST_SITEKEY if self.path.startswith("/hcaptcha") else GOOGLE_TEST_SITEKEY
                body = tpl.replace("{key}", key).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def stop(self) -> None:
        self.server.shutdown()


FMU_BIN = ROOT / "bin" / "fmu"


def fmu(payload: dict[str, Any], timeout: float = 60.0) -> str:
    """Drive the production daemon surface — the MV3 extension bridge in real
    visible Chrome. In-process mode=chrome silently falls back to headless when
    user Chrome has no CDP debug port, which is not the production surface."""
    proc = subprocess.run(
        [str(FMU_BIN), json.dumps(payload)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return proc.stdout + proc.stderr


def run_trial(rt: Any, url: str, wait_text: str, timeout_ms: int, agent: str, trial_idx: int) -> dict[str, Any]:
    """One fresh-tab soft-solve trial through ordinary waitFor."""
    tab_id = f"solvebench-{agent}-{trial_idx}"
    t0 = time.perf_counter()
    out = ""
    try:
        fmu({
            "mode": "chrome",
            "session": tab_id,
            "url": url,
            "sessionName": "SolveBench",
            "agent": "solvebench",
            "steps": [{"op": "wait", "ms": 1500}],
        })
        t1 = time.perf_counter()
        out = fmu({
            "mode": "chrome",
            "session": tab_id,
            "agent": "solvebench",
            "steps": [
                {"op": "waitFor", "text": wait_text, "timeoutMs": timeout_ms},
                {"op": "captchaStatus"},
            ],
        }, timeout=timeout_ms / 1000.0 + 30.0)
        wall_ms = (time.perf_counter() - t1) * 1000.0
        solved = wait_text in out and "! errors:" not in out
        method = "unknown"
        if solved:
            # detect which layer solved: fast solves are checkbox clicks
            method = "checkbox-click" if wall_ms < 12000 else "late"
        return {
            "solved": solved,
            "wall_ms": round(wall_ms, 1),
            "method": method,
            "error": "" if solved else _first_error(out),
        }
    except Exception as exc:  # noqa: BLE001
        return {"solved": False, "wall_ms": round((time.perf_counter() - t0) * 1000.0, 1), "method": "", "error": str(exc)[:200]}
    finally:
        try:
            fmu({"closeAgentTabs": {"all": True}, "agent": "solvebench"}, timeout=15.0)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _first_error(out: str) -> str:
    for line in out.splitlines():
        if line.startswith("! errors:"):
            return line[:220]
    return out[:200]


def scenario_testkey(rt: Any, trials: int) -> dict[str, Any]:
    srv = _FixtureServer()
    try:
        rows = [
            run_trial(rt, f"{srv.base_url}/", "solved token length", 20000, "testkey", i)
            for i in range(trials)
        ]
    finally:
        srv.stop()
    return summarize("testkey_alwayspass", rows)


def scenario_hcaptcha(rt: Any, trials: int) -> dict[str, Any]:
    srv = _FixtureServer()
    try:
        rows = [
            run_trial(rt, f"{srv.base_url}/hcaptcha", "solved token length", 20000, "hcaptcha", i)
            for i in range(trials)
        ]
    finally:
        srv.stop()
    return summarize("hcaptcha_testkey_alwayspass", rows)


def scenario_demo(rt: Any, trials: int) -> dict[str, Any]:
    # Real risk-scored checkbox. Success signal: response token populated.
    url = "https://recaptcha-demo.appspot.com/recaptcha-v2-checkbox.php"
    rows = []
    for i in range(trials):
        tab_id = f"solvebench-demo-{i}"
        try:
            fmu({
                "mode": "chrome",
                "session": tab_id,
                "url": url,
                "sessionName": "SolveBench",
                "agent": "solvebench",
                "steps": [{"op": "wait", "ms": 1500}],
            })
            t1 = time.perf_counter()
            # Explicit solveCaptcha with a bounded budget; success = token in response field.
            out = fmu({
                "mode": "chrome",
                "session": tab_id,
                "agent": "solvebench",
                "steps": [
                    {"op": "solveCaptcha", "timeoutMs": 15000, "useSolver": False},
                    {"op": "captchaStatus"},
                ],
            }, timeout=60.0)
            wall_ms = (time.perf_counter() - t1) * 1000.0
            solved = '"solved":true' in out.replace(" ", "") or '"solved": true' in out
            rows.append({
                "solved": solved,
                "wall_ms": round(wall_ms, 1),
                "method": "checkbox-click" if solved and wall_ms < 12000 else "",
                "error": "" if solved else _first_error(out),
            })
        except Exception as exc:  # noqa: BLE001
            rows.append({"solved": False, "wall_ms": 0.0, "method": "", "error": str(exc)[:200]})
        finally:
            try:
                fmu({"closeAgentTabs": {"all": True}, "agent": "solvebench"}, timeout=15.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        time.sleep(2.0)  # polite spacing on a public demo endpoint
    return summarize("demo_real_scoring", rows)


def summarize(name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    solved = [r for r in rows if r["solved"]]
    lat = sorted(r["wall_ms"] for r in solved) or [0.0]
    return {
        "scenario": name,
        "trials": len(rows),
        "passed": len(solved),
        "pass_rate": round(len(solved) / max(1, len(rows)) * 100.0, 1),
        "median_solve_ms": round(statistics.median(lat), 1) if solved else None,
        "p90_solve_ms": round(lat[min(len(lat) - 1, int(len(lat) * 0.9))], 1) if solved else None,
        "methods": {m: sum(1 for r in solved if r["method"] == m) for m in {r["method"] for r in solved}},
        "errors": [r["error"] for r in rows if not r["solved"]][:5],
        "trials_detail": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=6)
    ap.add_argument("--scenarios", default="testkey,demo")
    ap.add_argument("--json-out", default=str(ROOT / "benchmarks" / "results" / "latest_captcha_solve_benchmark.json"))
    ap.add_argument("--md-out", default=str(ROOT / "benchmarks" / "results" / "latest_captcha_solve_benchmark.md"))
    args = ap.parse_args()

    results: list[dict[str, Any]] = []
    for sc in [s.strip() for s in args.scenarios.split(",") if s.strip()]:
        if sc == "testkey":
            results.append(scenario_testkey(None, args.trials))
        elif sc == "demo":
            results.append(scenario_demo(None, args.trials))
        elif sc == "hcaptcha":
            results.append(scenario_hcaptcha(None, args.trials))

    lines = ["# CAPTCHA solve-rate benchmark", ""]
    for r in results:
        lines.append(
            f"- **{r['scenario']}**: {r['passed']}/{r['trials']} passed "
            f"({r['pass_rate']}%), median {r['median_solve_ms']} ms, methods {r['methods']}"
        )
        for err in r["errors"]:
            lines.append(f"  - error: {err}")
    lines.append("")
    md = "\n".join(lines)
    print(md)

    Path(args.json_out).write_text(json.dumps({"results": results, "ts": time.time()}, indent=2), encoding="utf-8")
    Path(args.md_out).write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
