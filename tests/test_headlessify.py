# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for fmu headlessify: secret scrubbing, tier auto-probe, write-gate, auto-learning,
project-aware skill suggestions/scaffolding, shareable export/import, and MV3 bgFetch/capture."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import spawn_bg_node  # noqa: E402

from fmu import headlessify  # noqa: E402
from fmu.browser_engine import ExtensionWebSocketBridge  # noqa: E402
from fmu.headlessify import (  # noqa: E402
    AutoHeadlessifier,
    audit_adapter_for_secrets,
    export_adapter,
    filter_network_events,
    import_adapter,
    is_sensitive_host,
    list_adapters,
    load_adapter,
    maybe_skill_suggestion_notice,
    probe_and_verify_action,
    record_project_host,
    run_site_action,
    save_adapter,
    scaffold_site_skill,
    scrub_network_event,
    suggest_headlessify_candidates,
    synthesize_actions_from_trace,
)
from fmu.telemetry import flush_telemetry, record_perf_event  # noqa: E402


def test_adapter_failed_write_preserves_previous_file(tmp_path):
    path = save_adapter({"domain": "a.example", "actions": {"first": {}}}, sites_dir=tmp_path)
    original = path.read_bytes()
    with pytest.raises(UnicodeEncodeError):
        headlessify._write_private_text(path, "\ud800")
    assert path.read_bytes() == original
    assert path.stat().st_mode & 0o777 == 0o600


