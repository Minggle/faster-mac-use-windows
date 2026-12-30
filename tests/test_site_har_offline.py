# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for Site2CLI HAR privacy scrubbing, capture store, offline re-engineering, and --dry-run preflight."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlencode

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import cli, headlessify as hf, site_har, site_preflight, site_privacy, site_registry, site_vet  # noqa: E402


def _run_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "argv", ["fmu", *argv])
    rc = cli._dispatch_cli(None, help_requested=False)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def _sample_sensitive_har() -> tuple[dict[str, Any], list[str]]:
    """Build a realistic HAR with every major secret class + structural API metadata."""
    jwt_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyXzQyIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    stripe_key = "sk_" + "live_" + "51AbCdEfGhIjKlMnOpQrStUvWx"
    csrf_secret = "csrf_live_value_998877"
    sid_secret = "sess_cookie_secret_112233"
    basic_secret = "dXNlcjpzdXBlcl9zZWNyZXQ="
    user_pw = "MyUltraSecretPass!99"
    otp_val = "482913"
    api_key_q = "ak_query_secret_55667788"
    user_email = "real.person@privatecorp.org"

    secrets_list = [
        jwt_tok,
        stripe_key,
        csrf_secret,
        sid_secret,
        basic_secret,
        user_pw,
        otp_val,
        api_key_q,
        user_email,
        "alice:hunter2",
        "hunter2",
    ]

    resp1_json = {
        "items": [
            {"id": 101, "title": "Widget Alpha", "price": 29.5, "owner_email": user_email},
            {"id": 102, "title": "Widget Beta", "price": 49.0, "owner_email": user_email},
        ],
        "paging": {"nextPageToken": "page_cursor_002"},
        "session_token": jwt_tok,
    }
    resp2_json = {
        "items": [{"id": 103, "title": "Widget Gamma", "price": 19.0}],
        "paging": {"nextPageToken": "page_cursor_003"},
    }
    encoded_resp1 = base64.b64encode(json.dumps(resp1_json).encode("utf-8")).decode("ascii")

    har = {
        "log": {
            "version": "1.2",
            "creator": {"name": "chrome-devtools", "version": "130"},
            "entries": [
                {
                    "startedDateTime": "2026-12-29T10:00:00Z",
                    "time": 42.5,
                    "request": {
                        "method": "GET",
                        "url": f"https://alice:hunter2@api.acme.test/v1/catalog/12?q=alpha&page=1&api_key={api_key_q}&pageToken=page_cursor_001",
                        "headers": [
                            {"name": "Accept", "value": "application/json"},
                            {"name": "Cookie", "value": f"sid={sid_secret}; csrftoken={csrf_secret}"},
                            {"name": "X-CSRF-Token", "value": csrf_secret},
                            {"name": "X-API-Key", "value": stripe_key},
                        ],
                        "cookies": [
                            {"name": "sid", "value": sid_secret},
                            {"name": "csrftoken", "value": csrf_secret},
                        ],
                        "queryString": [
                            {"name": "q", "value": "alpha"},
                            {"name": "page", "value": "1"},
                            {"name": "api_key", "value": api_key_q},
                            {"name": "pageToken", "value": "page_cursor_001"},
                        ],
                    },
                    "response": {
                        "status": 200,
                        "headers": [
                            {"name": "Content-Type", "value": "application/json"},
                            {"name": "Set-Cookie", "value": f"sid={sid_secret}; Path=/; HttpOnly; Secure; SameSite=Lax"},
                        ],
                        "cookies": [{"name": "sid", "value": sid_secret, "httpOnly": True}],
                        "content": {
                            "mimeType": "application/json",
                            "encoding": "base64",
                            "text": encoded_resp1,
                        },
                    },
                },
                {
                    "startedDateTime": "2026-12-29T10:00:01Z",
                    "time": 38.0,
                    "request": {
                        "method": "GET",
                        "url": f"https://api.acme.test/v1/catalog/13?q=beta&page=2&api_key={api_key_q}&pageToken=page_cursor_002",
                        "headers": [
                            {"name": "Accept", "value": "application/json"},
                            {"name": "Cookie", "value": f"sid={sid_secret}; csrftoken={csrf_secret}"},
                            {"name": "X-CSRF-Token", "value": csrf_secret},
                        ],
                    },
                    "response": {
                        "status": 200,
                        "headers": [{"name": "Content-Type", "value": "application/json"}],
                        "content": {
                            "mimeType": "application/json",
                            "text": json.dumps(resp2_json),
                        },
                    },
                },
                {
                    "startedDateTime": "2026-12-29T10:00:02Z",
                    "time": 55.0,
                    "request": {
                        "method": "POST",
                        "url": "https://api.acme.test/v1/verify",
                        "headers": [
                            {"name": "Content-Type", "value": "application/json"},
                            {"name": "Authorization", "value": f"Bearer {jwt_tok}"},
                            {"name": "Proxy-Authorization", "value": f"Basic {basic_secret}"},
                        ],
                        "postData": {
                            "mimeType": "application/json",
                            "text": json.dumps({"username": "demo", "password": user_pw, "otp": otp_val, "tag": "checkout"}),
                        },
                    },
                    "response": {
                        "status": 200,
                        "headers": [{"name": "Content-Type", "value": "application/json"}],
                        "content": {"mimeType": "application/json", "text": json.dumps({"verified": True, "access_token": jwt_tok})},
                    },
                },
                {
                    "startedDateTime": "2026-12-29T10:00:03Z",
                    "time": 12.0,
                    "request": {
                        "method": "POST",
                        "url": "https://api.acme.test/v1/form-step",
                        "headers": [{"name": "Content-Type", "value": "application/x-www-form-urlencoded"}],
                        "postData": {
                            "mimeType": "application/x-www-form-urlencoded",
                            "text": urlencode({"user": "demo", "password": user_pw, "otp": otp_val}),
                            "params": [
                                {"name": "user", "value": "demo"},
                                {"name": "password", "value": user_pw},
                                {"name": "otp", "value": otp_val},
                            ],
                        },
                    },
                    "response": {
                        "status": 200,
                        "headers": [{"name": "Content-Type", "value": "application/json"}],
                        "content": {"mimeType": "application/json", "text": json.dumps({"ok": True})},
                    },
                },
            ],
        }
    }
    return har, secrets_list


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "fmu-home"
    monkeypatch.setenv("FMU_HOME", str(home))
    monkeypatch.delenv("FMU_SITES_DIR", raising=False)
    monkeypatch.delenv("FMU_CAPTURES_DIR", raising=False)
    return home


