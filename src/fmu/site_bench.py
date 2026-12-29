# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""`fmu bench <site> [action]`: a self-proving Site2CLI scorecard against Browser-DOM and Vision baselines."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any
from xml.sax.saxutils import escape

from fmu import headlessify
from fmu.site_registry import install_hint, audit_adapter_for_secrets

VISION_SCREENSHOT_TOKENS = 1290
USAGE = "fmu bench <site> [action] [--arg NAME VALUE ...] [--runs 3] [--json] [--markdown] [--svg out.svg] [--no-dom]"


class SiteBenchError(ValueError):
    """A boundary error (unknown site, bad action or missing argument) with an actionable message."""


def _cookie_literals(node: Any) -> int:
    if isinstance(node, dict):
        return sum(
            (1 if "cookie" in str(key).lower() and value not in (None, "", [], {}) else 0) + _cookie_literals(value)
            for key, value in node.items()
        )
    if isinstance(node, list):
        return sum(_cookie_literals(child) for child in node)
    return 0


def _run_once(site: str, action: str, args: dict[str, Any], tier: str, sites_dir=None) -> dict[str, Any]:
    # Include adapter loading, rate limiting, transport and projection in wall time.
    start = time.perf_counter()
    if tier == "http":
        result = headlessify.run_site_action(site, action, args, sites_dir=sites_dir)
    else:
        from fmu.cli import execute_via_daemon

        raw = execute_via_daemon({"runSite": {"site": site, "action": action, "args": args}}, Path(__file__).resolve())
        if raw.startswith("Error:"):
            return {"ok": False, "reason": raw}
        result = json.loads(raw)
    result["ms"] = (time.perf_counter() - start) * 1000
    return result


def describe_learned(compiled, observations) -> dict[str, Any]:
    """Report only newly discovered actions, without replaying captured requests."""
    sites = []
    cookies = tokens = 0
    next_cmds = []
    for domain, adapter in compiled.items():
        slug = adapter["site"]
        cookies += _cookie_literals(adapter)
        tokens += len(headlessify.audit_adapter_for_secrets(adapter))
        actions = []
        for name, spec in adapter["actions"].items():
            needs = [k for k, v in spec["args"].items() if v.get("required") and "default" not in v]
            actions.append({"action": name, "tier": spec["tier"], "side_effect": spec["side_effect"],
                            "required": needs, **observations[domain, name]})
        sites.append({"site": slug, "domain": domain, "actions": actions})
        reads = [row for row in actions if row["side_effect"] == "read"]
        if reads:
            first = min(reads, key=lambda row: len(row["required"]))
            flags = "".join(f" --arg {k} VALUE" for k in first["required"])
            next_cmds.extend(f"fmu {cmd} {slug} {first['action']}{flags}" for cmd in ("site", "bench"))
    return {"sites": sites, "security": {"cookies_stored": cookies, "tokens_stored": tokens}, "next": next_cmds}


def render_learned(summary: dict[str, Any]) -> str:
    lines = []
    for site in summary["sites"]:
        lines.append(f"Learned {site['site']} ({site['domain']}): {len(site['actions'])} action(s)")
        for row in site["actions"]:
            note = " (write, confirmation required)" if row["side_effect"] != "read" else ""
            lines.append(f"  {row['action']:<24} {row['tier']:<10} {_fmt_ms(row['ms'])}  ~{row['est_tokens']} tok{note}")
    sec = summary["security"]
    lines.append(f"Security: {sec['cookies_stored']} cookies / {sec['tokens_stored']} tokens stored")
    if summary["next"]:
        lines.append("Next (copy-paste):")
        lines += [f"  {cmd}" for cmd in summary["next"]]
    return "\n".join(lines)


class _DomUnavailable(Exception):
    pass