def test_concurrent_adapter_saves_keep_both_actions(tmp_path, monkeypatch):
    write = headlessify._write_private_text
    first_ready = threading.Event()
    second_written = threading.Event()

    def paused_write(path, text):
        if not first_ready.is_set():
            first_ready.set()
            second_written.wait(timeout=0.3)
            write(path, text)
        else:
            write(path, text)
            second_written.set()

    monkeypatch.setattr(headlessify, "_write_private_text", paused_write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(save_adapter, {"domain": "a.example", "actions": {"a": {}}}, sites_dir=tmp_path)
        assert first_ready.wait(timeout=2)
        save_adapter({"domain": "a.example", "actions": {"b": {}}}, sites_dir=tmp_path)
        first.result(timeout=2)
    assert set(load_adapter("a.example", sites_dir=tmp_path)["actions"]) == {"a", "b"}


class _MockApiHandler(BaseHTTPRequestHandler):
    drift_mode = False
    post_hits = 0

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path.startswith("/api/topics"):
            if type(self).drift_mode:
                body = json.dumps({"unexpected_schema": True}).encode("utf-8")
            else:
                body = json.dumps(
                    {
                        "topic_list": {
                            "topics": [
                                {"id": 101, "title": "First Topic", "views": 420, "extra": {"nested": 1}},
                                {"id": 102, "title": "Second Topic", "views": 180, "extra": {"nested": 2}},
                            ]
                        }
                    }
                ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/cookie-only"):
            if "session=good" not in str(self.headers.get("Cookie") or ""):
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b'{"error":"unauthorized"}')
                return
            body = json.dumps({"items": [{"id": 7, "title": "Private Item"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/soft-auth"):
            if "session=good" not in str(self.headers.get("Cookie") or ""):
                body = json.dumps({"code": -101, "message": "账号未登录", "ttl": 1}).encode("utf-8")
            else:
                body = json.dumps({"code": 0, "message": "0", "data": {"uname": "lifan", "mid": 12345, "unread": 3}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        type(self).post_hits += 1
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            payload = {}
        body = json.dumps({"created": True, "echo": payload}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestHeadlessifyCore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.sites_dir = self.tmp / "sites"
        self.log_dir = self.tmp / "logs"
        self.h_dir = self.tmp / "headlessify"
        self._prev_env = {k: os.environ.get(k) for k in ("FMU_LOG_DIR", "FMU_SITES_DIR", "FMU_HOME")}
        os.environ["FMU_LOG_DIR"] = str(self.log_dir)
        os.environ["FMU_SITES_DIR"] = str(self.sites_dir)
        os.environ["FMU_HOME"] = str(self.tmp)
        _MockApiHandler.drift_mode = False
        _MockApiHandler.post_hits = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockApiHandler)
        self.port = self.server.server_address[1]
        self._srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._srv_thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        flush_telemetry()
        for k, v in self._prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_secret_scrubbing_csrf_and_signer_detection(self) -> None:
        # 1. Cookie-to-header double-submit CSRF binding (e.g. X ct0 -> x-csrf-token)
        ev_csrf = scrub_network_event(
            {
                "url": "https://example.org/api/feed?limit=20",
                "method": "GET",
                "status": 200,
                "mime_type": "application/json",
                "request_headers": {
                    "Cookie": "auth_token=supersecret999; ct0=csrf_abc123456",
                    "X-Csrf-Token": "csrf_abc123456",
                    "Accept": "application/json",
                },
            }
        )
        self.assertEqual(ev_csrf["auth"]["kind"], "cookie_to_header")
        self.assertEqual(ev_csrf["auth"]["bindings"], [{"header": "x-csrf-token", "cookie": "ct0"}])
        self.assertNotIn("supersecret999", json.dumps(ev_csrf))
        self.assertNotIn("csrf_abc123456", json.dumps(ev_csrf))

        # 2. Client-side signer detection steers to page_signer (Tier 3)
        ev_signer = scrub_network_event(
            {
                "url": "https://creator.rednote.com/api/notes",
                "method": "GET",
                "status": 200,
                "mime_type": "application/json",
                "request_headers": {
                    "x-s": "deadbeefsignedhash",
                    "x-t": "1733280000000",
                    "Cookie": "web_session=secretcookie",
                },
            }
        )
        self.assertTrue(ev_signer["requires_page_signer"])
        self.assertEqual(ev_signer["auth"]["kind"], "page_signer")
        self.assertNotIn("deadbeefsignedhash", json.dumps(ev_signer))
        self.assertNotIn("secretcookie", json.dumps(ev_signer))

    def test_noise_filtering_causal_parameterization_and_secret_audit(self) -> None:
        raw_events = [
            {"url": "https://www.google-analytics.com/g/collect", "method": "POST", "status": 200, "resource_type": "fetch"},
            {"url": "https://forum.example.org/static/app.js", "method": "GET", "status": 200, "resource_type": "script"},
            {"url": "https://onlinebanking.chase.com/api/balance", "method": "GET", "status": 200, "resource_type": "fetch"},
            {
                "url": "https://forum.example.org/api/v1/search?q=faster+mac+use&page=2",
                "method": "GET",
                "status": 200,
                "mime_type": "application/json",
                "resource_type": "fetch",
                "action_seq": 3,
                "response_json": {"results": [{"id": 1, "title": "FMU", "score": 99}]},
            },
        ]
        ui_actions = [{"action_seq": 3, "ops": ["fill", "press"], "input_values": ["faster mac use"]}]
        filtered = filter_network_events(raw_events)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["host"], "forum.example.org")

        synth = synthesize_actions_from_trace(raw_events, ui_actions)
        self.assertIn("forum.example.org", synth)
        act = next(iter(synth["forum.example.org"]["actions"].values()))
        self.assertEqual(act["side_effect"], "read")
        self.assertEqual(act["request"]["query"]["q"], "{{q}}")
        self.assertTrue(act["args"]["q"]["required"])
        self.assertEqual(act["extract"]["items"], "results")
        self.assertEqual(audit_adapter_for_secrets(synth["forum.example.org"]), [])

        # Secret audit catches leaked headers, tokens, emails, and local user paths
        dirty = json.loads(json.dumps(synth["forum.example.org"]))
        dirty["actions"][next(iter(dirty["actions"]))]["request"]["headers"] = {
            "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123def456",
            "X-Note": "/Users/alice/secret.txt",
        }
        violations = audit_adapter_for_secrets(dirty)
        self.assertTrue(len(violations) >= 2)
        with self.assertRaises(ValueError):
            save_adapter(dirty, sites_dir=self.sites_dir)

    def test_sensitive_host_guard(self) -> None:
        self.assertTrue(is_sensitive_host("onlinebanking.usbank.com"))
        self.assertTrue(is_sensitive_host("shop.example.org", "/checkout/confirm"))
        self.assertTrue(is_sensitive_host("127.0.0.1"))
        self.assertFalse(is_sensitive_host("linux.do", "/latest.json"))

    def test_soft_auth_http200_escalates_to_mv3_and_cdn_noise_filtered(self) -> None:
        from fmu.headlessify import detect_soft_api_error, is_noise_request

        self.assertTrue(is_noise_request("https://i0.hdslb.com/bfs/polaris_web_conf/polaris/webcnf/event.cnf"))
        self.assertTrue(is_noise_request("https://api.bilibili.com/x/kv-frontend/namespace/data"))
        self.assertTrue(is_noise_request("https://member.bilibili.com/x/web/index/v2/gray"))
        self.assertFalse(is_noise_request("https://member.bilibili.com/x/web/archives?pn=1"))
        self.assertIsNotNone(detect_soft_api_error({"code": -101, "message": "账号未登录", "ttl": 1}))
        self.assertIsNotNone(detect_soft_api_error([{"result": {"data": {"json": None}}}]))
        self.assertIsNone(detect_soft_api_error([{"result": {"data": {"json": {"days": 91}}}}]))
        self.assertIsNone(detect_soft_api_error({"code": 0, "data": {"uname": "lifan"}}))

        soft_url = f"http://127.0.0.1:{self.port}/api/soft-auth"
        synth = synthesize_actions_from_trace(
            [{"url": soft_url, "method": "GET", "status": 200, "mime_type": "application/json", "resource_type": "fetch"}],
            allow_sensitive=True,
        )
        act = next(iter(synth["127.0.0.1"]["actions"].values()))

        def _logged_in_bg(u: str, _opts: dict[str, object]) -> dict[str, object]:
            return {"ok": True, "status": 200, "url": u, "json": {"code": 0, "data": {"uname": "lifan", "mid": 12345, "unread": 3}}, "ms": 18.0}

        res = probe_and_verify_action("127.0.0.1", act, bg_fetch_fn=_logged_in_bg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["tier"], "mv3_fetch")
        self.assertEqual(res["action"]["request"]["auth"]["kind"], "chrome_session")
        self.assertEqual(res["action"]["extract"]["items"], "data")
        self.assertEqual(res["sample"]["uname"], "lifan")

    def test_tier_probe_run_write_gate_drift_and_shareable_export(self) -> None:
        # 1. Tier 1 read probe succeeds against live local mock HTTP server
        url = f"http://127.0.0.1:{self.port}/api/topics?limit=1"
        synth = synthesize_actions_from_trace(
            [{"url": url, "method": "GET", "status": 200, "mime_type": "application/json", "resource_type": "fetch"}],
            allow_sensitive=True,
        )
        site_spec = synth["127.0.0.1"]
        aname, cand = next(iter(site_spec["actions"].items()))
        probed = probe_and_verify_action("127.0.0.1", cand, allow_write=False)
        self.assertTrue(probed["ok"])
        self.assertEqual(probed["tier"], "http")
        self.assertEqual(len(probed["sample"]), 1)
        self.assertEqual(probed["sample"][0]["title"], "First Topic")

        # 2. Add a write action and save adapter
        site_spec["actions"] = {
            "topics": probed["action"],
            "create_post": {
                "description": "Create a post",
                "side_effect": "write",
                "tier": "http",
                "args": {"title": {"type": "string", "required": True}},
                "request": {
                    "method": "POST",
                    "url": f"http://127.0.0.1:{self.port}/api/posts",
                    "auth": {"kind": "public"},
                    "body": {"title": "{{title}}"},
                },
                "contract": {"status": 200, "content_type": "json", "required_keys": ["created"]},
            },
        }
        # Auto-probe refuses write actions by default
        w_probe = probe_and_verify_action("127.0.0.1", site_spec["actions"]["create_post"], sample_args={"title": "hi"})
        self.assertFalse(w_probe["ok"])
        self.assertTrue(w_probe["skipped"])
        self.assertEqual(_MockApiHandler.post_hits, 0)

        saved = save_adapter(site_spec, sites_dir=self.sites_dir, merge=False)
        self.assertTrue(saved.is_file())

        # 3. Read execution succeeds and projects fields cleanly
        r_res = run_site_action("127.0.0.1", "topics", {"limit": 2}, sites_dir=self.sites_dir)
        self.assertTrue(r_res["ok"])
        self.assertEqual(len(r_res["data"]), 2)

        # 4. Write execution is blocked without confirm_write=True
        w_blocked = run_site_action("127.0.0.1", "create_post", {"title": "Hello"}, sites_dir=self.sites_dir)
        self.assertFalse(w_blocked["ok"])
        self.assertTrue(w_blocked["requires_confirmation"])
        self.assertEqual(_MockApiHandler.post_hits, 0)

        # 5. Write execution succeeds ONLY when confirm_write=True
        w_ok = run_site_action(
            "127.0.0.1", "create_post", {"title": "Hello"}, confirm_write=True, sites_dir=self.sites_dir
        )
        self.assertTrue(w_ok["ok"])
        self.assertEqual(_MockApiHandler.post_hits, 1)
        self.assertTrue(w_ok["data"]["created"])

        # 6. Drift detection triggers when server schema breaks
        _MockApiHandler.drift_mode = True
        drift_res = run_site_action("127.0.0.1", "topics", sites_dir=self.sites_dir)
        self.assertFalse(drift_res["ok"])
        self.assertTrue(drift_res["drift_detected"])
        self.assertIn("missing required key", drift_res["reason"])

        # 7. Tier 2 mv3_fetch fallback wins when Tier 1 gets 401
        cookie_url = f"http://127.0.0.1:{self.port}/api/cookie-only"
        c_synth = synthesize_actions_from_trace(
            [{"url": cookie_url, "method": "GET", "status": 200, "mime_type": "application/json", "resource_type": "fetch"}],
            allow_sensitive=True,
        )
        c_act = next(iter(c_synth["127.0.0.1"]["actions"].values()))

        def _fake_bg_fetch(u: str, _opts: dict[str, object]) -> dict[str, object]:
            return {"ok": True, "status": 200, "url": u, "json": {"items": [{"id": 7, "title": "Private Item"}]}, "ms": 14.0}

        c_probed = probe_and_verify_action("127.0.0.1", c_act, bg_fetch_fn=_fake_bg_fetch)
        self.assertTrue(c_probed["ok"])
        self.assertEqual(c_probed["tier"], "mv3_fetch")

        # 8. Shareable export & import into a fresh sites directory
        exported = export_adapter("127.0.0.1", sites_dir=self.sites_dir)
        other_sites = self.tmp / "other_sites"
        imported_path = import_adapter(exported, sites_dir=other_sites)
        self.assertTrue(imported_path.is_file())
        self.assertEqual(len(list_adapters(sites_dir=other_sites)), 1)

    def test_auto_headlessifier_never_writes_skills_and_skips_sensitive(self) -> None:
        probed_urls: list[str] = []

        def _mock_bg(u: str, _opts: dict[str, object]) -> dict[str, object]:
            probed_urls.append(u)
            return {
                "ok": True,
                "status": 200,
                "url": u,
                "body": json.dumps({"topic_list": {"topics": [{"id": 1, "title": "Auto Learned"}]}}),
                "json": {"topic_list": {"topics": [{"id": 1, "title": "Auto Learned"}]}},
                "ms": 22.0,
            }

        auto = AutoHeadlessifier(bg_fetch_fn=_mock_bg, sites_dir=self.sites_dir, enabled=True)
        # Sensitive host rejected at intake
        self.assertFalse(auto.on_json_endpoint_hint("https://onlinebanking.usbank.com/api/accounts", page_url="https://onlinebanking.usbank.com/"))
        # Missing page_url fails closed so unattributed third-party trackers never enter queue
        self.assertFalse(auto.on_json_endpoint_hint("https://consent.cookiebot.com/settings.json"))
        # Auto-noise CDN/passport hosts and config/flag paths rejected
        self.assertFalse(auto.on_json_endpoint_hint("https://cdn.example.org/data.json", page_url="https://example.org/"))
        self.assertFalse(auto.on_json_endpoint_hint("https://api.example.org/x/web/grey", page_url="https://example.org/"))
        # Third-party adtech/WAF JSON on another site rejected via same-site guard
        self.assertFalse(
            auto.on_json_endpoint_hint(
                "https://gum.criteo.com/sid/json",
                page_url="https://www.1point3acres.com/next/daily-checkin",
            )
        )
        # Same-site subdomain API (trpc.1point3acres.com on www.1point3acres.com) is allowed
        self.assertTrue(
            auto.on_json_endpoint_hint(
                "https://trpc.1point3acres.com/trpc/reward.getCheckInfo",
                page_url="https://www.1point3acres.com/next/daily-checkin",
            )
        )
        # Non-GET rejected at intake
        self.assertFalse(auto.on_json_endpoint_hint("https://forum.example.org/api/posts", method="POST", page_url="https://forum.example.org/"))
        # Public/non-sensitive GET JSON auto-learns into ~/.fmu/sites/ via process_hint_sync
        saved = auto.process_hint_sync(
            {"url": "https://forum.example.org/latest.json", "domain": "forum.example.org", "mime_type": "application/json"}
        )
        self.assertIsNotNone(saved)
        adapter = load_adapter("forum.example.org", sites_dir=self.sites_dir)
        self.assertIsNotNone(adapter)
        assert adapter is not None
        self.assertTrue(adapter["auto_learned"])
        # Curated adapter (auto_learned=False) is never mutated by AutoHeadlessifier
        adapter["auto_learned"] = False
        save_adapter(adapter, sites_dir=self.sites_dir, merge=False)
        skipped_curated = auto.process_hint_sync(
            {"url": "https://forum.example.org/extra.json", "domain": "forum.example.org", "mime_type": "application/json"}
        )
        self.assertIsNone(skipped_curated)
        # Tiny scalar flag/IP JSON fails the quality gate and is not saved
        auto_tiny = AutoHeadlessifier(
            bg_fetch_fn=lambda u, _o: {"ok": True, "status": 200, "url": u, "json": {"ip": "1.2.3.4"}, "rawBytes": 16, "ms": 5.0},
            sites_dir=self.sites_dir,
            enabled=True,
        )
        self.assertIsNone(
            auto_tiny.process_hint_sync(
                {"url": "https://tiny.example.org/check", "domain": "tiny.example.org", "mime_type": "application/json"}
            )
        )
        # Verify NO skills directory was created automatically
        self.assertFalse((self.tmp / ".agents").exists())

    def test_strip_html_projection_and_transient_502_read_retry(self) -> None:
        from fmu.headlessify import extract_projection

        raw_payload = {
            "posts": [
                {
                    "id": 1,
                    "cooked": '<p>Hello &amp; <b>world</b><svg viewBox="0 0 10 10"><path d="M0 0"/></svg></p>',
                }
            ]
        }
        proj = extract_projection(raw_payload, {"items": "posts", "fields": ["id", "cooked"], "strip_html": True})
        self.assertEqual(proj, [{"id": 1, "cooked": "Hello & world"}])

        save_adapter(
            {
                "domain": "flaky.example.org",
                "rate_limit_ms": 0,
                "actions": {
                    "items": {
                        "side_effect": "read",
                        "tier": "mv3_fetch",
                        "request": {"method": "GET", "url": "https://flaky.example.org/items.json"},
                        "extract": {"items": "items", "fields": ["id", "title"]},
                        "contract": {"status": 200, "content_type": "json", "required_keys": ["items"], "min_items": 1},
                    }
                },
            },
            sites_dir=self.sites_dir,
        )
        calls = {"n": 0}

        def _flaky_bg(u: str, _o: dict[str, object]) -> dict[str, object]:
            calls["n"] += 1
            if calls["n"] == 1:
                return {"ok": False, "status": 502, "url": u, "body": "Bad Gateway", "ms": 20.0}
            return {"ok": True, "status": 200, "url": u, "json": {"items": [{"id": 7, "title": "Recovered"}]}, "rawBytes": 42, "ms": 15.0}

        res = run_site_action("flaky.example.org", "items", sites_dir=self.sites_dir, bg_fetch_fn=_flaky_bg)
        self.assertTrue(res["ok"])
        self.assertEqual(calls["n"], 2)
        self.assertEqual(res["data"], [{"id": 7, "title": "Recovered"}])

    def test_auto_headlessifier_cooldown_handles_low_monotonic_uptime(self) -> None:
        from unittest import mock
        from fmu import headlessify as hf

        auto = AutoHeadlessifier(bg_fetch_fn=lambda _u, _o: {"ok": False}, sites_dir=self.sites_dir, enabled=True)
        # Fresh VM uptime where time.monotonic() < AUTO_PROBE_COOLDOWN_SEC must still accept first-seen hints
        with mock.patch.object(hf.time, "monotonic", return_value=12.0):
            self.assertTrue(
                auto.on_json_endpoint_hint(
                    "https://trpc.1point3acres.com/trpc/reward.getCheckInfo",
                    page_url="https://www.1point3acres.com/next/daily-checkin",
                )
            )
            # Immediate repeat within cooldown window is still suppressed
            self.assertFalse(
                auto.on_json_endpoint_hint(
                    "https://trpc.1point3acres.com/trpc/reward.getCheckInfo",
                    page_url="https://www.1point3acres.com/next/daily-checkin",
                )
            )
        # After cooldown elapses, the endpoint is accepted again
        with mock.patch.object(hf.time, "monotonic", return_value=12.0 + hf.AUTO_PROBE_COOLDOWN_SEC + 1.0):
            self.assertTrue(
                auto.on_json_endpoint_hint(
                    "https://trpc.1point3acres.com/trpc/reward.getCheckInfo",
                    page_url="https://www.1point3acres.com/next/daily-checkin",
                )
            )

    def test_project_aware_skill_suggestion_and_explicit_scaffolding(self) -> None:
        proj_dir = self.tmp / "my-project"
        proj_dir.mkdir()
        for i in range(4):
            for _ in range(5):
                record_perf_event(
                    {
                        "surface": "web",
                        "bridge": "mv3",
                        "target": "forum.example.org/latest",
                        "session": f"s{i}",
                        "project": "my-project",
                        "est_tokens": 500,
                        "timings_ms": {"total": 250.0},
                    },
                    sync=True,
                )
            record_project_host("my-project", str(proj_dir), "https://forum.example.org/latest", base_dir=self.h_dir)

        cands = suggest_headlessify_candidates(
            days=14, min_sessions=3, min_calls=10, log_dir=self.log_dir, sites_dir=self.sites_dir, base_dir=self.h_dir
        )
        self.assertEqual(len(cands), 1)
        c = cands[0]
        self.assertEqual(c["domain"], "forum.example.org")
        self.assertEqual(c["recommended_skill_scope"], "project")
        self.assertEqual(c["recommended_skill_dir"], str(proj_dir / ".agents" / "skills" / "site-forum-example-org"))
        self.assertFalse(c["skill_exists"])

        # Notice fires once, then throttles for 24h
        notice1 = maybe_skill_suggestion_notice(
            "https://forum.example.org/t/123",
            project_path=str(proj_dir),
            log_dir=self.log_dir,
            sites_dir=self.sites_dir,
            base_dir=self.h_dir,
        )
        self.assertIsNotNone(notice1)
        assert notice1 is not None
        self.assertIn("headlessify_skill_suggest", notice1)
        self.assertIn(str(proj_dir), notice1)
        notice2 = maybe_skill_suggestion_notice(
            "https://forum.example.org/t/456",
            project_path=str(proj_dir),
            log_dir=self.log_dir,
            sites_dir=self.sites_dir,
            base_dir=self.h_dir,
        )
        self.assertIsNone(notice2)

        # Save an adapter, then explicitly scaffold skill into the user's project folder
        save_adapter(
            {
                "domain": "forum.example.org",
                "actions": {
                    "latest": {
                        "description": "Latest forum topics",
                        "side_effect": "read",
                        "tier": "http",
                        "args": {"limit": {"type": "int", "default": 10}},
                        "request": {"method": "GET", "url": "https://forum.example.org/latest.json", "auth": {"kind": "public"}},
                        "extract": {"items": "topic_list.topics", "fields": ["id", "title"]},
                        "contract": {"status": 200, "content_type": "json"},
                        "verified": True,
                    }
                },
            },
            sites_dir=self.sites_dir,
        )
        res = scaffold_site_skill("forum.example.org", project_dir=proj_dir, sites_dir=self.sites_dir)
        self.assertTrue(res["ok"])
        skill_dir = Path(res["target_dir"])
        self.assertEqual(skill_dir, (proj_dir / ".agents" / "skills" / "site-forum-example-org").resolve())
        self.assertTrue((skill_dir / "SKILL.md").is_file())
        self.assertTrue((skill_dir / "scripts" / "run.py").is_file())
        self.assertTrue((skill_dir / "adapter.yaml").is_file() or (skill_dir / "adapter.json").is_file())
        # Once installed in the project folder, suggestion detects skill_exists=True
        cands_after = suggest_headlessify_candidates(
            days=14, min_sessions=3, min_calls=10, log_dir=self.log_dir, sites_dir=self.sites_dir, base_dir=self.h_dir
        )
        self.assertTrue(cands_after[0]["skill_exists"])

    def test_installed_site_by_slug_and_domain(self) -> None:
        sites = self.tmp / ".fmu" / "sites"
        sites.mkdir(parents=True)
        os.environ.pop("FMU_SITES_DIR")
        os.environ["FMU_HOME"] = str(sites.parent)
        # Unrelated malformed files must not prevent slug discovery.
        (sites / "a.yaml").write_text("actions: [", encoding="utf-8")
        for suffix in ("yaml", "yml", "json"):
            with self.subTest(suffix=suffix):
                path = sites / f"api.bilibili.com.{suffix}"
                actions = {"msg_replies": {"tier": "mv3_fetch"}, "custom": {"description": "保留"}}
                spec = {"domain": "api.bilibili.com", "actions": actions}
                raw = json.dumps(spec) if suffix == "json" else (
                    "domain: api.bilibili.com\nactions:\n"
                    "  msg_replies: {tier: mv3_fetch}\n  custom: {description: 保留}\n"
                )
                path.write_bytes(raw.encode())
                for name in ("api-bilibili-com", "api.bilibili.com"):
                    self.assertEqual(load_adapter(name), {**spec, "_path": str(path)})
                self.assertEqual(path.read_bytes(), raw.encode())
                path.unlink()

    def test_cli_explicit_yaml_adapter(self) -> None:
        path = self.tmp / "custom.yaml"
        raw = (
            "site: api-bilibili-com\ndomain: api.bilibili.com\nactions:\n"
            "  msg_replies: {tier: mv3_fetch}\n"
            "  custom_read:\n"
            f"    request: {{method: GET, url: 'http://127.0.0.1:{self.port}/api/topics'}}\n"
        ).encode()
        path.write_bytes(raw)
        result = subprocess.run(
            [sys.executable, str(ROOT / "bin/fmu"), "site", "run", "api-bilibili-com",
             "custom_read", "--adapter", str(path), "--json"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(json.loads(result.stdout)["status"], 200)
        self.assertEqual(path.read_bytes(), raw)

    def test_cli_site_and_headlessify_end_to_end(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC)
        env["FMU_HOME"] = str(self.tmp)
        env["FMU_SITES_DIR"] = str(self.sites_dir)
        env["FMU_LOG_DIR"] = str(self.log_dir)
        fmu_bin = str(ROOT / "bin" / "fmu")

        # 1. Analyze a saved HAR/JSONL trace with --probe --save
        trace_file = self.tmp / "trace.jsonl"
        trace_file.write_text(
            json.dumps(
                {
                    "url": f"http://127.0.0.1:{self.port}/api/topics?limit=2",
                    "method": "GET",
                    "status": 200,
                    "mime_type": "application/json",
                    "resource_type": "fetch",
                    "response_json": {"topic_list": {"topics": [{"id": 101, "title": "First Topic"}]}},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        r_ana = subprocess.run(
            [fmu_bin, "headlessify", "analyze", str(trace_file), "--probe", "--save", "--allow-sensitive"],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        self.assertEqual(r_ana.returncode, 0, r_ana.stderr)
        ana_doc = json.loads(r_ana.stdout)
        self.assertTrue(ana_doc["ok"])
        self.assertTrue(ana_doc["saved"])

        # 2. Run site via CLI shorthand `fmu site <site> <action> --json`
        r_run = subprocess.run(
            [fmu_bin, "site", "127.0.0.1", "topics", "--limit", "1", "--json"],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        self.assertEqual(r_run.returncode, 0, r_run.stderr)
        run_doc = json.loads(r_run.stdout)
        self.assertTrue(run_doc["ok"])
        self.assertEqual(len(run_doc["data"]), 1)

        # 3. Scaffold user-approved skill into a project folder via CLI
        proj = self.tmp / "proj-a"
        proj.mkdir()
        r_sk = subprocess.run(
            [fmu_bin, "headlessify", "skill", "127.0.0.1", "--project", str(proj), "--name", "site-mock-topics", "--json"],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        self.assertEqual(r_sk.returncode, 0, r_sk.stderr)
        sk_doc = json.loads(r_sk.stdout)
        self.assertTrue(sk_doc["ok"])
        self.assertTrue((proj / ".agents" / "skills" / "site-mock-topics" / "SKILL.md").is_file())


class TestMv3HeadlessifyExtension(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_log = os.environ.get("FMU_LOG_DIR")
        os.environ["FMU_LOG_DIR"] = self._tmp.name
        _MockApiHandler.drift_mode = False
        _MockApiHandler.post_hits = 0
        self.events: list[dict[str, object]] = []
        self.bridge = ExtensionWebSocketBridge(preferred_port=0, on_event=lambda m: self.events.append(m))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockApiHandler)
        self.port = self.server.server_address[1]
        self._srv_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._srv_thread.start()

    def tearDown(self) -> None:
        self.bridge.shutdown()
        self.server.shutdown()
        self.server.server_close()
        if self._prev_log is None:
            os.environ.pop("FMU_LOG_DIR", None)
        else:
            os.environ["FMU_LOG_DIR"] = self._prev_log
        self._tmp.cleanup()

    def _spawn_mv3_node(self, harness_js: str) -> subprocess.Popen[str]:
        proc = spawn_bg_node(harness_js, relay_port=self.bridge.port)
        self.assertTrue(self.bridge.wait_connected(timeout=4.0), "Node MV3 mock failed to connect")
        return proc

    def test_mv3_bg_fetch_capture_json_hint_and_idle_exemption(self) -> None:
        harness = """
const state = { networkEnableCalls: [], fetchEnableCalls: [], detachCalls: [], onEventListener: null };
globalThis.chrome = {
  storage: {
    session: { data: {}, async get(k) { return { [k]: this.data[k] }; }, async set(o) { Object.assign(this.data, o); } },
    local: { data: {}, async get(k) { return { [k]: this.data[k] }; }, async set(o) { Object.assign(this.data, o); } },
  },
  extension: { isAllowedFileSchemeAccess: async () => true },
  tabs: {
    query: async () => [{ id: 701, windowId: 70, groupId: -1, status: "complete", url: "https://forum.example.org/" }],
    get: async (id) => ({ id, windowId: 70, groupId: -1, status: "complete", url: "https://forum.example.org/" }),
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  tabGroups: { query: async () => [], update: async () => ({}) },
  windows: { getAll: async () => [{ id: 70, focused: false, type: "normal" }] },
  debugger: {
    attach: async () => {},
    detach: async (t) => { state.detachCalls.push(t.tabId); },
    sendCommand: async (_t, method, params) => {
      if (method === "Network.enable") { state.networkEnableCalls.push(params || {}); return {}; }
      if (method === "Fetch.enable") { state.fetchEnableCalls.push(params || {}); return {}; }
      if (method === "Network.getResponseBody") {
        return { body: JSON.stringify({ items: [{ id: 1, title: "Captured!" }] }), base64Encoded: false };
      }
      if (method === "Runtime.evaluate" && String(params.expression || "").includes("__getState")) {
        return { result: { value: state } };
      }
      if (method === "Runtime.evaluate" && String(params.expression || "").includes("__emitNet")) {
        const emit = state.onEventListener;
        emit({ tabId: 701 }, "Network.requestWillBeSent", {
          requestId: "r1",
          type: "Fetch",
          documentURL: "https://forum.example.org/",
          request: { method: "GET", url: "https://forum.example.org/api/latest.json", headers: { Accept: "application/json" } }
        });
        emit({ tabId: 701 }, "Network.requestWillBeSentExtraInfo", {
          requestId: "r1",
          headers: { Cookie: "sid=secret123; ct0=csrf999", "X-Csrf-Token": "csrf999" }
        });
        emit({ tabId: 701 }, "Network.responseReceived", {
          requestId: "r1",
          type: "Fetch",
          response: { status: 200, url: "https://forum.example.org/api/latest.json", mimeType: "application/json" }
        });
        emit({ tabId: 701 }, "Network.loadingFinished", { requestId: "r1" });
        // Cross-site tracker JSON must NOT emit jsonEndpointHint
        emit({ tabId: 701 }, "Network.requestWillBeSent", {
          requestId: "r2",
          type: "Fetch",
          documentURL: "https://forum.example.org/",
          request: { method: "GET", url: "https://consentcdn.cookiebot.com/settings.json", headers: {} }
        });
        emit({ tabId: 701 }, "Network.responseReceived", {
          requestId: "r2",
          type: "Fetch",
          response: { status: 200, url: "https://consentcdn.cookiebot.com/settings.json", mimeType: "application/json" }
        });
        return { result: { value: true } };
      }
      if (method === "Runtime.evaluate" && String(params.expression || "").includes("__runIdleDetach")) {
        return { result: { value: await detachIdleDebuggers(Date.now() + 9999999, 1000) } };
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: (fn) => { state.onEventListener = fn; } },
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: {
    getManifest: () => ({ version: "0.5.13" }),
    onInstalled: { addListener: () => {} },
    onStartup: { addListener: () => {} },
  },
};
"""
        proc = self._spawn_mv3_node(harness)
        try:
            # 1. Zero-tab bgFetch against live local HTTP server (compact JSON omits duplicate body)
            bf = self.bridge.call_rpc("bgFetch", {"url": f"http://127.0.0.1:{self.port}/api/topics"}, timeout=5.0)
            self.assertTrue(bf["ok"])
            self.assertEqual(bf["status"], 200)
            self.assertIsNone(bf["body"])
            self.assertGreater(bf["rawBytes"], 0)
            self.assertEqual(bf["json"]["topic_list"]["topics"][0]["title"], "First Topic")

            # 2. Start network capture: bumps Network.enable buffer, does not re-call Fetch.enable extra times
            st = self.bridge.call_rpc("startNetworkCapture", {"tabId": 701}, timeout=5.0)
            self.assertTrue(st["ok"])
            self.assertTrue(st["capturing"])

            # 3. Idle detach exempts capturing tab!
            det = self.bridge.call_rpc("cdp", {"tabId": 701, "cdpMethod": "Runtime.evaluate", "cdpParams": {"expression": "__runIdleDetach"}}, timeout=5.0)
            self.assertEqual(det["result"]["value"], 0)

            # 4. Trigger synthetic CDP network events -> emits jsonEndpointHint ONLY for same-site (not cookiebot)
            self.bridge.call_rpc("cdp", {"tabId": 701, "cdpMethod": "Runtime.evaluate", "cdpParams": {"expression": "__emitNet"}}, timeout=5.0)
            time.sleep(0.15)
            types = [e.get("type") for e in self.events]
            self.assertIn("jsonEndpointHint", types)
            self.assertIn("networkCapture", types)
            hint_urls = [e.get("url") for e in self.events if e.get("type") == "jsonEndpointHint"]
            self.assertEqual(hint_urls, ["https://forum.example.org/api/latest.json"])

            # 5. Stop capture resets Network.enable buffers to 0 and returns captured records
            stopped = self.bridge.call_rpc("stopNetworkCapture", {"tabId": 701}, timeout=5.0)
            self.assertTrue(stopped["ok"])
            self.assertFalse(stopped["capturing"])
            self.assertEqual(len(stopped["records"]), 1)
            self.assertIn("Captured!", stopped["records"][0]["response_body"])

            st_out = self.bridge.call_rpc("cdp", {"tabId": 701, "cdpMethod": "Runtime.evaluate", "cdpParams": {"expression": "__getState"}}, timeout=5.0)
            net_calls = st_out["result"]["value"]["networkEnableCalls"]
            self.assertTrue(any(c.get("maxTotalBufferSize", 0) > 0 for c in net_calls))
            self.assertEqual(net_calls[-1].get("maxTotalBufferSize"), 0)
            self.assertEqual(st_out["result"]["value"]["detachCalls"], [])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except Exception:
                proc.kill()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


class TestHeadlessifyHardeningAndAttribution(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fmu-hl-harden-")
        self.root = Path(self._tmp.name)
        self.sites_dir = self.root / "sites"
        self.log_dir = self.root / "logs"
        self.h_dir = self.root / "headlessify"
        self.sites_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._prev_log_dir = os.environ.get("FMU_PERF_LOG_DIR")
        os.environ["FMU_PERF_LOG_DIR"] = str(self.log_dir)

    def tearDown(self) -> None:
        if self._prev_log_dir is None:
            os.environ.pop("FMU_PERF_LOG_DIR", None)
        else:
            os.environ["FMU_PERF_LOG_DIR"] = self._prev_log_dir
        self._tmp.cleanup()

    def test_starter_site_adapters_secret_free(self) -> None:
        import yaml

        site_files = sorted((ROOT / "sites").glob("*.yaml"))
        self.assertGreaterEqual(len(site_files), 8)
        for path in site_files:
            with self.subTest(adapter=path.name):
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                self.assertIsInstance(data, dict)
                self.assertEqual(audit_adapter_for_secrets(data), [])

    def test_sensitive_query_scrub_audit_and_auto_learn_filters(self) -> None:
        ev = scrub_network_event(
            {
                "url": "https://buy.example.com/cgi/v2/getRegion?t=1796402389535&uin=450200633019&csrfCode=903076709&region=us&brp=3z4izIlSNkqM7I3g5eKzglIHK25NDi9pHSv55b/y6+vUf3UKUaywGAiRVIziohfj&enc_state=9z4izIlSNkqM7I3g5eKzglIHK25NDi9pHSv55b/y6+vUf3UKUaywGAiRVIziohfj",
                "method": "GET",
                "status": 200,
                "mime_type": "application/json",
            }
        )
        self.assertNotIn("t", ev["query"])
        self.assertEqual(ev["query"]["uin"], "{{uin}}")
        self.assertEqual(ev["query"]["csrfCode"], "{{csrfCode}}")
        self.assertEqual(ev["query"]["brp"], "{{brp}}")
        self.assertEqual(ev["query"]["enc_state"], "<redacted>")
        self.assertEqual(ev["query"]["region"], "us")

        dirty = {
            "schema_version": 1,
            "site": "buy-example-com",
            "domain": "buy.example.com",
            "actions": {
                "get_region": {
                    "request": {
                        "method": "GET",
                        "url": "https://buy.example.com/cgi/v2/getRegion",
                        "query": {
                            "csrfCode": "903076709",
                            "payment_source_id": "1055730079566663770",
                            "brp": "3z4izIlSNkqM7I3g5eKzglIHK25NDi9pHSv55b/y6+vUf3UKUaywGAiRVIziohfj",
                        },
                    }
                }
            },
        }
        viols = audit_adapter_for_secrets(dirty)
        self.assertTrue(any("csrfCode" in v for v in viols), viols)
        self.assertTrue(any("payment_source_id" in v for v in viols), viols)
        self.assertTrue(any("brp" in v for v in viols), viols)

        learner = AutoHeadlessifier(sites_dir=self.sites_dir, enabled=True)
        bad_urls = [
            "https://www.trivago.com/_next/data/dailyrelease-55f63186/en-US/bng/hotel-foo.json",
            "https://www.trivago.com/bng/%E9%A3%AF%E5%BA%97-stonebridge.json",
            "https://www.trivago.com/api/hotel-stonebridge-inn-a-destination-residence-snowmass.json",
            "https://buy.tencentcloud.com/cgi/v2/getRegion?csrfCode=903076709&uin=12345",
            "https://discord.com/api/v9/store/skus?payment_source_id=12345",
            "https://www.super.com/api/trpc/getDeals?input=" + ("x" * 240),
        ]
        for u in bad_urls:
            dom = u.split("/")[2]
            accepted = learner.on_json_endpoint_hint(u, page_url=f"https://{dom}/")
            self.assertFalse(accepted, f"Expected auto-learn to reject {u}")

    def test_persistent_429_and_502_return_transient_error_not_drift(self) -> None:
        adapter = {
            "schema_version": 1,
            "site": "rate-example-org",
            "domain": "rate.example.org",
            "rate_limit_ms": 10,
            "actions": {
                "notifications": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "args": {},
                    "request": {"method": "GET", "url": "https://rate.example.org/notifications.json"},
                    "contract": {"status": 200, "content_type": "json", "required_keys": ["notifications"]},
                    "fallback": "browser",
                    "verified": True,
                }
            },
        }
        save_adapter(adapter, sites_dir=self.sites_dir, merge=False)

        calls = {"n": 0}

        def fake_429(_url: str, _opts: dict[str, Any]) -> dict[str, Any]:
            calls["n"] += 1
            return {"ok": False, "status": 429, "headers": {"retry-after": "0.5"}, "body": "rate limited"}

        res_429 = run_site_action(
            "rate.example.org",
            "notifications",
            sites_dir=self.sites_dir,
            bg_fetch_fn=fake_429,
        )
        self.assertEqual(calls["n"], 2)
        self.assertFalse(res_429["ok"])
        self.assertTrue(res_429["transient_error"])
        self.assertTrue(res_429["rate_limited"])
        self.assertFalse(res_429["drift_detected"])
        self.assertNotIn("heal_command", res_429)

        def fake_502(_url: str, _opts: dict[str, Any]) -> dict[str, Any]:
            return {"ok": False, "status": 502, "body": "bad gateway"}

        res_502 = run_site_action(
            "rate.example.org",
            "notifications",
            sites_dir=self.sites_dir,
            bg_fetch_fn=fake_502,
        )
        self.assertFalse(res_502["ok"])
        self.assertTrue(res_502["transient_error"])
        self.assertFalse(res_502["rate_limited"])
        self.assertFalse(res_502["drift_detected"])

    def test_plugin_and_delegate_temp_paths_excluded_from_project_attribution(self) -> None:
        from fmu.sessions import is_non_workspace_path, project_root

        plugin_dir = str(Path.home() / ".gemini" / "config" / "plugins" / "faster-mac-use")
        delegate_dir = "/private/var/folders/nr/abc/T/gpt-delegate-cua-xyz/reddit"
        self.assertTrue(is_non_workspace_path(plugin_dir))
        self.assertTrue(is_non_workspace_path(delegate_dir))
        self.assertIsNone(project_root(plugin_dir))
        self.assertIsNone(project_root(delegate_dir))

        record_project_host("faster-mac-use", plugin_dir, "https://colab.research.google.com/", base_dir=self.h_dir)
        record_project_host("reddit", delegate_dir, "https://old.reddit.com/", base_dir=self.h_dir)
        pfile = self.h_dir / "headlessify" / "projects.json"
        self.assertFalse(pfile.exists())

    def test_auto_headlessifier_min_hits_and_tier0_skip(self) -> None:
        learner = AutoHeadlessifier(sites_dir=self.sites_dir, enabled=True, min_hits=2, skip_tier0=True)
        # Tier-0 CLI domains (github.com, discord.com, linux.do) are skipped in passive auto-learning
        self.assertFalse(learner.on_json_endpoint_hint("https://github.com/api/repos", page_url="https://github.com/"))
        self.assertFalse(learner.on_json_endpoint_hint("https://discord.com/api/v9/channels", page_url="https://discord.com/"))
        self.assertFalse(learner.on_json_endpoint_hint("https://linux.do/latest.json", page_url="https://linux.do/"))
        # New non-tier0 domain requires >= min_hits visits before queuing probe
        self.assertFalse(learner.on_json_endpoint_hint("https://shop.example.org/api/items", page_url="https://shop.example.org/"))
        self.assertTrue(learner.on_json_endpoint_hint("https://shop.example.org/api/items", page_url="https://shop.example.org/"))


if __name__ == "__main__":
    unittest.main()