# --- 1. Privacy Scrubber -------------------------------------------------------------------------

def test_privacy_scrubber_deterministic_zero_leaks_preserves_metadata():
    raw_har, secret_values = _sample_sensitive_har()

    # Unscrubbed HAR must be flagged by verify_har_scrubbed
    pre_findings = site_privacy.verify_har_scrubbed(raw_har)
    assert pre_findings

    scrubbed_1 = site_privacy.scrub_har(raw_har)
    scrubbed_2 = site_privacy.scrub_har(raw_har)
    assert scrubbed_1 == scrubbed_2  # strictly deterministic

    # Verify zero leaked secrets anywhere in serialized HAR
    serialized = json.dumps(scrubbed_1, ensure_ascii=False)
    for secret in secret_values:
        assert secret not in serialized, f"Leaked secret in scrubbed HAR: {secret!r}"
    assert site_privacy.verify_har_scrubbed(scrubbed_1) == []

    # Archive-level metadata
    log_meta = scrubbed_1["log"]["_fmu"]
    assert log_meta["scrubbed"] is True
    assert log_meta["domains"] == ["api.acme.test"]
    assert log_meta["stats"]["headers_scrubbed"] >= 3
    assert log_meta["stats"]["cookies_scrubbed"] >= 4
    assert log_meta["stats"]["body_fields_scrubbed"] >= 4
    assert log_meta["stats"]["query_params_scrubbed"] >= 2

    # Entry 0: cookie_to_header CSRF binding + cookie_names + Set-Cookie attributes + base64 decoded shape + pagination token kept
    e0 = scrubbed_1["log"]["entries"][0]
    m0 = e0["_fmu"]
    assert m0["auth_scheme"] == "cookie_to_header"
    assert m0["cookie_names"] == ["csrftoken", "sid"]
    assert m0["set_cookie_names"] == ["sid"]
    assert m0["csrf_bindings"] == [{"header": "x-csrf-token", "cookie": "csrftoken"}]
    assert "items" in m0["endpoint"]["response_shape"]
    assert "pageToken=page_cursor_001" in e0["request"]["url"]
    assert "alice" not in e0["request"]["url"]
    assert "encoding" not in e0["response"]["content"]  # decoded & scrubbed

    # Matching stand-in between Cookie csrftoken and X-CSRF-Token survives for offline compiler
    h0 = {h["name"].lower(): h["value"] for h in e0["request"]["headers"]}
    cookie_map = hf._parse_cookie_header(h0["cookie"])
    assert cookie_map["csrftoken"] == h0["x-csrf-token"]
    assert cookie_map["csrftoken"].startswith("hidden_")

    # Set-Cookie preserves attributes without leaking value
    rh0 = {h["name"].lower(): h["value"] for h in e0["response"]["headers"]}
    assert "HttpOnly" in rh0["set-cookie"] and "SameSite=Lax" in rh0["set-cookie"]
    assert f"sid={cookie_map['sid']}" in rh0["set-cookie"]

    # Entry 2: Bearer scheme preserved & identical JWT stand-in across Authorization header and response body
    e2 = scrubbed_1["log"]["entries"][2]
    assert e2["_fmu"]["auth_scheme"] == "Bearer"
    h2 = {h["name"].lower(): h["value"] for h in e2["request"]["headers"]}
    assert h2["authorization"].startswith("Bearer hidden_")
    assert h2["proxy-authorization"].startswith("Basic hidden_")
    bearer_standin = h2["authorization"].split(" ", 1)[1]
    assert json.loads(e2["response"]["content"]["text"])["access_token"] == bearer_standin