def _dom_baseline(url: str, runs: int) -> dict[str, Any]:
    """Load the same URL in real headless Chromium and read the rendered body, the way a browser agent would."""
    from playwright.sync_api import Error as PlaywrightError, sync_playwright

    def visit(browser: Any) -> tuple[float, str]:
        t0 = time.perf_counter()
        page = browser.new_page()
        try:
            response = page.goto(url, wait_until="load", timeout=20000)
            if response is None or not response.ok:
                raise _DomUnavailable(f"DOM navigation failed (HTTP {response.status if response else 'unknown'})")
            text = page.inner_text("body")
        finally:
            page.close()
        return (time.perf_counter() - t0) * 1000.0, text

    try:
        with sync_playwright() as pw:
            t0 = time.perf_counter()
            try:
                browser = pw.chromium.launch(headless=True)
            except PlaywrightError as bundled_exc:
                try:
                    browser = pw.chromium.launch(headless=True, channel="chrome")
                except PlaywrightError:
                    first = str(bundled_exc).strip().splitlines()[0]
                    raise _DomUnavailable(
                        "no headless browser: Playwright Chromium missing (run `playwright install chromium`) "
                        f"and Google Chrome not found ({first[:80]})"
                    ) from None
            _, text = visit(browser)
            cold_ms = (time.perf_counter() - t0) * 1000.0
            warm = [visit(browser)[0] for _ in range(max(1, runs - 1))]
            browser.close()
    except _DomUnavailable as exc:
        return {"available": False, "reason": str(exc)}
    except PlaywrightError as exc:
        return {"available": False, "reason": f"Chromium navigation failed ({type(exc).__name__})"}
    return {
        "available": True,
        "method": "headless Chrome/Chromium: goto + body.innerText of the same URL",
        "cold_ms": round(cold_ms, 1),
        "warm_p50_ms": round(statistics.median(warm), 1),
        "est_tokens": max(1, (len(text) + 3) // 4),
        "tabs": 1,
    }


def bench_site(
    site: str, action: str | None = None, args: dict[str, Any] | None = None, *,
    runs: int = 3, dom: bool = True, sites_dir: str | Path | None = None,
) -> dict[str, Any]:
    if runs < 1:
        raise SiteBenchError("--runs must be >= 1")
    args = dict(args or {})
    adapter = headlessify.load_adapter(site, sites_dir=sites_dir)
    if adapter is None:
        raise SiteBenchError(f"no site adapter found for '{site}'. Install it first: {install_hint(site)}")
    slug = str(adapter.get("site") or site)
    action = action or headlessify.select_default_read_action(adapter)
    spec = (adapter.get("actions") or {}).get(action or "")
    if not isinstance(spec, dict):
        raise SiteBenchError(f"unknown action '{action}' for {slug}. Available: {', '.join(sorted(adapter['actions']))}")
    if spec.get("side_effect", "read") != "read":
        raise SiteBenchError("bench only runs read actions")
    missing = [k for k, v in (spec.get("args") or {}).items()
               if isinstance(v, dict) and v.get("required") and "default" not in v and k not in args]
    if missing:
        flags = " ".join(f"--arg {name} VALUE" for name in missing)
        raise SiteBenchError(f"{slug} {action} needs: {flags}")

    tier = str(spec.get("tier") or "http").lower()
    findings = audit_adapter_for_secrets({k: v for k, v in adapter.items() if not k.startswith("_")})
    samples: list[float] = []
    last: dict[str, Any] = {}
    # Drop any pooled connection so the first run pays the real TLS handshake.
    if tier == "http":
        session = getattr(headlessify._CURL_LOCAL, "session", None)
        if session is not None:
            session.close()
            headlessify._CURL_LOCAL.session = None
    if findings:
        last = {"ok": False, "reason": "Adapter failed secret audit"}
    for _ in range(0 if findings else runs):
        last = _run_once(slug, action, args, tier, sites_dir)
        if not last.get("ok") or last.get("drift_detected"):
            break
        samples.append(float(last["ms"]))

    report: dict[str, Any] = {
        "ok": bool(last.get("ok")) and not last.get("drift_detected"),
        "site": slug, "domain": adapter["domain"], "action": action, "tier": tier,
        "runs": len(samples), "requested_runs": runs, "status": last.get("status"),
        "est_tokens": last.get("est_tokens"),
        "tabs": 0 if tier in ("http", "mv3_fetch") else 1,
        "cookies_stored": _cookie_literals(adapter),
        "secret_audit": "pass" if not findings else "fail",
        "rate_limit_ms": adapter.get("rate_limit_ms", headlessify.DEFAULT_RATE_LIMIT_MS),
        "vision_baseline": {"est_tokens": VISION_SCREENSHOT_TOKENS, "method": "estimated tokens for one screenshot", "tabs": 1},
    }
    if samples:
        warm = samples[1:]
        report["cold_ms"] = round(samples[0], 1)
        report["warm_p50_ms"] = round(statistics.median(warm), 1) if warm else None
        report["samples_ms"] = [round(x, 1) for x in samples]
    if not report["ok"]:
        report["error"] = str(last.get("reason") or last.get("error") or f"HTTP {last.get('status')}")
        report["drift_detected"] = bool(last.get("drift_detected"))
    if not report["ok"]:
        report["hint"] = f"fmu site heal {slug} {action}"
        report["dom_baseline"] = {"available": False, "reason": "skipped: site action failed"}
        return report

    if report["est_tokens"] is None:
        report["est_tokens"] = (len(json.dumps(last["data"], ensure_ascii=False)) + 3) // 4
    if tier != "http":
        report["dom_baseline"] = {"available": False, "reason": "requires a signed-in browser context"}
    elif not dom:
        report["dom_baseline"] = {"available": False, "reason": "skipped (--no-dom)"}
    else:
        method, url, _headers, _body, _merged = headlessify._build_request_url_and_payload(spec, args)
        if method != "GET":
            report["dom_baseline"] = {"available": False, "reason": f"{method} action has no URL a browser can load"}
        else:
            report["dom_baseline"] = _dom_baseline(url, runs)
    dom_base = report["dom_baseline"]
    if dom_base.get("available"):
        if report["warm_p50_ms"]:
            report["speedup_vs_dom"] = round(dom_base["warm_p50_ms"] / report["warm_p50_ms"], 1)
        report["token_savings_vs_dom_pct"] = round(100 * (1 - report["est_tokens"] / dom_base["est_tokens"]), 1)
    report["token_savings_vs_vision_pct"] = round(100 * (1 - report["est_tokens"] / VISION_SCREENSHOT_TOKENS), 1)
    return report


def _fmt_ms(value: float | None) -> str:
    return "n/a" if value is None else (f"{value:,.0f} ms" if value >= 10 else f"{value:.1f} ms")


def _rows(report: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    dom = report["dom_baseline"]
    have = dom.get("available")
    vision = report["vision_baseline"]
    return [
        ("cold", _fmt_ms(report.get("cold_ms")), _fmt_ms(dom.get("cold_ms")) if have else "n/a", "-"),
        ("warm p50", _fmt_ms(report.get("warm_p50_ms")), _fmt_ms(dom.get("warm_p50_ms")) if have else "n/a", "-"),
        ("est tokens", f"{report.get('est_tokens') or 0:,}", f"{dom['est_tokens']:,}" if have else "n/a", f"{vision['est_tokens']:,}"),
        ("tabs", str(report["tabs"]), "1" if have else "n/a", "1"),
        ("cookies stored", str(report["cookies_stored"]), "-", "-"),
        ("secret audit", report["secret_audit"], "-", "-"),
    ]


def _summary(report: dict[str, Any]) -> str:
    if not report["ok"]:
        return f"FAIL: {report.get('error', 'secret audit failed')}. Heal with: {report['hint']}"
    parts = []
    if "speedup_vs_dom" in report:
        parts.append(f"DOM / site time {report['speedup_vs_dom']}×")
    if report["dom_baseline"]["available"]:
        parts.append(f"DOM token savings {report['token_savings_vs_dom_pct']}%")
    else:
        parts.append(f"DOM unavailable: {report['dom_baseline']['reason']}")
    parts.append(f"Screenshot token savings {report['token_savings_vs_vision_pct']}%")
    return " | ".join(parts)


def render_scorecard(report: dict[str, Any], *, color: bool) -> str:
    def paint(text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color else text

    cols = ("", "Site2CLI", "Browser DOM", "Vision shot")
    rows = _rows(report)
    widths = [max(len(cols[i]), *(len(r[i]) for r in rows)) for i in range(4)]
    title = f"fmu bench · {report['site']} {report['action']}"
    status = "PASS" if report["ok"] else "FAIL"
    meta = f"{status}  {report['tier']} · HTTP {report['status']} · {report['runs']} run(s) · {report['domain']}"
    inner = max(len(title) + 2, len(meta), sum(widths) + 9) + 2
    line = lambda text="": f"│ {text}{' ' * (inner - len(text) - 1)}│"  # noqa: E731
    out = [f"╭─ {paint(title, '1')} {'─' * (inner - len(title) - 3)}╮"]
    out.append(f"│ {paint(status, '1;32' if report['ok'] else '1;31')}{meta[len(status):]}{' ' * (inner - len(meta) - 1)}│")
    out.append(line())
    out.append(line("  ".join(c.rjust(w) if i else c.ljust(w) for i, (c, w) in enumerate(zip(cols, widths)))))
    for row in rows:
        cells = "  ".join(c.rjust(w) if i else c.ljust(w) for i, (c, w) in enumerate(zip(row, widths)))
        shown = cells
        if color:
            head, rest = cells[:widths[0]], cells[widths[0]:]
            shown = head + paint(rest[: 2 + widths[1]], "32") + rest[2 + widths[1]:]
        out.append(f"│ {shown}{' ' * (inner - len(cells) - 1)}│")
    out.append(f"╰{'─' * inner}╯")
    out.append(paint(_summary(report), "32" if report["ok"] else "31"))
    return "\n".join(out)


def render_markdown(report: dict[str, Any]) -> str:
    head = f"**`fmu bench {report['site']} {report['action']}`** - {'PASS' if report['ok'] else 'FAIL'} ({report['tier']}, HTTP {report['status']}, {report['runs']} runs)"
    table = ["| Metric | Site2CLI | Browser DOM | Vision screenshot |", "|---|---:|---:|---:|"]
    table += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in _rows(report)]
    return "\n".join([head, "", *table, "", _summary(report)])


def render_svg(report: dict[str, Any]) -> str:
    rows = _rows(report)
    width, height = 760, 150 + 30 * len(rows)
    ok = report["ok"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="fmu bench {escape(report["site"])} {escape(report["action"])}">',
        f'<rect width="{width}" height="{height}" rx="14" fill="#0d1117"/>',
        f'<text x="28" y="42" fill="#e6edf3" font-family="ui-monospace,Menlo,monospace" font-size="20" font-weight="700">'
        f'fmu bench · {escape(report["site"])} {escape(report["action"])}</text>',
        f'<text x="28" y="68" fill="{"#3fb950" if ok else "#f85149"}" font-family="ui-monospace,Menlo,monospace" font-size="14">'
        f'{"PASS" if ok else "FAIL"} · {escape(str(report["tier"]))} · HTTP {escape(str(report["status"]))} · {report["runs"]} runs</text>',
    ]
    xs = (28, 300, 460, 620)
    for x, label in zip(xs, ("", "Site2CLI", "Browser DOM", "Vision shot")):
        parts.append(f'<text x="{x}" y="104" fill="#8b949e" font-family="ui-monospace,Menlo,monospace" font-size="13">{label}</text>')
    for index, row in enumerate(rows):
        y = 134 + 30 * index
        for col, (x, cell) in enumerate(zip(xs, row)):
            fill = "#e6edf3" if col != 1 else "#3fb950"
            parts.append(f'<text x="{x}" y="{y}" fill="{fill}" font-family="ui-monospace,Menlo,monospace" font-size="14">{escape(cell)}</text>')
    parts.append(
        f'<text x="28" y="{height - 16}" fill="#8b949e" font-family="ui-monospace,Menlo,monospace" font-size="12">{escape(_summary(report))}</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def run_bench_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fmu bench", allow_abbrev=False, usage=USAGE,
                                     description="Prove a Site2CLI adapter's speed, tokens, 0 tabs and 0 stored cookies against real Browser-DOM and Vision baselines.")
    parser.add_argument("site")
    parser.add_argument("action", nargs="?")
    parser.add_argument("--arg", nargs=2, action="append", default=[], metavar=("NAME", "VALUE"))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--svg", metavar="OUT.svg")
    parser.add_argument("--no-dom", action="store_true", help="Skip the headless Chromium DOM baseline")
    args = parser.parse_args(argv)
    try:
        report = bench_site(args.site, args.action, {k: v for k, v in args.arg}, runs=args.runs, dom=not args.no_dom)
    except (ValueError, OSError) as exc:
        failure = {"ok": False, "error": str(exc), "hint": f"fmu site heal {args.site}"}
        if args.as_json:
            print(json.dumps(failure))
        else:
            print(f"Error: {exc}. Try {failure['hint']}", file=sys.stderr)
        return 1
    if args.svg:
        Path(args.svg).expanduser().write_text(render_svg(report), encoding="utf-8")
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.markdown:
        print(render_markdown(report))
    if not args.as_json and not args.markdown:
        color = (sys.stdout.isatty() or bool(os.environ.get("FORCE_COLOR"))) and not os.environ.get("NO_COLOR")
        print(render_scorecard(report, color=color))
        if args.svg:
            print(f"SVG card: {args.svg}")
    if report["ok"]:
        from fmu.onboarding import maybe_print_star_hint
        maybe_print_star_hint(is_json=args.as_json or args.markdown, verified_bench_success=True)
    return 0 if report["ok"] else 1
