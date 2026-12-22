#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Controlled CAPTCHA detection/handoff benchmark for Faster Mac Use.

This intentionally uses local synthetic widgets. It measures detection quality,
handoff latency, resume latency, and agent-output token cost without bypassing
or solving third-party CAPTCHAs.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import statistics
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402

try:
    import tiktoken
    ENC = tiktoken.get_encoding("o200k_base")
except Exception:  # pragma: no cover - optional benchmark dependency
    ENC = None


def tok(text: str) -> int:
    if not text:
        return 0
    if ENC is not None:
        return len(ENC.encode(text))
    return max(1, len(text) // 4)


def shell(body: str, script: str = "") -> str:
    return "<!doctype html><html><head><title>CAPTCHA benchmark fixture</title></head><body><main>" + body + script + "</main></body></html>"


def frame(src: str, width: int = 304, height: int = 78, title: str = "") -> str:
    t = f' title="{title}"' if title else ""
    return f'<iframe src="{src}"{t} style="width:{width}px;height:{height}px;border:0"></iframe>'


def response(name: str, value: str = "") -> str:
    # Textarea initial values are contents, not a value attribute.
    return f'<textarea name="{name}" class="{name}" style="display:none">{value}</textarea>'


RECAPTCHA_FRAME = frame("https://www.google.com/recaptcha/api2/anchor?k=fixture&size=explicit")
HCAPTCHA_FRAME = frame("https://newassets.hcaptcha.com/captcha/v1/fixture")
TURNSTILE_FRAME = frame("https://challenges.cloudflare.com/turnstile/v0/fixture", 300, 65)
ARKOSE_FRAME = frame("https://client-api.arkoselabs.com/fc/a/?key=fixture", 300, 90)


@dataclass
class Fixture:
    name: str
    html: str
    expected_detected: bool
    expected_kind: str = ""
    expected_solved: bool = False
    note: str = ""
    path: str = ""


FIXTURES: list[Fixture] = [
    Fixture("recaptcha_checkbox", shell(RECAPTCHA_FRAME + response("g-recaptcha-response")), True, "recaptcha", False),
    Fixture("recaptcha_solved", shell(RECAPTCHA_FRAME + response("g-recaptcha-response", "TOKEN_1234567890")), True, "recaptcha", True),
    Fixture("hcaptcha_checkbox", shell(HCAPTCHA_FRAME + response("h-captcha-response")), True, "hcaptcha", False),
    Fixture("hcaptcha_solved", shell(HCAPTCHA_FRAME + response("h-captcha-response", "TOKEN_1234567890")), True, "hcaptcha", True),
    Fixture("turnstile_widget", shell(TURNSTILE_FRAME + response("cf-turnstile-response")), True, "cloudflare_turnstile", False),
    Fixture("turnstile_solved", shell(TURNSTILE_FRAME + response("cf-turnstile-response", "TOKEN_1234567890")), True, "cloudflare_turnstile", True),
    Fixture("arkose_widget", shell(ARKOSE_FRAME), True, "funcaptcha", False),
    Fixture("geetest_widget", shell('<div id="geetest_widget" style="width:300px;height:80px">Geetest widget</div>'), True, "geetest", False),
    Fixture("friendly_captcha", shell('<frc-captcha style="display:block;width:300px;height:80px"></frc-captcha><input type="hidden" name="frc-captcha-solution">'), True, "friendly_captcha", False),
    Fixture("friendly_captcha_v2_solved", shell('<frc-captcha style="display:block;width:300px;height:80px"></frc-captcha><input type="hidden" name="frc-captcha-response" value="TOKEN_1234567890">'), True, "friendly_captcha", True),
    Fixture("mtcaptcha", shell('<div class="mtcaptcha" style="width:300px;height:80px"><div>MTCaptcha widget</div></div><input type="hidden" name="mtcaptcha-verifiedtoken">'), True, "mtcaptcha", False),
    Fixture("datadome", shell(frame("https://captcha.datadome.co/captcha/?initialCid=fixture", 300, 150)), True, "datadome", False),
    Fixture("datadome_captcha_delivery", shell(frame("https://ct.captcha-delivery.com/captcha/?initialCid=fixture", 300, 150)), True, "datadome", False),
    Fixture("aws_waf", shell(frame("https://awswaf.com/captcha/fixture", 300, 120)), True, "aws_waf", False),
    Fixture("generic_iframe", shell(frame("https://widgets.example.com/captcha/index.html", 300, 80, "Verify you are human")), True, "captcha_widget", False),
    Fixture("custom_image_captcha", shell('<img src="/captcha-image.png" alt="CAPTCHA challenge" style="width:240px;height:70px"><input name="captcha_answer" aria-label="CAPTCHA answer">'), True, "captcha_widget", False),
    Fixture("captcha_interstitial", shell('<h1>Security check</h1><p>Complete the security check.</p><input name="captcha_answer">'), True, "captcha_interstitial", False, path="/captcha"),
    Fixture("turnstile_closed_shadow", shell('<div style="width:300px;height:65px"><div style="width:300px;height:65px">' + response("cf-turnstile-response") + '</div></div>'), True, "cloudflare_turnstile", False),
    Fixture("cloudflare_interstitial_managed", '<!doctype html><html><head><title>Just a moment...</title></head><body><h1>Performing security verification</h1><div style="width:300px;height:65px"><input type="hidden" name="cf-turnstile-response"></div></body></html>', True, "cloudflare_challenge", False, path="/cf2"),
    Fixture("cloudflare_interstitial", '<!doctype html><html><head><title>Just a moment...</title></head><body><div id="challenge-running">Challenge running</div></body></html>', True, "cloudflare_challenge", False, path="/cf"),
    Fixture("normal_form", shell('<h1>Contact</h1><input name="email"><button>Submit</button>'), False, note="clean negative control"),
    Fixture("article_mentions_captcha", shell('<article><h1>Why accessibility matters</h1><p>Some sites ask users to verify you are human. This article explains the usability tradeoff in detail.</p><a href="/more">Read more</a><a href="/share">Share</a><a href="/comments">Comments</a></article>'), False, note="prose mention must not become a handoff"),
    Fixture("invisible_recaptcha", shell(frame("https://www.google.com/recaptcha/api2/anchor?k=fixture&size=invisible")), False, note="invisible/v3 scoring is not a visible blocking challenge"),
    Fixture("hidden_recaptcha_container", shell('<div class="g-recaptcha" style="display:none"></div>'), False),
    Fixture("empty_recaptcha_container", shell('<div class="g-recaptcha" data-sitekey="fixture" style="width:304px;height:78px"></div>'), False, note="unrendered placeholder is not yet a blocking widget"),
    Fixture("empty_turnstile_container", shell('<div class="cf-turnstile" data-sitekey="fixture" style="width:300px;height:65px"></div>'), False),
    Fixture("solver_vendor_branding", shell('<img src="https://2captcha.com/dist/web/assets/twocaptcha-logo-X.svg" alt="2captcha" style="width:120px;height:32px"><img src="/assets/python-Y.svg" style="width:24px;height:24px">'), False),
    Fixture("empty_mtcaptcha_container", shell('<div class="mtcaptcha" data-sitekey="fixture" style="width:300px;height:80px"></div>'), False),
    Fixture("small_recaptcha_badge", shell(frame("https://www.google.com/recaptcha/api2/anchor?k=fixture&size=compact", 80, 40)), False, note="small badge/invisible affordance must not pause automation"),
    Fixture("heavy_dom_negative", shell(''.join(f'<div class="row"><input name="field_{i}"><span>ordinary form row {i}</span></div>' for i in range(250))), False, note="large DOM negative control"),
    Fixture("ordinary_video_iframe", shell(frame("https://www.youtube.com/embed/fixture", 560, 315, "Video player")), False),
]


@dataclass
class CaseResult:
    name: str
    expected_detected: bool
    detected: bool
    expected_kind: str
    kind: str
    expected_solved: bool
    solved: bool
    correct: bool
    cold_ms: float
    median_ms: float
    p95_ms: float
    status_json_tokens: int
    agent_output_tokens: int
    note: str = ""


def extract_eval_json(out: str) -> tuple[dict[str, Any], str]:
    line = next((line[2:] for line in out.splitlines() if line.startswith("> {")), "")
    if not line:
        return {"detected": False, "kind": "", "solved": False}, ""
    try:
        data = json.loads(line)
        if isinstance(data, dict):
            return data, line
    except json.JSONDecodeError:
        pass
    return {"detected": False, "kind": "", "solved": False}, line


class FixtureServer:
    def __init__(self, routes: dict[str, str]):
        routes = dict(routes)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = routes.get(self.path.split("?", 1)[0])
                if body is None:
                    self.send_error(404)
                    return
                data = body.encode("utf-8")
                self.send_response(200)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt, *args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def run_case(rt: FasterMacUseRuntime, fixture: Fixture, url: str, repeat: int) -> CaseResult:
    samples: list[float] = []
    status: dict[str, Any] = {}
    status_line = ""
    output = ""
    rt.execute({"reset": True})
    for i in range(repeat):
        req: dict[str, Any] = {"mode": "headless", "steps": [{"op": "captchaStatus"}]}
        if i == 0:
            req["url"] = url
        t0 = time.perf_counter()
        output = rt.execute(req)
        samples.append((time.perf_counter() - t0) * 1000.0)
        status, status_line = extract_eval_json(output)
    kind = str(status.get("kind") or "")
    detected = bool(status.get("detected"))
    solved = bool(status.get("solved"))
    correct = (
        detected == fixture.expected_detected
        and (not fixture.expected_detected or kind == fixture.expected_kind)
        and (not fixture.expected_detected or solved == fixture.expected_solved)
    )
    warm_samples = samples[1:] or samples
    return CaseResult(
        name=fixture.name,
        expected_detected=fixture.expected_detected,
        detected=detected,
        expected_kind=fixture.expected_kind,
        kind=kind,
        expected_solved=fixture.expected_solved,
        solved=solved,
        correct=correct,
        cold_ms=round(samples[0], 2),
        median_ms=round(statistics.median(warm_samples), 2),
        p95_ms=round(max(warm_samples), 2),
        status_json_tokens=tok(status_line),
        agent_output_tokens=tok(output),
        note=fixture.note,
    )


def run_handoff_benchmarks(rt: FasterMacUseRuntime, tmp: Path) -> dict[str, Any]:
    solve_ms = 300
    clear_page = tmp / "captcha_clearing.html"
    clear_page.write_text(shell(
        RECAPTCHA_FRAME + response("g-recaptcha-response") + '<div id="done"></div>',
        f"""<script>
setTimeout(() => {{
  document.querySelector('[name="g-recaptcha-response"]').value = 'TOKEN_1234567890';
  document.getElementById('done').textContent = 'HANDOFF_FIXTURE_CLEARED';
}}, {solve_ms});
</script>""",
    ), encoding="utf-8")
    rt.execute({"reset": True})
    t0 = time.perf_counter()
    clear_out = rt.execute({
        "mode": "headless",
        "url": clear_page.resolve().as_uri(),
        "steps": [{"op": "waitForCaptchaClear", "timeoutMs": 3000}, {"op": "waitFor", "text": "HANDOFF_FIXTURE_CLEARED", "timeoutMs": 1000}],
    })
    clear_wall_ms = (time.perf_counter() - t0) * 1000.0

    blocked_page = tmp / "captcha_blocked.html"
    blocked_page.write_text(shell(RECAPTCHA_FRAME + response("g-recaptcha-response")), encoding="utf-8")
    rt.execute({"reset": True})
    t0 = time.perf_counter()
    block_out = rt.execute({
        "mode": "headless",
        "url": blocked_page.resolve().as_uri(),
        "steps": [{"op": "waitFor", "text": "never appears", "timeoutMs": 5000}],
    })
    block_wall_ms = (time.perf_counter() - t0) * 1000.0

    rt.execute({"reset": True})
    t0 = time.perf_counter()
    auto_out = rt.execute({
        "mode": "headless",
        "url": clear_page.resolve().as_uri(),
        "steps": [{"op": "waitFor", "text": "HANDOFF_FIXTURE_CLEARED", "timeoutMs": 1500, "captchaHandoff": True}],
    })
    auto_wall_ms = (time.perf_counter() - t0) * 1000.0

    clean_page = tmp / "clean.html"
    clean_page.write_text(shell('<button id="ready">Ready</button>'), encoding="utf-8")
    rt.execute({"reset": True})
    t0 = time.perf_counter()
    no_cap_out = rt.execute({
        "mode": "headless",
        "url": clean_page.resolve().as_uri(),
        "steps": [{"op": "waitForCaptchaClear", "timeoutMs": 1000}],
    })
    no_cap_wall_ms = (time.perf_counter() - t0) * 1000.0

    return {
        "clearing_fixture": {
            "wall_ms": round(clear_wall_ms, 2),
            "scripted_solve_ms": solve_ms,
            "output_tokens": tok(clear_out),
            "success": "HANDOFF_FIXTURE_CLEARED" in clear_out and "! errors:" not in clear_out,
        },
        "auto_handoff_fixture": {
            "wall_ms": round(auto_wall_ms, 2),
            "scripted_solve_ms": solve_ms,
            "output_tokens": tok(auto_out),
            "success": "HANDOFF_FIXTURE_CLEARED" in auto_out and "! errors:" not in auto_out,
        },
        "ordinary_wait_fastfail": {
            "wall_ms": round(block_wall_ms, 2),
            "output_tokens": tok(block_out),
            "success": "CAPTCHA still unsolved" in block_out and block_wall_ms < 1500,
        },
        "no_captcha_control": {
            "wall_ms": round(no_cap_wall_ms, 2),
            "output_tokens": tok(no_cap_out),
            "success": "! errors:" not in no_cap_out,
        },
    }


def markdown_report(summary: dict[str, Any]) -> str:
    lines = [
        "# CAPTCHA benchmark",
        "",
        f"- accuracy: **{summary['accuracy']:.1%}** ({summary['correct_cases']}/{summary['total_cases']})",
        f"- false positives: **{summary['false_positives']}**; false negatives: **{summary['false_negatives']}**",
        f"- median status latency: **{summary['median_status_ms']:.1f} ms**; p95: **{summary['p95_status_ms']:.1f} ms**",
        f"- median structured-status tokens: **{summary['median_status_tokens']:.1f}** (positive {summary['positive_status_tokens']:.1f}, negative {summary['negative_status_tokens']:.1f}); median full agent-output tokens: **{summary['median_output_tokens']:.1f}** (positive {summary['positive_output_tokens']:.1f}, negative {summary['negative_output_tokens']:.1f})",
        f"- budgets: **{'pass' if all(row['passed'] for row in summary['budgets'].values()) else 'FAIL'}** " + "(" + ", ".join(f"{k}<={v['limit']}" for k, v in summary['budgets'].items()) + ")",
        "",
        "| case | expected | actual | correct | median ms | status tok | output tok | note |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | --- |",
    ]
    for c in summary["cases"]:
        expected = c["expected_kind"] if c["expected_detected"] else "none"
        actual = c["kind"] if c["detected"] else "none"
        if c["detected"]:
            actual += "/solved" if c["solved"] else "/unsolved"
        lines.append(f"| {c['name']} | {expected} | {actual} | {'yes' if c['correct'] else 'NO'} | {c['median_ms']:.1f} | {c['status_json_tokens']} | {c['agent_output_tokens']} | {c['note']} |")
    lines.extend(["", "## Handoff timing", "", "| scenario | wall ms | output tokens | success |", "| --- | ---: | ---: | --- |"])
    for name, row in summary["handoff"].items():
        lines.append(f"| {name} | {row['wall_ms']:.1f} | {row['output_tokens']} | {'yes' if row['success'] else 'NO'} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--json-out", type=Path)
    ap.add_argument("--md-out", type=Path)
    ap.add_argument("--strict", action="store_true", help="exit nonzero on any incorrect fixture or failed handoff benchmark")
    args = ap.parse_args()

    rt = FasterMacUseRuntime()
    try:
        with tempfile.TemporaryDirectory(prefix="fmu-captcha-bench-") as td:
            tmp = Path(td)
            routes: dict[str, str] = {}
            paths: dict[str, str] = {}
            for fixture in FIXTURES:
                path = fixture.path or f"/{fixture.name}.html"
                routes[path] = fixture.html
                paths[fixture.name] = path
            server = FixtureServer(routes)
            try:
                cases = [
                    run_case(rt, fixture, server.url(paths[fixture.name]), max(1, args.repeat))
                    for fixture in FIXTURES
                ]
            finally:
                server.close()
            handoff = run_handoff_benchmarks(rt, tmp)
    finally:
        rt.shutdown()

    total = len(cases)
    correct = sum(1 for c in cases if c.correct)
    fp_count = sum(1 for c in cases if c.detected and not c.expected_detected)
    fn_count = sum(1 for c in cases if not c.detected and c.expected_detected)
    lat = [c.median_ms for c in cases]
    stat_tokens = [c.status_json_tokens for c in cases]
    out_tokens = [c.agent_output_tokens for c in cases]
    pos_cases = [c for c in cases if c.expected_detected]
    neg_cases = [c for c in cases if not c.expected_detected]
    pos_status_tokens = [c.status_json_tokens for c in pos_cases]
    neg_status_tokens = [c.status_json_tokens for c in neg_cases]
    pos_output_tokens = [c.agent_output_tokens for c in pos_cases]
    neg_output_tokens = [c.agent_output_tokens for c in neg_cases]
    budgets = {
        "median_status_ms": {"limit": 80.0, "actual": round(statistics.median(lat), 2)},
        "positive_status_tokens": {"limit": 90, "actual": round(statistics.median(pos_status_tokens), 2)},
        "negative_status_tokens": {"limit": 60, "actual": round(statistics.median(neg_status_tokens), 2)},
        "positive_output_tokens": {"limit": 150, "actual": round(statistics.median(pos_output_tokens), 2)},
        "negative_output_tokens": {"limit": 120, "actual": round(statistics.median(neg_output_tokens), 2)},
        "clearing_fixture_ms": {"limit": 1500.0, "actual": handoff["clearing_fixture"]["wall_ms"]},
        "auto_handoff_fixture_ms": {"limit": 1500.0, "actual": handoff["auto_handoff_fixture"]["wall_ms"]},
        "ordinary_wait_fastfail_ms": {"limit": 1500.0, "actual": handoff["ordinary_wait_fastfail"]["wall_ms"]},
    }
    for row in budgets.values():
        row["passed"] = row["actual"] <= row["limit"]

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "accuracy": correct / total if total else 0.0,
        "correct_cases": correct,
        "total_cases": total,
        "false_positives": fp_count,
        "false_negatives": fn_count,
        "median_status_ms": round(statistics.median(lat), 2),
        "p95_status_ms": round(sorted(lat)[max(0, int(len(lat) * 0.95) - 1)], 2),
        "median_status_tokens": round(statistics.median(stat_tokens), 2),
        "median_output_tokens": round(statistics.median(out_tokens), 2),
        "positive_status_tokens": round(statistics.median(pos_status_tokens), 2),
        "negative_status_tokens": round(statistics.median(neg_status_tokens), 2),
        "positive_output_tokens": round(statistics.median(pos_output_tokens), 2),
        "negative_output_tokens": round(statistics.median(neg_output_tokens), 2),
        "cases": [asdict(c) for c in cases],
        "handoff": handoff,
        "budgets": budgets,
    }
    report = markdown_report(summary)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(report, encoding="utf-8")
    print(report)
    ok = correct == total and all(row["success"] for row in handoff.values()) and all(row["passed"] for row in budgets.values())
    return 0 if ok or not args.strict else 1


if __name__ == "__main__":
    raise SystemExit(main())