def test_events_to_har_and_scrub_event_roundtrip():
    ev = {
        "url": "https://api.example.test/v1/profile?api_key=rawkey123456&tab=overview",
        "method": "POST",
        "status": 200,
        "ms": 23.4,
        "mime_type": "application/json",
        "request_headers": {
            "Authorization": "Bearer super_secret_token_999999",
            "Content-Type": "application/json",
        },
        "request_body": {"query": "hello", "password": "secret-password-42"},
        "response_json": {"user": {"id": 7, "name": "Ada"}},
    }
    clean = site_privacy.scrub_event(ev)
    text = json.dumps(clean)
    assert "rawkey123456" not in text
    assert "super_secret_token_999999" not in text
    assert "secret-password-42" not in text
    assert clean["_fmu"]["auth_scheme"] == "Bearer"
    assert clean["response_json"] == {"user": {"id": 7, "name": "Ada"}}


# --- 2. HAR Capture Store & CLI Reuse (list/show/--save-har) -------------------------------------

def test_har_capture_store_save_list_show_and_cli(isolated_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    raw_har, secret_values = _sample_sensitive_har()

    meta = site_har.save_capture(
        raw_har,
        run_id="acme_trace_01",
        source_url="https://api.acme.test/v1/catalog/12",
        name="acme-api",
    )
    assert meta["run_id"] == "acme_trace_01"
    assert meta["scrubbed"] is True
    assert meta["domains"] == ["api.acme.test"]
    assert meta["entry_count"] == 4
    har_file = Path(meta["path"])
    assert har_file.is_file()
    raw_disk = har_file.read_text(encoding="utf-8")
    for secret in secret_values:
        assert secret not in raw_disk

    # Existing `fmu site list` and `fmu site list --json` remain intact for adapters
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "list", "--json"])
    assert rc == 0 and json.loads(out) == []

    # `fmu site list --captures --json` and `fmu site captures --json` list saved HARs with search
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "list", "--captures", "--domain", "api.acme.test", "--json"])
    assert rc == 0
    caps = json.loads(out)
    assert len(caps) == 1 and caps[0]["run_id"] == "acme_trace_01"

    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "captures", "--query", "catalog", "--json"])
    assert rc == 0 and len(json.loads(out)) == 1

    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "captures", "--query", "nonexistent", "--json"])
    assert rc == 0 and json.loads(out) == []

    # Unified `fmu site list --all --json` returns both adapters and captures
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "list", "--all", "--json"])
    assert rc == 0
    unified = json.loads(out)
    assert unified["adapters"] == [] and len(unified["captures"]) == 1

    # `fmu site show <run_id> --json` works directly for capture run_ids (without breaking site adapter show)
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "show", "acme_trace_01", "--json"])
    assert rc == 0
    shown = json.loads(out)
    assert shown["run_id"] == "acme_trace_01"
    assert shown["scrubbed"] is True
    assert any(ep["path"] == "/v1/catalog/12" and ep["auth_scheme"] == "cookie_to_header" for ep in shown["endpoints"])
    assert "entries" not in shown

    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "show", "acme_trace_01", "--entries", "--json"])
    assert rc == 0
    shown_full = json.loads(out)
    assert len(shown_full["entries"]) == 4


