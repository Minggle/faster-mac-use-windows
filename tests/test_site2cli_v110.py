# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""v1.1.0 Site2CLI packaging: starter pack, bench scorecard, unified MCP, onboarding and autofill fixes."""

from __future__ import annotations

import io
import os
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import cli, headlessify, site_bench, site_registry, site_mcp  # noqa: E402
from fmu.mcp_schema import MCP_TOOLS  # noqa: E402
from fmu.site_browser import autofill_command, autofill_installed  # noqa: E402
from fmu.site_compiler import heal_site  # noqa: E402

STARTER = ["hn-algolia", "github-api", "linux-do", "lobsters", "pypi-org", "npmjs-org", "bluesky-public",
           "v2ex-com", "reddit-com", "bilibili-api", "poe-ninja", "wikipedia", "stackoverflow", "crates-io", "arxiv-org", "dev-to"]
NEW_SITES = ["wikipedia", "stackoverflow", "crates-io", "arxiv-org", "dev-to"]


def _run(monkeypatch, capsys, args):
    monkeypatch.setattr(sys, "argv", ["fmu", *args])
    rc = cli._dispatch_cli(None, help_requested=False)
    captured = capsys.readouterr()
    return rc, captured


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FMU_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("FMU_SITES_DIR", raising=False)
    monkeypatch.delenv("FMU_SITE_REGISTRY_URL", raising=False)
    return tmp_path / "home"


# --- bundled registry ----------------------------------------------------------------------------

def test_bundled_index_has_sixteen_audited_adapters_and_packs():
    entries, packs, _ = site_registry.load_index(site_registry.bundled_index())
    slugs = {e["slug"] for e in entries}
    assert len(entries) == 16 and set(NEW_SITES) <= slugs
    assert set(packs) == {"starter", "dev", "cn", "all"}
    assert packs["starter"] == STARTER and set(packs["all"]) == slugs
    assert all(set(members) <= slugs for members in packs.values())
    for entry in entries:
        adapter = headlessify.load_adapter(entry["slug"], sites_dir=site_registry.bundled_sites_dir())
        assert adapter is not None, entry["slug"]
        assert headlessify.audit_adapter_for_secrets({k: v for k, v in adapter.items() if not k.startswith("_")}) == []


def test_install_pack_offline_from_bundle_force_and_unknown(home, monkeypatch):
    monkeypatch.setenv("FMU_SITE_REGISTRY_URL", "http://127.0.0.1:9/never-used.json")
    first = site_registry.install_pack("starter")
    assert first["count"] == 16 and first["source"] == "bundled"
    again = site_registry.install_pack("starter")
    assert again["count"] == 0 and len(again["skipped"]) == 16
    assert site_registry.install_pack("starter", force=True)["count"] == 16
    with pytest.raises(site_registry.SiteRegistryError, match="unknown pack"):
        site_registry.install_pack("nope")


def test_install_single_slug_uses_bundle_without_network(home, monkeypatch):
    monkeypatch.setenv("FMU_SITE_REGISTRY_URL", "http://127.0.0.1:9/never-used.json")
    assert site_registry.install_adapter("crates-io")["slug"] == "crates-io"


def test_install_hint_and_bundled_slug_lookup():
    assert site_registry.install_hint("wikipedia") == "fmu site install wikipedia"
    assert site_registry.install_hint("unknown.example") == site_registry.STARTER_HINT
    assert site_registry.bundled_install_slug("https://news.ycombinator.com") is None
    assert site_registry.bundled_install_slug("crates.io") == "crates-io"


def test_cli_site_list_empty_hint_and_unknown_slug_hint(home, monkeypatch, capsys):
    rc, captured = _run(monkeypatch, capsys, ["site", "list"])
    assert rc == 0 and "fmu site install --pack starter" in captured.out
    rc, captured = _run(monkeypatch, capsys, ["site", "nope-site", "x"])
    assert rc == 1 and "fmu site install --pack starter" in captured.err
    rc, captured = _run(monkeypatch, capsys, ["site", "wikipedia", "random"])
    assert rc == 1 and "fmu site install wikipedia" in captured.err