def test_learn_save_har_direct_and_chrome_capture(isolated_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    # Direct T1 JSON endpoint with --save-har saves redacted HAR + compiles adapter
    monkeypatch.setattr(
        hf,
        "execute_http_tier1",
        lambda url, **kw: {
            "ok": True,
            "url": url,
            "status": 200,
            "contentType": "application/json",
            "ms": 18,
            "json": {"items": [{"id": 1, "title": "Direct Post"}]},
        },
    )
    rc, out, err = _run_cli(
        monkeypatch,
        capsys,
        ["learn", "https://api.direct.test/v1/posts?q=ai", "--name", "direct-api", "--save-har", "--json"],
    )
    assert rc == 0, err
    res = json.loads(out)
    assert res["ok"] is True
    assert res["har_scrubbed"] is True
    assert res["har_run_id"]
    assert Path(res["har_path"]).is_file()

    # Stored capture is immediately inspectable via `fmu site show <run_id> --json`
    rc, show_out, _ = _run_cli(monkeypatch, capsys, ["site", "show", res["har_run_id"], "--json"])
    assert rc == 0
    assert json.loads(show_out)["run_id"] == res["har_run_id"]


# --- 3. Offline Re-Engineering (`fmu site re-engineer`) ------------------------------------------

def test_offline_reengineer_from_run_id_and_raw_har(isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    raw_har, secret_values = _sample_sensitive_har()
    meta = site_har.save_capture(raw_har, run_id="acme_offline_01", source_url="https://api.acme.test")

    # Prove 0 network hits & 0 daemon/browser calls by poisoning both!
    monkeypatch.setattr(cli, "execute_via_daemon", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("daemon must not be called offline")))
    monkeypatch.setattr(hf, "execute_http_tier1", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("network must not be called offline")))

    # Preview via --dry-run (writes 0 files)
    rc, out, err = _run_cli(
        monkeypatch,
        capsys,
        ["site", "re-engineer", meta["run_id"], "--name", "acme-store", "--endpoint", "/catalog/", "--dry-run", "--json"],
    )
    assert rc == 0, err
    preview = json.loads(out)
    assert preview["ok"] is True
    assert preview["offline"] is True
    assert preview["dry_run"] is True
    assert preview["tabs_opened"] == 0
    assert preview["network_hits"] == 0
    assert preview["saved"] == []
    assert preview["actions"] == {"api.acme.test": ["catalog"]}
    assert hf.load_adapter("acme-store") is None

    # Save compiled adapter offline
    rc, out, err = _run_cli(
        monkeypatch,
        capsys,
        ["site", "re-engineer", meta["run_id"], "--name", "acme-store", "--endpoint", "/catalog/", "--json"],
    )
    assert rc == 0, err
    saved_res = json.loads(out)
    assert saved_res["ok"] is True
    assert saved_res["tabs_opened"] == 0
    assert saved_res["network_hits"] == 0
    assert len(saved_res["saved"]) == 1
    assert saved_res["diff"]["api.acme.test"]["added"] == ["catalog"]

    adapter = hf.load_adapter("acme-store")
    assert adapter is not None
    act = adapter["actions"]["catalog"]
    assert act["samples"] == 2
    assert act["args"]["id"]["type"] == "int"
    assert act["pagination"]["mode"] == "page"
    assert act["request"]["auth"] == {
        "kind": "cookie_to_header",
        "bindings": [{"header": "x-csrf-token", "cookie": "csrftoken"}],
    }
    assert hf.audit_adapter_for_secrets(adapter) == []
    assert site_vet.vet_adapter(adapter, strict_pure_data=True).ok is True
    # `fmu site show <site> --json` still exports the installed adapter cleanly
    rc, show_site_out, _ = _run_cli(monkeypatch, capsys, ["site", "show", "acme-store", "--json"])
    assert rc == 0 and json.loads(show_site_out)["site"] == "acme-store"

    # Re-engineering a second endpoint from a RAW (unscrubbed) .har path scrubs at boundary & merges cleanly
    raw_file = tmp_path / "raw_devtools.har"
    raw_file.write_text(json.dumps(raw_har), encoding="utf-8")
    rc, out, err = _run_cli(
        monkeypatch,
        capsys,
        ["site", "re-engineer", str(raw_file), "--name", "acme-store", "--endpoint", "/verify", "--json"],
    )
    assert rc == 0, err
    merged_res = json.loads(out)
    assert merged_res["ok"] is True
    assert merged_res["diff"]["api.acme.test"]["added"] == ["post_verify"]

    # Both sibling actions exist and zero raw secrets leaked into saved adapter
    merged_adapter = hf.load_adapter("acme-store")
    assert merged_adapter is not None
    assert set(merged_adapter["actions"]) == {"catalog", "post_verify"}
    assert merged_adapter["actions"]["post_verify"]["request"]["auth"] == {
        "kind": "header_token",
        "header": "authorization",
        "scheme": "Bearer",
    }
    adapter_text = json.dumps(merged_adapter)
    for secret in secret_values:
        assert secret not in adapter_text


# --- 4. Preflight Self-Check (`--dry-run`) -------------------------------------------------------

def test_preflight_capture_dry_run_valid_and_invalid(isolated_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    # Poison daemon & HTTP to prove --dry-run makes zero network/browser calls
    monkeypatch.setattr(cli, "execute_via_daemon", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no daemon call on dry-run")))
    monkeypatch.setattr(hf, "execute_http_tier1", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no HTTP call on dry-run")))

    # Save a cached capture for api.acme.test so preflight suggests offline reuse
    raw_har, _ = _sample_sensitive_har()
    site_har.save_capture(raw_har, run_id="acme_reuse_99", source_url="https://api.acme.test/v1/catalog/12")

    rc, out, err = _run_cli(
        monkeypatch,
        capsys,
        ["learn", "https://api.acme.test/v1/catalog/12", "--name", "acme-api", "--save-har", "--dry-run", "--json"],
    )
    assert rc == 0, err
    pf = json.loads(out)
    assert pf["ok"] is True
    assert pf["dry_run"] is True
    assert pf["tabs_opened"] == 0
    assert pf["network_hits"] == 0
    assert pf["target"]["domain"] == "api.acme.test"
    assert pf["reusable_captures"] and pf["reusable_captures"][0]["run_id"] == "acme_reuse_99"
    assert pf["save_har"]["mode"] == "captures_store"

    # Invalid URL & embedded credentials fail preflight cleanly
    rc, out, _ = _run_cli(monkeypatch, capsys, ["learn", "ftp://bad.test/path", "--dry-run"])
    assert rc == 1
    bad = json.loads(out)
    assert bad["ok"] is False and any("http://" in e for e in bad["errors"])

    rc, out, _ = _run_cli(monkeypatch, capsys, ["learn", "https://user:pass@api.acme.test/v1", "--dry-run"])
    assert rc == 1
    assert json.loads(out)["ok"] is False

    # `headlessify probe --dry-run` rejects secret header literals without calling daemon
    rc, out, _ = _run_cli(
        monkeypatch,
        capsys,
        ["headlessify", "probe", "https://api.acme.test/v1/items", "--headers", '{"Authorization": "Bearer secret_token_1234567890"}', "--dry-run"],
    )
    assert rc == 1
    assert json.loads(out)["ok"] is False


def test_preflight_call_dry_run_valid_missing_args_and_bridge_tier(isolated_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.setattr(cli, "execute_via_daemon", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no daemon call on dry-run")))
    monkeypatch.setattr(hf, "execute_http_tier1", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no HTTP call on dry-run")))

    adapter = {
        "schema_version": 1,
        "site": "demo-shop",
        "domain": "api.demoshop.test",
        "actions": {
            "search": {
                "side_effect": "read",
                "tier": "http",
                "args": {"q": {"type": "string", "required": True}, "limit": {"type": "int", "default": 10}},
                "request": {
                    "method": "GET",
                    "url": "https://api.demoshop.test/v1/search",
                    "query": {"q": "{{q}}", "limit": "{{limit}}"},
                    "auth": {"kind": "public"},
                },
            },
            "orders": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "request": {
                    "method": "GET",
                    "url": "https://api.demoshop.test/v1/orders",
                    "auth": {"kind": "chrome_session"},
                },
            },
            "create_item": {
                "side_effect": "write",
                "tier": "http",
                "request": {
                    "method": "POST",
                    "url": "https://api.demoshop.test/v1/items",
                    "auth": {"kind": "public"},
                },
            },
        },
    }
    hf.save_adapter(adapter, merge=False)

    # Valid T1 HTTP call dry-run
    rc, out, err = _run_cli(monkeypatch, capsys, ["site", "demo-shop", "search", "--arg", "q", "laptop", "--dry-run"])
    assert rc == 0, err
    pf = json.loads(out)
    assert pf["ok"] is True
    assert pf["dry_run"] is True
    assert pf["tabs_opened"] == 0
    assert pf["network_hits"] == 0
    assert pf["spec_valid"] is True
    assert pf["request"]["url"] == "https://api.demoshop.test/v1/search?q=laptop&limit=10"
    assert pf["readiness"]["needs_bridge"] is False
    assert pf["readiness"]["ready"] is True

    # Missing required arg fails dry-run cleanly
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "demo-shop", "search", "--dry-run"])
    assert rc == 1
    bad_args = json.loads(out)
    assert bad_args["ok"] is False
    assert any("Missing required argument" in e for e in bad_args["errors"])

    # Invalid arg type fails dry-run cleanly
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "demo-shop", "search", "--arg", "q", "x", "--arg", "limit", "notanint", "--dry-run"])
    assert rc == 1
    assert json.loads(out)["ok"] is False

    # T2 mv3_fetch call dry-run flags bridge readiness without launching Chrome
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "demo-shop", "orders", "--dry-run"])
    assert rc == 0
    pf_mv3 = json.loads(out)
    assert pf_mv3["readiness"]["needs_bridge"] is True
    assert pf_mv3["readiness"]["ready"] is False
    assert any("Chrome MV3 bridge" in w for w in pf_mv3["warnings"])

    # Write action dry-run flags requires_confirm_write
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "demo-shop", "create_item", "--dry-run"])
    assert rc == 0
    pf_write = json.loads(out)
    assert pf_write["requires_confirm_write"] is True
    assert any("--confirm-write" in w for w in pf_write["warnings"])

    # Unknown site fails dry-run with install hint
    rc, out, _ = _run_cli(monkeypatch, capsys, ["site", "preflight", "missing-site", "feed"])
    assert rc == 1
    assert json.loads(out)["ok"] is False