def test_cli_install_pack_json_and_subcommand_help(home, monkeypatch, capsys):
    rc, captured = _run(monkeypatch, capsys, ["site", "install", "--pack", "cn", "--json"])
    assert rc == 0 and json.loads(captured.out)["count"] == 3
    for sub in ("search", "install", "share"):
        with pytest.raises(SystemExit) as exit_info:
            _run(monkeypatch, capsys, ["site", sub, "--help"])
        assert exit_info.value.code == 0
        out = capsys.readouterr().out
        assert f"usage: fmu site {sub}" in out
    with pytest.raises(SystemExit):
        _run(monkeypatch, capsys, ["site", "install", "--help"])
    assert "--pack" in capsys.readouterr().out


def test_help_is_grouped_into_four_sections():
    text = cli.USAGE_TEXT
    positions = [text.index(h) for h in ("Site2CLI (0-tab)", "Browser & Chrome", "Native macOS", "Setup & Diagnostics")]
    assert positions == sorted(positions)
    assert "fmu bench" in text and "fmu site install --pack" in text


# --- atom adapter transport ----------------------------------------------------------------------

def test_atom_to_json_extracts_entries():
    feed = (
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
        "<opensearch:totalResults>2</opensearch:totalResults>"
        "<entry><id>http://arxiv.org/abs/1</id><title>One</title><summary>S1</summary></entry>"
        "<entry><id>http://arxiv.org/abs/2</id><title>Two</title><summary>S2</summary></entry></feed>"
    )
    payload = headlessify.atom_to_json(feed)
    assert [e["title"] for e in payload["entries"]] == ["One", "Two"]
    assert payload["entries"][0]["id"].endswith("/1")


# --- bench ---------------------------------------------------------------------------------------

def _fake_report(ok=True):
    report = {
        "ok": ok, "site": "hn-algolia", "domain": "hn.algolia.com", "action": "front_page", "tier": "http",
        "runs": 3, "requested_runs": 3, "status": 200, "est_tokens": 1286, "tabs": 0, "cookies_stored": 0,
        "secret_audit": "pass", "rate_limit_ms": 300,
        "vision_baseline": {"est_tokens": 1290, "method": "screenshot", "tabs": 1},
        "cold_ms": 420.0, "warm_p50_ms": 240.0, "samples_ms": [420.0, 240.0, 241.0],
        "dom_baseline": {"available": True, "cold_ms": 2500.0, "warm_p50_ms": 640.0, "est_tokens": 4920, "tabs": 1,
                         "method": "m", "url": "u"},
        "speedup_vs_dom": 2.7, "token_savings_vs_dom_pct": 73.9, "token_savings_vs_vision_pct": 0.3,
    }
    if not ok:
        report.update(ok=False, error="HTTP 500", hint="fmu site heal hn-algolia front_page")
        report["dom_baseline"] = {"available": False, "reason": "skipped: site action failed"}
    return report


def test_bench_renderers_scorecard_markdown_and_valid_svg():
    report = _fake_report()
    card = site_bench.render_scorecard(report, color=False)
    assert "PASS" in card and "1,286" in card and "tabs" in card and "\033[" not in card
    assert "\033[" in site_bench.render_scorecard(report, color=True)
    md = site_bench.render_markdown(report)
    assert "| Metric | Site2CLI | Browser DOM | Vision screenshot |" in md and "| cookies stored | 0 |" in md
    svg = ET.fromstring(site_bench.render_svg(report))
    assert svg.tag.endswith("svg")
    assert "1,286" in "".join(svg.itertext())
    failed = site_bench.render_scorecard(_fake_report(ok=False), color=False)
    assert "FAIL" in failed and "fmu site heal hn-algolia front_page" in failed


def test_bench_site_measures_cold_warm_and_zero_tabs(home, monkeypatch):
    site_registry.install_adapter("hn-algolia")
    calls = iter([400.0, 200.0, 220.0])

    def fake_run(site, action, args, tier, sites_dir):
        return {"ok": True, "status": 200, "ms": next(calls), "est_tokens": 777}

    monkeypatch.setattr(site_bench, "_run_once", fake_run)
    report = site_bench.bench_site("hn-algolia", "front_page", dom=False)
    assert report["ok"] and report["tabs"] == 0 and report["cookies_stored"] == 0
    assert report["secret_audit"] == "pass" and report["est_tokens"] == 777
    assert report["cold_ms"] == 400.0 and report["warm_p50_ms"] == 210.0
    assert report["vision_baseline"]["est_tokens"] == 1290
    assert report["dom_baseline"]["available"] is False