def test_public_har_reengineer_passes_community_registry_audit_and_cli_help(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    public_har = {
        "log": {
            "version": "1.2",
            "entries": [
                {
                    "request": {"method": "GET", "url": "https://pub.example.test/v1/articles?q=python", "headers": []},
                    "response": {
                        "status": 200,
                        "headers": [{"name": "Content-Type", "value": "application/json"}],
                        "content": {"mimeType": "application/json", "text": json.dumps({"items": [{"id": 1, "title": "Hello"}]})},
                    },
                }
            ],
        }
    }
    har_path = tmp_path / "pub.har"
    har_path.write_text(json.dumps(public_har), encoding="utf-8")
    res = site_har.reengineer_from_har(har_path, name="pub-news")
    assert res["ok"] is True
    adapter = hf.load_adapter("pub-news")
    assert adapter is not None
    clean_adapter = {k: v for k, v in adapter.items() if not k.startswith("_")}
    assert hf.audit_adapter_for_secrets(clean_adapter) == []
    assert site_registry.audit_adapter_for_secrets(clean_adapter) == []
    assert site_vet.vet_adapter(clean_adapter, strict_pure_data=True).ok is True

    rc, help_out, _ = _run_cli(monkeypatch, capsys, ["site", "--help"])
    assert rc == 0
    assert "re-engineer" in help_out and "--save-har" in help_out and "--dry-run" in help_out


def test_daemon_stop_capture_save_har(isolated_home: Path):
    from fmu.cua_runtime import FasterMacUseRuntime

    rt = object.__new__(FasterMacUseRuntime)

    class _FakeBrowser:
        def stop_network_capture(self, tab_id: str) -> dict[str, Any]:
            return {
                "ok": True,
                "tabId": tab_id,
                "records": [
                    {
                        "url": "https://api.daemon.test/v1/feed?api_key=leak999999",
                        "method": "GET",
                        "status": 200,
                        "mime_type": "application/json",
                        "request_headers": {"Cookie": "sid=raw_daemon_cookie_secret"},
                        "response_json": {"items": [{"id": 1, "title": "Daemon Item"}]},
                    }
                ],
                "actions": [],
            }

        def close_tab(self, tab_id: str) -> None:
            return None

    rt.browser = _FakeBrowser()  # type: ignore[assignment]
    raw = rt._handle_headlessify_request(
        {"op": "stopCapture", "tabId": "t1", "closeTab": True, "saveHar": True, "url": "https://api.daemon.test"}
    )
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert payload["harRunId"]
    har_path = Path(payload["harPath"])
    assert har_path.is_file()
    disk_text = har_path.read_text(encoding="utf-8")
    assert "raw_daemon_cookie_secret" not in disk_text
    assert "leak999999" not in disk_text