def test_bench_failure_exits_one_with_heal_hint(home, monkeypatch, capsys):
    site_registry.install_adapter("hn-algolia")
    monkeypatch.setattr(site_bench, "_run_once", lambda *a: {"ok": False, "status": 410, "reason": "gone", "drift_detected": True})
    rc, captured = _run(monkeypatch, capsys, ["bench", "hn-algolia", "front_page", "--no-dom", "--json"])
    report = json.loads(captured.out)
    assert rc == 1 and report["ok"] is False and report["hint"] == "fmu site heal hn-algolia front_page"


def test_bench_unknown_site_reports_install_hint(home, monkeypatch, capsys):
    rc, captured = _run(monkeypatch, capsys, ["bench", "wikipedia", "--no-dom"])
    assert rc == 1 and "fmu site install wikipedia" in captured.err


def test_bench_success_star_hint_is_once_and_json_clean(home, monkeypatch, capsys):
    site_registry.install_adapter("hn-algolia")
    monkeypatch.setattr(site_bench, "bench_site", lambda *args, **kwargs: _fake_report())
    rc = site_bench.run_bench_cli(["hn-algolia", "front_page", "--no-dom", "--json"])
    captured = capsys.readouterr()
    assert rc == 0 and json.loads(captured.out)["ok"] is True
    assert "Saved you a focus steal" not in captured.out and captured.err == ""
    marker = Path(os.environ["FMU_HOME"]) / ".star_hint_shown"
    assert not marker.exists()
    rc = site_bench.run_bench_cli(["hn-algolia", "front_page", "--no-dom"])
    captured = capsys.readouterr()
    assert rc == 0 and "Saved you a focus steal" in captured.err
    assert marker.is_file()
    rc = site_bench.run_bench_cli(["hn-algolia", "front_page", "--no-dom"])
    captured = capsys.readouterr()
    assert rc == 0 and "Saved you a focus steal" not in captured.err
    rc = site_bench.run_bench_cli(["hn-algolia", "front_page", "--no-dom"])
    assert "Saved you a focus steal" not in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", ["fmu"])


def test_bench_cli_writes_svg_and_markdown(home, monkeypatch, capsys, tmp_path):
    site_registry.install_adapter("hn-algolia")
    monkeypatch.setattr(site_bench, "_run_once", lambda *a: {"ok": True, "status": 200, "ms": 100.0, "est_tokens": 50})
    out = tmp_path / "card.svg"
    rc, captured = _run(monkeypatch, capsys, ["bench", "hn-algolia", "front_page", "--no-dom", "--markdown", "--svg", str(out)])
    assert rc == 0 and "| tabs | 0 |" in captured.out
    assert ET.parse(out).getroot().tag.endswith("svg")


def test_learned_summary_lists_tier_latency_tokens_and_security(home, monkeypatch):
    from fmu.site_compiler import compile_samples
    observations = {}
    compiled = compile_samples([{"url": "https://example.test/posts", "method": "GET", "status": 200,
                                "mime_type": "application/json", "resource_type": "fetch",
                                "response_json": [{"score": 12}], "ms": 12}], observations=observations)
    summary = site_bench.describe_learned(compiled, observations)
    text = site_bench.render_learned(summary)
    assert "Security: 0 cookies / 0 tokens stored" in text
    assert "fmu site example-test posts" in text and "fmu bench example-test posts" in text
    assert "12 ms" in text and " tok" in text


# --- unified MCP ---------------------------------------------------------------------------------

def test_mcp_tool_list_is_unified():
    assert [t["name"] for t in MCP_TOOLS] == ["cua", "site_list", "site_call", "report_issue"]
    assert [t["name"] for t in site_mcp.TOOLS] == ["site_list", "site_call"]


def test_unified_mcp_serves_site_tools(home, monkeypatch):
    site_registry.install_pack("starter")
    monkeypatch.setattr(site_mcp, "site_call", lambda site, action, args, **kw: {"ok": True, "site": site, "action": action})
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "site_list", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "site_call", "arguments": {"site": "hn-algolia", "action": "front_page"}}},
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n"))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    cli._serve_mcp_loop(ROOT / "src" / "fmu" / "cli.py")
    replies = {json.loads(line)["id"]: json.loads(line)["result"] for line in out.getvalue().splitlines()}
    assert [t["name"] for t in replies[1]["tools"]] == ["cua", "site_list", "site_call", "report_issue"]
    assert not replies[2].get("isError") and "hn-algolia" in replies[2]["content"][0]["text"]
    assert not replies[3].get("isError") and "front_page" in replies[3]["content"][0]["text"]


# --- onboarding / doctor / setup -----------------------------------------------------------------

def test_onboard_card_one_is_zero_tab_site_clis():
    from fmu.permissions import ONBOARD_TASK_IDS, TASK_CARDS

    assert ONBOARD_TASK_IDS[0] == "site"
    first = TASK_CARDS[0]
    assert first["id"] == "site" and first["number"] == 1
    assert first["title"] == "Zero-Tab Site CLIs" and first["required_permissions"] == []
    assert "0 permissions" in first["badge"] and "0 browser" in first["badge"]


def test_doctor_report_has_site2cli_row(home):
    from fmu import onboarding

    status = onboarding.site2cli_status()
    assert status["bundled"] == 16 and status["starter_pack"] == 16 and status["curl_cffi"] is True
    report, _ = onboarding.collect_doctor_report(ROOT / "bin" / "fmu", task="site", home=home)
    assert "Site2CLI" in report["checks"]
    assert report["site2cli"]["bundled"] == 16


def test_setup_installs_website_to_cli_skill(tmp_path):
    from fmu.setup_cmd import install_site_skill

    written = install_site_skill(tmp_path / "skills")
    assert (tmp_path / "skills" / "website-to-cli" / "SKILL.md").read_text(encoding="utf-8").lstrip().startswith("---")
    assert written


# --- Agent Autofill auto-relogin -----------------------------------------------------------------

def _which(present: set[str]):
    return lambda name: f"/bin/{name}" if name in present else None


def test_autofill_prefers_native_then_server_then_fails():
    both = _which({"agent-autofill-rs", "agent-autofill-server"})
    assert autofill_command("fmu", both) == ["/bin/agent-autofill-rs", "serve", "--service", "fmu", "--profile", "full"]
    assert autofill_command("fmu", _which({"agent-autofill-server"})) == ["/bin/agent-autofill-server", "--service", "fmu"]
    with pytest.raises(FileNotFoundError, match="agent-autofill-rs or agent-autofill-server"):
        autofill_command("fmu", _which(set()))
    assert autofill_installed(_which({"agent-autofill-rs"})) and autofill_installed(_which({"agent-autofill-server"}))
    assert not autofill_installed(_which(set()))


def test_heal_calls_relogin_with_single_endpoint_argument(tmp_path):
    headlessify.save_adapter({"domain": "relogin.example.test", "actions": {
        "read": {"side_effect": "read", "tier": "http", "request": {"method": "GET", "url": "https://relogin.example.test/items"}},
    }}, sites_dir=tmp_path, merge=False)
    seen: list[tuple] = []
    attempts = {"n": 0}

    def probe(name, spec):
        attempts["n"] += 1
        return {"ok": attempts["n"] > 1, "status": 401 if attempts["n"] == 1 else 200}

    def relogin(endpoint):
        seen.append((endpoint,))
        return True

    result = heal_site("relogin.example.test", sites_dir=tmp_path, probe=probe, relogin=relogin)
    assert result["ok"] and seen == [("https://relogin.example.test/items",)]


# --- browser_engine auto-discovery ---------------------------------------------------------------

def test_new_adapters_are_rate_limited_public_and_read_only():
    for slug in NEW_SITES:
        adapter = headlessify.load_adapter(slug, sites_dir=site_registry.bundled_sites_dir())
        assert adapter["rate_limit_ms"] >= 300
        for spec in adapter["actions"].values():
            assert spec["side_effect"] == "read"
            assert spec["request"]["auth"]["kind"] == "public"
