# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Focused high-signal tests covering Batch 1 (Subsystems 1 & 2 — all 15 features [1.1]-[1.9] and [2.1]-[2.6])."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import shutil
import struct
import sys
import threading
from urllib.request import Request, urlopen

import pytest

from fmu import (
    autofill_broker,
    cli,
    headlessify as hf,
    site_auth,
    site_classify,
    site_codec,
    site_codegen,
    site_compiler,
    site_heal,
    site_serve,
    site_signing,
    site_wire,
)


def test_recorded_real_world_site2cli_fixtures():
    """Compact captures for the five audit regressions, without toy mocks."""
    pypi = {
        "info": {"name": "requests"},
        "releases": {"2.31.0": [{"filename": "requests-2.31.0.tar.gz", "packagetype": "sdist"}],
                      "2.32.0": [{"filename": "requests-2.32.0-py3-none-any.whl", "packagetype": "bdist_wheel"}]},
        "urls": [],
    }
    pypi_site = site_compiler.compile_samples([{
        "url": "https://pypi.org/pypi/requests/json", "method": "GET", "status": 200,
        "mime_type": "application/json", "response_json": pypi,
    }])["pypi.org"]
    assert pypi_site["actions"] and pypi_site["actions"]["requests_json"]["extract"]["items"] == "releases"

    reddit = site_classify.classify_response(
        403, None, content_type="text/html", body_text="<html><body>Network security block</body></html>"
    )
    assert reddit.category == "waf_challenge"

    github = site_compiler.compile_samples([{
        "url": "https://api.github.com/repos/lifan-builds/faster-mac-use", "method": "GET", "status": 200,
        "mime_type": "application/json", "request_headers": {
            "Accept": "application/vnd.github+json", "X-Requested-With": "XMLHttpRequest"
        }, "response_json": {"id": 1, "full_name": "lifan-builds/faster-mac-use"},
    }])["api.github.com"]["actions"]
    gh_headers = next(iter(github.values()))["request"]["headers"]
    assert gh_headers["Accept"] == "application/vnd.github+json"
    assert gh_headers["X-Requested-With"] == "XMLHttpRequest"

    algolia = site_compiler.compile_samples([{
        "url": "https://hn.algolia.com/api/v1/search", "method": "POST", "status": 200,
        "mime_type": "application/json", "request_headers": {"Content-Type": "application/json"},
        "request_body": {"requests": [{"indexName": "hackernews", "params": "query=rust"}]},
        "response_json": {"hits": [{"objectID": "1", "title": "Rust"}]},
    }])["hn.algolia.com"]["actions"]
    assert next(iter(algolia.values()))["side_effect"] == "read"

    gql = hf.synthesize_actions_from_trace([
        {"url": "https://example.org/graphql", "method": "POST", "status": 200, "mime_type": "application/json",
         "request_body": {"operationName": "Search", "query": "query Search { search { id } }"}, "response_json": {"data": {"search": []}}},
        {"url": "https://example.org/graphql", "method": "POST", "status": 200, "mime_type": "application/json",
         "request_body": {"operationName": "Viewer", "query": "query Viewer { viewer { id } }"}, "response_json": {"data": {"viewer": {"id": 1}}}},
    ])
    assert set(gql["example.org"]["actions"]) == {"gql_search", "gql_viewer"}


# --- [1.3] Schema-less lossless binary wire codec ------------------------------------------------

def test_1_3_protobuf_grpc_web_and_msgpack_lossless_roundtrip():
    # Protobuf: field 1 varint=150, field 2 text="search", field 3 nested msg {1: "inner"}, field 4 fixed32, field 5 fixed64
    nested_raw = site_wire.write_protobuf([{"n": 1, "text": "inner"}])
    pb_ast = [
        {"n": 1, "int": 150},
        {"n": 2, "text": "search"},
        {"n": 3, "msg": [{"n": 1, "text": "inner"}]},
        {"n": 4, "x32": "deadbeef"},
        {"n": 5, "x64": "0102030405060708"},
    ]
    pb_raw = site_wire.write_protobuf(pb_ast)
    decoded_pb = site_wire.decode_wire("protobuf", pb_raw)
    assert decoded_pb[0] == {"n": 1, "int": 150}
    assert decoded_pb[1] == {"n": 2, "text": "search"}
    assert site_wire.encode_wire("protobuf", decoded_pb) == pb_raw
    assert len(nested_raw) > 0

    # Non-canonical protobuf varint (overlong 0x81 0x00 for 1) MUST be refused as opaque
    non_canonical_varint = b"\x08\x81\x00"
    with pytest.raises(site_wire.LosslessWireError):
        site_wire.decode_wire("protobuf", non_canonical_varint)
    assert site_wire.try_decode_wire("protobuf", non_canonical_varint) is None

    # gRPC-web binary + gRPC-web-text
    grpc_raw = struct.pack(">BI", 0, len(pb_raw)) + pb_raw + struct.pack(">BI", 0x80, 14) + b"grpc-status:0\n"
    grpc_ast = site_wire.decode_wire("grpc-web", grpc_raw)
    assert len(grpc_ast["frames"]) == 2
    assert site_wire.encode_wire("grpc-web", grpc_ast) == grpc_raw

    grpc_text = base64.b64encode(grpc_raw)
    grpc_text_ast = site_wire.decode_wire("grpc-web-text", grpc_text)
    assert site_wire.encode_wire("grpc-web-text", grpc_text_ast) == grpc_text

    # MessagePack lossless round-trip + rejection of non-canonical uint8 encoding for small int 5
    mp_obj = {"query": "mac", "limit": 20, "active": True, "tags": ["a", "b"], "score": 3.5}
    mp_raw = site_wire.encode_wire("msgpack", mp_obj)
    assert site_wire.decode_wire("msgpack", mp_raw) == mp_obj
    assert site_wire.try_decode_wire("msgpack", b"\xcc\x05") is None  # non-canonical uint8(5)


# --- [1.2] Multi-layer step-path byte-preserving codec -------------------------------------------

def test_1_2_step_path_byte_preserving_splicing():
    # JSON-inside-form-urlencoded (Google batchexecute style) preserving exact whitespace & big int precision
    big_int = "900719925474099312345"
    inner_json = f'[["alpha", {big_int}],  {{"z": 1, "a": "keep"}}]'
    outer_json = json.dumps(["rpc", inner_json], separators=(",", ":"))
    req = {
        "url": "https://app.example.test/v1/items/42?keep=(a:1,b:2)&state="
        + base64.urlsafe_b64encode(b'{"filters":["old","fixed"]}').decode("ascii").rstrip("="),
        "headers": {"Content-Type": "application/x-www-form-urlencoded", "X-Tag": "v1"},
        "body": "at=const_token&f.req=" + outer_json.replace("&", "%26"),
    }
    # 1. Nested JSON-inside-JSON-inside-form
    assert site_codec.get_at(req, ["form:f.req", "json:/1", "json:/0/0"]) == "alpha"
    mut1 = site_codec.set_at(req, ["form:f.req", "json:/1", "json:/0/0"], "beta")
    assert site_codec.get_at(mut1, ["form:f.req", "json:/1", "json:/0/0"]) == "beta"
    # Sibling big integer & key order preserved verbatim
    assert big_int in site_codec.get_at(mut1, ["form:f.req", "json:/1"])
    assert '"z": 1, "a": "keep"' in site_codec.get_at(mut1, ["form:f.req", "json:/1"])
    assert mut1["body"].startswith("at=const_token&")

    # 2. Base64-wrapped JSON in query preserving RestLi parentheses in untouched sibling query param
    assert site_codec.get_at(req, ["query:state", "b64url", "json:/filters/0"]) == "old"
    mut2 = site_codec.set_at(req, ["query:state", "b64url", "json:/filters/0"], "new")
    assert site_codec.get_at(mut2, ["query:state", "b64url", "json:/filters/0"]) == "new"
    assert "keep=(a:1,b:2)" in mut2["url"]

    # 3. Binary protobuf body via wire:protobuf step
    pb_raw = site_wire.encode_wire("protobuf", [{"n": 1, "text": "hello"}, {"n": 2, "int": 7}])
    pb_req = {"url": "https://rpc.example.test/call", "headers": {"Content-Type": "application/x-protobuf"}, "body": pb_raw}
    mut3 = site_codec.set_at(pb_req, ["body", "wire:protobuf", "json:/0/text"], "world")
    assert site_codec.get_at(mut3, ["body", "wire:protobuf", "json:/0/text"]) == "world"
    assert site_codec.get_at(mut3, ["body", "wire:protobuf", "json:/1/int"]) == 7


# --- [1.1] 2-run differential slot inference + 3rd-value holdout verification --------------------

def test_1_1_differential_slot_inference_and_holdout_verification():
    ev1 = {
        "url": "https://search.example.test/api/query?q=rust&lang=en&limit=20&req_id=11111111-1111-1111-1111-111111111111&extra=drop1",
        "method": "GET",
        "status": 200,
        "mime_type": "application/json",
        "response_json": {"items": [{"id": 1, "title": "Rust Guide"}]},
    }
    ev2 = {
        "url": "https://search.example.test/api/query?q=python&lang=en&limit=20&req_id=22222222-2222-2222-2222-222222222222&extra=drop2",
        "method": "GET",
        "status": 200,
        "mime_type": "application/json",
        "response_json": {"items": [{"id": 2, "title": "Python Guide"}]},
    }
    seen_urls: list[str] = []

    def fake_exec(method, url, headers, body):
        seen_urls.append(url)
        assert "q=golang" in url
        assert "lang=en" in url and "limit=20" in url  # static constants preserved verbatim!
        assert "extra=" not in url  # unmatched varying param omitted!
        return {"ok": True, "status": 200, "json": {"items": [{"id": 3, "title": "Go Guide"}]}}

    adapter = site_compiler.compile_differential(
        (ev1, {"q": "rust"}),
        (ev2, {"q": "python"}),
        holdout_args={"q": "golang"},
        execute_fn=fake_exec,
    )
    act = next(iter(adapter["actions"].values()))
    assert act["holdout_verified"] is True
    assert act["holdout_generalized"] is True
    assert list(act["args"].keys()) == ["q"]  # static constants lang/limit NOT parameterized!
    slots = act["request"]["slots"]
    assert any(s.get("arg") == "q" for s in slots)
    assert any(s.get("gen") == "uuid" for s in slots)
    assert any(s.get("omit") is True and s["path"] == ["query:extra"] for s in slots)
    assert len(seen_urls) == 1


# --- [1.4] Multi-step dependency graph + 1-hop derived lookups + provenance ----------------------

def test_1_4_dependency_dag_provenance_and_one_hop_execution(tmp_path: Path):
    events = [
        {
            "url": "https://app.example.test/api/resolve?slug=acme",
            "method": "GET",
            "status": 200,
            "response_json": {"org": {"numeric_id": "998877"}},
            "response_headers": {"x-session-csrf": "csrf_from_resp_12345"},
        },
        {
            "url": "https://app.example.test/api/orgs/998877/projects?key=pub_bundle_key_99",
            "method": "GET",
            "status": 200,
            "request_headers": {
                "Cookie": "ct0=cookie_csrf_abcdef",
                "x-csrf-token": "cookie_csrf_abcdef",
                "x-storage-id": "ls_workspace_4242",
                "x-resp-csrf": "csrf_from_resp_12345",
                "x-corr": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            },
            "response_json": {"items": [{"id": 1, "name": "Apollo"}]},
        },
    ]
    dag = site_compiler.build_dependency_dag(
        events,
        storage={"workspace": "ls_workspace_4242"},
        bundle_literals={"publicKey": "pub_bundle_key_99"},
        user_args={"slug": "acme"},
    )
    step1_ways = {way["kind"] for h in dag["steps"][1]["holes"] for way in h["ways"]}
    assert {"Derived", "CookieIn", "StorageIn", "StaticBundle", "Generated"} <= step1_ways
    assert any(e["from_step"] == 0 and e["to_step"] == 1 and e["from_path"] == "org.numeric_id" for e in dag["edges"])

    # Execute 1-hop derived pre-step end-to-end in run_site_action
    adapter = {
        "domain": "dag.example.test",
        "actions": {
            "projects": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "args": {"slug": {"type": "string", "required": True}},
                "steps": [
                    {
                        "request": {"method": "GET", "url": "https://dag.example.test/resolve?slug={{slug}}"},
                        "provides": {"org_id": "org.numeric_id"},
                    }
                ],
                "request": {"method": "GET", "url": "https://dag.example.test/orgs/{{org_id}}/projects", "auth": {"kind": "chrome_session"}},
                "extract": {"items": "items", "fields": ["id", "name"]},
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    hf.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    calls: list[str] = []

    def fake_bg(url, opts):
        calls.append(url)
        if "/resolve?" in url:
            return {"ok": True, "status": 200, "json": {"org": {"numeric_id": "998877"}}}
        return {"ok": True, "status": 200, "json": {"items": [{"id": 1, "name": "Apollo"}]}}

    res = hf.run_site_action("dag.example.test", "projects", {"slug": "acme"}, sites_dir=tmp_path, bg_fetch_fn=fake_bg)
    assert res["ok"] is True
    assert calls == ["https://dag.example.test/resolve?slug=acme", "https://dag.example.test/orgs/998877/projects"]
    assert res["data"] == [{"id": 1, "name": "Apollo"}]


# --- [1.5] Passive CUA traffic auto-distillation + Confirm-by-Use + cookieless check -------------

def test_1_5_confirm_by_use_and_cookieless_tier_selection(tmp_path: Path):
    auto = hf.AutoHeadlessifier(sites_dir=tmp_path, enabled=True, skip_tier0=True)
    ev1 = {
        "url": "https://shop.example.test/graphql",
        "method": "POST",
        "status": 200,
        "mime_type": "application/json",
        "request_body": {"operationName": "SearchItems", "query": "query SearchItems($q: String!) { search(q: $q) { id } }", "variables": {"q": "desk"}},
        "response_json": {"data": {"search": [{"id": 1, "title": "Desk"}]}},
    }
    ev2 = {
        "url": "https://shop.example.test/graphql",
        "method": "POST",
        "status": 200,
        "mime_type": "application/json",
        "request_body": {"operationName": "SearchItems", "query": "query SearchItems($q: String!) { search(q: $q) { id } }", "variables": {"q": "chair"}},
        "response_json": {"data": {"search": [{"id": 2, "title": "Chair"}]}},
    }
    r1 = auto.record_exchange(ev1, page_url="https://shop.example.test/store")
    assert r1["status"] == "draft"
    assert hf.load_adapter("shop.example.test", sites_dir=tmp_path) is None  # zero premature saves on 1st sighting!

    r2 = auto.record_exchange(ev2, page_url="https://shop.example.test/store", clean_call_fn=lambda *a, **kw: True)
    assert r2["status"] == "confirmed"
    assert r2["tier"] == "http" and r2["public"] is True
    saved = hf.load_adapter("shop.example.test", sites_dir=tmp_path)
    assert saved is not None and saved["actions"]["gql_searchitems"]["confirmed_by_use"] is True


# --- [1.6] Automatic pagination protocol inference + silent result-cap detection -----------------

def test_1_6_pagination_inference_and_silent_cap_detection():
    # Cursor pagination in GraphQL body
    cursor_pg = site_compiler.infer_pagination([
        {"url": "https://p.example.test/gql", "method": "POST", "request_body": {"variables": {"after": ""}}, "response_json": {"data": {"pageInfo": {"endCursor": "cur_2"}}}},
        {"url": "https://p.example.test/gql", "method": "POST", "request_body": {"variables": {"after": "cur_2"}}, "response_json": {"data": {"pageInfo": {"endCursor": "cur_3"}}}},
    ])
    assert cursor_pg is not None and cursor_pg["mode"] == "cursor" and cursor_pg["next"] == "data.pageInfo.endCursor"

    # Offset pagination in query
    offset_pg = site_compiler.infer_pagination([
        {"url": "https://p.example.test/list?offset=0&limit=25", "method": "GET", "response_json": {"items": [{"id": i} for i in range(25)]}},
        {"url": "https://p.example.test/list?offset=25&limit=25", "method": "GET", "response_json": {"items": [{"id": i} for i in range(25, 50)]}},
    ])
    assert offset_pg is not None and offset_pg["mode"] == "offset" and offset_pg["step"] == 25

    # Silent result-cap detection
    cap = site_compiler.detect_silent_cap(
        {"total": 250, "items": [{"id": i} for i in range(50)]},
        page2_payload={"total": 250, "items": [{"id": i} for i in range(50)]},
    )
    assert cap["silent_cap_suspected"] is True
    assert cap["completeness_unverified"] is True
    assert len(cap["reasons"]) >= 2


# --- [1.7] Anti-bot signature JS backward slicing + isolated offline sandbox ---------------------

def test_1_7_signature_js_backward_slice_and_offline_sandbox():
    js_bundle = """
    const UNRELATED = "noise".repeat(100);
    function unrelatedWidget() { return UNRELATED; }
    const SIGN_SALT = "fmu_public_salt_42";
    function buildMsg(path, ts) { return path + ":" + ts + ":" + SIGN_SALT; }
    function signRequest(req) {
      const ts = req.timestamp;
      const digest = __hash("sha256", buildMsg(req.url, ts));
      const headers = {};
      headers["x-s"] = digest;
      headers["x-t"] = String(ts);
      return headers;
    }
    """
    sliced = site_signing.slice_signature_js(js_bundle, ["x-s", "x-t"])
    assert sliced["ok"] is True
    assert "unrelatedWidget" not in sliced["sliced_code"]
    assert sliced["literals"] == {"SIGN_SALT": "fmu_public_salt_42"}
    assert sliced["closed_form"] is not None and sliced["closed_form"]["alg"] == "sha256"

    # Rung 1 closed-form signer
    cf_headers = site_signing.apply_signer(
        sliced["closed_form"],
        method="GET",
        url="https://signed.example.test/api/feed",
        headers={},
        timestamp_ms=1700000000000,
    )
    expected_cf = hashlib.sha256(b"/api/feed:1700000000000:fmu_public_salt_42").hexdigest()
    assert cf_headers["x-s"] == expected_cf
    assert cf_headers["x-t"] == "1700000000000"

    # Rung 2 confined Node vm.Script sandbox
    if shutil.which("node"):
        sb_headers = site_signing.apply_signer(
            {"kind": "sandbox_slice", "code": sliced["sliced_code"], "entry_function": "signRequest"},
            method="GET",
            url="/api/feed",
            headers={},
            timestamp_ms=1700000000000,
        )
        assert sb_headers["x-s"] == expected_cf
        assert sb_headers["x-t"] == "1700000000000"


# --- [1.8] Zero-plaintext credential stand-ins + vault resolution + secret scanner ---------------

def test_1_8_credential_hider_vault_and_secret_scanner(tmp_path: Path):
    hider = hf.CredentialHider(salt=b"fixed_test_salt_")
    ev1 = {
        "url": "https://auth.example.test/me",
        "method": "GET",
        "request_headers": {"Cookie": "sid=super_secret_cookie_val", "Authorization": "Bearer super_secret_cookie_val"},
    }
    ev2 = {
        "url": "https://auth.example.test/feed",
        "method": "GET",
        "request_headers": {"x-session-token": "super_secret_cookie_val"},
    }
    m1 = hider.hide_network_event(ev1)
    m2 = hider.hide_network_event(ev2)
    assert "super_secret_cookie_val" not in json.dumps([m1, m2])
    # Same plaintext secret maps to the exact same stand-in across requests!
    standin_cookie = m1["request_headers"]["Cookie"].split("=", 1)[1]
    standin_bearer = m1["request_headers"]["Authorization"].split(" ", 1)[1]
    standin_hdr = m2["request_headers"]["x-session-token"]
    assert standin_cookie == standin_bearer == standin_hdr
    assert standin_cookie.startswith("hidden_")

    vault = hider.to_vault()
    assert isinstance(vault, autofill_broker.LocalSecretVault)
    resolved = vault.resolve_tree({"Authorization": f"Bearer {standin_bearer}"})
    assert resolved["Authorization"] == "Bearer super_secret_cookie_val"

    # Post-generation secret scanner
    leak_file = tmp_path / "gen.py"
    leak_file.write_text('TOKEN = "ghp_1234567890abcdefghijklmnopqrstuv"\nSAFE = "hidden_token_0123456789"\n', encoding="utf-8")
    hits = hf.scan_output_dir(tmp_path)
    assert any(h["kind"] == "github_token" for h in hits)
    assert hf.scan_for_secrets('SAFE = "hidden_token_0123456789"') == []


# --- [1.9] Value-free recipe drafter + Python/TS SDK codegen + OpenAPI 3.1 + HTTP/MCP server -----

def test_1_9_recipe_drafter_codegen_and_http_mcp_server(tmp_path: Path):
    # Value-free session-to-recipe drafter strips ALL typed values
    recipe = site_codegen.draft_recipe_from_session(
        [
            {"kind": "goto", "url": "https://crm.example.test/customers/4821"},
            {"kind": "fill", "role": "textbox", "name": "Email", "value": "alice@corp.example", "url": "https://crm.example.test/customers/4821"},
            {"kind": "click", "role": "button", "name": "Save"},
        ],
        name="update-customer",
    )
    assert recipe["value_free"] is True
    assert "alice@corp.example" not in json.dumps(recipe)
    assert "email" in recipe["params"]
    assert recipe["steps"][1]["value"] == "{{email}}"

    # Typed Python & TypeScript SDK codegen
    adapter = {
        "site": "demo-shop",
        "domain": "demo.example.test",
        "actions": {
            "search": {
                "side_effect": "read",
                "tier": "http",
                "args": {"q": {"type": "string", "required": True}, "limit": {"type": "int", "default": 10}},
                "request": {"method": "GET", "url": "https://demo.example.test/search", "query": {"q": "{{q}}", "limit": "{{limit}}"}, "auth": {"kind": "public"}},
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    hf.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    py_sdk = site_codegen.generate_python_client(adapter)
    ts_sdk = site_codegen.generate_typescript_client(adapter)
    compile(py_sdk, "demo_shop_client.py", "exec")
    assert "class DemoShopClient:" in py_sdk and "def search(self, *, q: str, limit: int | None = 10" in py_sdk
    assert "export class DemoShopClient" in ts_sdk and "export interface SearchArgs" in ts_sdk

    # Live OpenAPI 3.1 + HTTP + Streamable MCP server on ephemeral loopback port
    server = site_serve.create_site_http_server(
        "127.0.0.1",
        0,
        sites_dir=tmp_path,
        run_action_fn=lambda site, action, args, **kw: {"ok": True, "site": site, "action": action, "data": [{"q": args.get("q")}]},
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/openapi.json", timeout=3) as resp:
            oa = json.loads(resp.read().decode("utf-8"))
        assert oa["openapi"] == "3.1.0"
        assert "/v1/call/demo-shop/search" in oa["paths"]

        req_call = Request(
            f"http://127.0.0.1:{port}/v1/call/demo-shop/search",
            data=json.dumps({"args": {"q": "keyboard"}}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req_call, timeout=3) as resp:
            call_out = json.loads(resp.read().decode("utf-8"))
        assert call_out["ok"] is True and call_out["data"] == [{"q": "keyboard"}]

        req_mcp = Request(
            f"http://127.0.0.1:{port}/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "site_list", "arguments": {}}}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req_mcp, timeout=3) as resp:
            mcp_out = json.loads(resp.read().decode("utf-8"))
        assert mcp_out["id"] == 7
        assert any(r["domain"] == "demo.example.test" for r in mcp_out["result"]["structuredContent"])
    finally:
        server.shutdown()
        server.server_close()


# --- [2.1] 7-class response failure classifier (11 WAF vendors) ----------------------------------

def test_2_1_seven_class_failure_classifier_and_eleven_wafs():
    assert len(site_classify.WAF_SIGNATURES) == 11

    waf_samples = [
        (403, {"cf-mitigated": "challenge"}, "<html>Just a moment...</html>", "cloudflare"),
        (403, {}, '<div class="cf-turnstile"></div>', "cloudflare_turnstile"),
        (403, {}, '<script src="https://js.hcaptcha.com/1/api.js"></script>', "hcaptcha"),
        (403, {"akamai-grn": "123"}, "Access Denied Reference #18.abc", "akamai"),
        (403, {"x-datadome": "protected"}, "geo.captcha-delivery.com", "datadome"),
        (403, {}, '<div id="px-captcha">PerimeterX</div>', "perimeterx"),
        (202, {"x-amzn-waf-action": "challenge"}, "awswaf", "aws_waf"),
        (429, {"x-kpsdk-ct": "tok"}, "ips.js", "kasada"),
        (403, {"x-iinfo": "1"}, "_Incapsula_Resource", "imperva"),
        (403, {"x-f5-cspm": "1"}, "f5_cspm", "shape_f5"),
        (403, {}, "client-api.arkoselabs.com", "arkose"),
    ]
    for status, hdrs, body, expected_vendor in waf_samples:
        if status == 429:
            assert site_classify.detect_waf_vendor(status, hdrs, body) == expected_vendor
        else:
            c = site_classify.classify_response(status, None, headers=hdrs, body_text=body)
            assert c.category == "waf_challenge" and c.waf_vendor == expected_vendor

    # Consent wall is NEVER misclassified as auth_required
    c_consent = site_classify.classify_response(
        200, None, content_type="text/html", body_text="<html><body>OneTrust: Accept all cookies to manage cookie preferences</body></html>"
    )
    assert c_consent.category == "consent_wall" and c_consent.recovery == "dismiss_consent"

    # Auth required
    c_auth = site_classify.classify_response(401, None)
    assert c_auth.category == "auth_required" and c_auth.recovery == "relogin_autofill"

    # Rate limited with Retry-After
    c_rl = site_classify.classify_response(429, None, headers={"Retry-After": "12"})
    assert c_rl.category == "rate_limited" and c_rl.retry_after_s == 12.0

    # Bad caller args verified against known-good example args -> NEVER triggers heal!
    c_bad = site_classify.classify_response(404, {"error": "not found"}, probe_example_fn=lambda: {"ok": True})
    assert c_bad.category == "missing_or_bad_args" and c_bad.should_heal is False

    # Same 404 when example args ALSO fail -> real drift!
    c_drift = site_classify.classify_response(404, {"error": "not found"}, probe_example_fn=lambda: {"ok": False})
    assert c_drift.category == "drift" and c_drift.should_heal is True

    # Soft error envelope on HTTP 200
    c_soft = site_classify.classify_response(200, {"ok": False, "error": "upstream timeout"})
    assert c_soft.category == "soft_error_envelope"


# --- [2.5] Zero-PII structural response fingerprint (`shape_of`) ---------------------------------

def test_2_5_zero_pii_shape_fingerprint_catches_silent_degradation():
    good_payload = {
        "items": [
            {"id": "sku-1", "title": "Desk Lamp", "price": 49.0},
            {"id": "sku-2", "title": "Chair Mat", "price": 29.0},
            {"id": "sku-3", "title": "Monitor Arm", "price": 89.0},
        ]
    }
    base = site_classify.shape_of(good_payload, items_path="items")
    # Zero PII: raw titles and raw IDs never stored in fingerprint!
    base_json = json.dumps(base)
    assert "Desk Lamp" not in base_json and "sku-1" not in base_json
    assert base["id_field"] == "id" and len(base["id_digests"]) == 3

    # Regression 1: empty-field collapse + HTML leakage + constant-value degradation
    degraded_payload = {
        "items": [
            {"id": "sku-1", "title": "<div class='err'>N/A</div>", "price": None},
            {"id": "sku-2", "title": "<div class='err'>N/A</div>", "price": None},
            {"id": "sku-3", "title": "<div class='err'>N/A</div>", "price": None},
        ]
    }
    cur = site_classify.shape_of(degraded_payload, items_path="items")
    kinds = {r["kind"] for r in site_classify.compare_shapes(base, cur)}
    assert {"empty_field_collapse", "html_leakage", "constant_value_degradation"} <= kinds


# --- [2.2] Browserless static HTML + JS bundle rescan self-healing -------------------------------

def test_2_2_browserless_static_rescan_heals_buildid_and_gql_hash():
    new_hash = "b" * 64
    adapter = {
        "domain": "next.example.test",
        "actions": {
            "feed": {
                "side_effect": "read",
                "tier": "http",
                "request": {
                    "method": "GET",
                    "url": "https://next.example.test/_next/data/OLD_BUILD/feed.json",
                    "body": {"operationName": "GetFeed", "extensions": {"persistedQuery": {"sha256Hash": "a" * 64}}},
                },
                "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
            }
        },
    }

    def fake_fetch(url: str) -> dict:
        if url == "https://next.example.test/":
            return {"ok": True, "status": 200, "body": '<script src="/_next/static/app.js"></script>{"buildId":"NEW_BUILD_99"}'}
        if url.endswith("/app.js"):
            return {"ok": True, "status": 200, "body": f'const q = {{operationName:"GetFeed",sha256Hash:"{new_hash}"}};'}
        return {"ok": False, "status": 404, "body": ""}

    def fake_verify(cand, args):
        assert "/_next/data/NEW_BUILD_99/feed.json" in cand["request"]["url"]
        assert cand["request"]["body"]["extensions"]["persistedQuery"]["sha256Hash"] == new_hash
        return {"ok": True, "status": 200, "json": {"items": [{"id": 1}]}}

    res = site_heal.rescan_site_action(adapter, "feed", fetch_fn=fake_fetch, verify_fn=fake_verify)
    assert res["ok"] is True
    assert res["bundles_scanned"] == 1
    assert any(p.startswith("nextjs_build_id:") for p in res["patches"])
    assert any(p.startswith("graphql_hash:") for p in res["patches"])


# --- [2.3] Write-protected recapture (`ReadGuard` + `becameWrite` abort) -------------------------

def test_2_3_recapture_read_guard_and_became_write_abort():
    adapter = {
        "domain": "guard.example.test",
        "actions": {
            "items": {
                "side_effect": "read",
                "tier": "http",
                "request": {"method": "GET", "url": "https://guard.example.test/api/items"},
            }
        },
    }
    # If the recaptured route shifted from GET -> mutating POST, abort safely with became_write=True!
    res = site_heal.recapture_site_action(
        adapter,
        "items",
        capture_fn=lambda url, opts: [
            {"url": "https://guard.example.test/api/items", "method": "POST", "status": 200, "request_body": {"delete": True}}
        ],
    )
    assert res["ok"] is False
    assert res["became_write"] is True
    assert len(res["blocked_writes"]) == 1


# --- [2.4] Verify-before-commit atomic swap + .history/ + revert + cooldown ----------------------

def test_2_4_verify_before_commit_history_revert_and_cooldown(tmp_path: Path):
    v1_adapter = {
        "domain": "hist.example.test",
        "actions": {
            "feed": {
                "side_effect": "read",
                "tier": "http",
                "request": {"method": "GET", "url": "https://hist.example.test/v1/feed"},
                "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
            }
        },
    }
    hf.save_adapter(v1_adapter, sites_dir=tmp_path, merge=False)

    # Failing verification refuses commit
    bad_cand = {**v1_adapter["actions"]["feed"], "request": {"method": "GET", "url": "https://hist.example.test/broken"}}
    rejected = site_heal.verify_and_commit_adapter(
        v1_adapter, "feed", bad_cand, reason="test", level="L1_rescan",
        verify_fn=lambda c, a: {"status": 500, "body": "err"}, sites_dir=tmp_path,
    )
    assert rejected["ok"] is False and rejected["committed"] is False
    assert hf.load_adapter("hist.example.test", sites_dir=tmp_path)["actions"]["feed"]["request"]["url"].endswith("/v1/feed")

    # Passing verification atomically swaps and archives prior version to .history/
    v2_cand = {**v1_adapter["actions"]["feed"], "request": {"method": "GET", "url": "https://hist.example.test/v2/feed"}}
    committed = site_heal.verify_and_commit_adapter(
        v1_adapter, "feed", v2_cand, reason="rescan_v2", level="L1_rescan",
        verify_fn=lambda c, a: {"status": 200, "json": {"items": [{"id": 1}]}}, sites_dir=tmp_path,
    )
    assert committed["ok"] is True and committed["committed"] is True
    assert Path(committed["previous_snapshot"]).is_file()
    assert hf.load_adapter("hist.example.test", sites_dir=tmp_path)["actions"]["feed"]["request"]["url"].endswith("/v2/feed")

    # One-command rollback restores v1 cleanly
    reverted = site_heal.revert_heal("hist.example.test", "feed", sites_dir=tmp_path)
    assert reverted["ok"] is True
    assert hf.load_adapter("hist.example.test", sites_dir=tmp_path)["actions"]["feed"]["request"]["url"].endswith("/v1/feed")
    assert len(site_heal.list_heal_history("hist.example.test", sites_dir=tmp_path)) == 2

    # Heal-loop cooldown activates after repeated failures
    site_heal.record_heal_outcome("hist.example.test", "feed", succeeded=False, sites_dir=tmp_path, now=1000.0)
    site_heal.record_heal_outcome("hist.example.test", "feed", succeeded=False, sites_dir=tmp_path, now=1005.0)
    cd = site_heal.check_heal_cooldown("hist.example.test", "feed", sites_dir=tmp_path, cooldown_s=300.0, now=1010.0)
    assert cd["cooling_down"] is True and cd["remaining_s"] > 290.0


# --- [2.6] Multi-site auth status & 24h throttled auth refresh -----------------------------------

def test_2_6_multi_site_auth_status_and_24h_throttled_refresh(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FMU_HOME", str(tmp_path / "home"))
    sdir = tmp_path / "home" / "sites"
    hf.save_adapter(
        {
            "site": "logged-site",
            "domain": "logged.example.test",
            "actions": {
                "me": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "verified": True,
                    "request": {"method": "GET", "url": "https://logged.example.test/me", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json"},
                }
            },
        },
        sites_dir=sdir,
        merge=False,
    )
    hf.save_adapter(
        {
            "site": "expired-site",
            "domain": "expired.example.test",
            "login_url": "https://expired.example.test/login",
            "autofill_service": "fmu",
            "actions": {
                "me": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "verified": True,
                    "request": {"method": "GET", "url": "https://expired.example.test/me", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json"},
                }
            },
        },
        sites_dir=sdir,
        merge=False,
    )

    def fake_bg(url, opts):
        if "logged.example.test" in url:
            return {"ok": True, "status": 200, "json": {"username": "lifan"}}
        return {"ok": False, "status": 401, "body": "Unauthorized"}

    rows = site_auth.auth_status(full=True, sites_dir=sdir, bg_fetch_fn=fake_bg)
    by_site = {r["site"]: r for r in rows}
    assert by_site["logged-site"]["status"] == "logged_in"
    assert by_site["logged-site"]["identity"] == "lifan"
    assert by_site["expired-site"]["status"] == "not_logged_in"
    assert "Agent Autofill" in by_site["expired-site"]["recovery"]

    # 24h throttled refresh touches once, skips second call within 24h, refreshes again after 24h
    r1 = site_auth.auth_refresh(["logged-site"], now=10_000.0, sites_dir=sdir, bg_fetch_fn=fake_bg)
    assert len(r1["refreshed"]) == 1 and r1["skipped"] == []
    r2 = site_auth.auth_refresh(["logged-site"], now=10_500.0, sites_dir=sdir, bg_fetch_fn=fake_bg)
    assert r2["refreshed"] == [] and len(r2["skipped"]) == 1
    r3 = site_auth.auth_refresh(["logged-site"], now=10_000.0 + 90_000.0, sites_dir=sdir, bg_fetch_fn=fake_bg)
    assert len(r3["refreshed"]) == 1


# --- CLI surface smoke tests for new subcommands -------------------------------------------------

def test_cli_new_subcommands_revert_client_auth_and_recipe(tmp_path: Path, monkeypatch, capsys):
    home = tmp_path / "fmu_home"
    monkeypatch.setenv("FMU_HOME", str(home))
    monkeypatch.delenv("FMU_SITES_DIR", raising=False)
    hf.save_adapter(
        {
            "site": "cli-demo",
            "domain": "cli-demo.example.test",
            "actions": {
                "feed": {
                    "side_effect": "read",
                    "tier": "http",
                    "args": {"q": {"type": "string", "required": True}},
                    "request": {"method": "GET", "url": "https://cli-demo.example.test/feed", "query": {"q": "{{q}}"}, "auth": {"kind": "public"}},
                }
            },
        },
        merge=False,
    )

    monkeypatch.setattr(sys, "argv", ["fmu", "site", "client", "cli-demo", "--lang", "ts"])
    assert cli._dispatch_cli(None, help_requested=False) == 0
    assert "export class CliDemoClient" in capsys.readouterr().out

    log_path = tmp_path / "session.json"
    log_path.write_text(json.dumps([{"kind": "fill", "role": "textbox", "name": "Query", "value": "secret-val"}]), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["fmu", "recipe", "draft", str(log_path), "--name", "search-flow"])
    assert cli._dispatch_cli(None, help_requested=False) == 0
    draft = json.loads(capsys.readouterr().out)
    assert draft["name"] == "search-flow" and "secret-val" not in json.dumps(draft)

    monkeypatch.setattr(sys, "argv", ["fmu", "site", "auth", "status"])
    assert cli._dispatch_cli(None, help_requested=False) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_heal_and_revert_registry_json_adapter_without_shadowing(tmp_path: Path):
    slug_json = tmp_path / "hn-demo.json"
    slug_json.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "site": "hn-demo",
                "domain": "hn.demo.test",
                "shareable": True,
                "actions": {
                    "front_page": {
                        "side_effect": "read",
                        "tier": "http",
                        "request": {"method": "GET", "url": "https://hn.demo.test/v1/front", "auth": {"kind": "public"}},
                        "contract": {"status": 200, "content_type": "json", "required_keys": ["hits"]},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    res = site_compiler.heal_site(
        "hn-demo",
        "front_page",
        sites_dir=tmp_path,
        probe=lambda n, s: {"ok": False, "drift_detected": True},
        rerecord=lambda d, n: {
            "side_effect": "read",
            "tier": "http",
            "request": {"method": "GET", "url": "https://hn.demo.test/v2/front", "auth": {"kind": "public"}},
            "contract": {"status": 200, "content_type": "json", "required_keys": ["hits"]},
        },
        enforce_cooldown=False,
    )
    assert res["ok"] is True
    assert not slug_json.exists()
    assert (tmp_path / "hn.demo.test.yaml").is_file()
    assert (tmp_path / "hn.demo.test.yaml.bak").is_file()
    reloaded = hf.load_adapter("hn-demo", sites_dir=tmp_path)
    assert reloaded is not None
    assert reloaded["actions"]["front_page"]["request"]["url"] == "https://hn.demo.test/v2/front"

    reverted = site_heal.revert_heal("hn-demo", sites_dir=tmp_path)
    assert reverted["ok"] is True
    restored = hf.load_adapter("hn-demo", sites_dir=tmp_path)
    assert restored is not None
    assert restored["actions"]["front_page"]["request"]["url"] == "https://hn.demo.test/v1/front"


def test_classify_waf_amzn_allow_and_403_html_login_wall():
    assert site_classify.detect_waf_vendor(200, {"x-amzn-waf-action": "allow"}, "") is None
    assert site_classify.detect_waf_vendor(403, {"x-amzn-waf-action": "block"}, "") == "aws_waf"

    login_html = "<html><body><h1>Sign in</h1><form action='/login'><input type='password' name='pw'></form></body></html>"
    clf_login = site_classify.classify_response(
        403, None, headers={"Content-type": "text/html; charset=utf-8"}, body_text=login_html
    )
    assert clf_login.category == "auth_required"
    assert clf_login.should_heal is False

    reddit_block = "<html><body>You've been blocked by network security. Please try again later.</body></html>"
    clf_waf = site_classify.classify_response(
        403, None, headers={"Content-Type": "text/html"}, body_text=reddit_block
    )
    assert clf_waf.category == "waf_challenge"
    assert clf_waf.should_heal is False


def test_heal_site_skips_rescan_and_rerecord_when_should_heal_false(tmp_path: Path):
    hf.save_adapter(
        {
            "domain": "waf.example.test",
            "actions": {
                "feed": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "request": {"method": "GET", "url": "https://waf.example.test/api/feed", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
                }
            },
        },
        sites_dir=tmp_path,
        merge=False,
    )
    calls = {"rescan": 0, "rerecord": 0}

    def fake_rescan(_url: str) -> dict:
        calls["rescan"] += 1
        return {"status": 200, "body": ""}

    def fake_rerecord() -> dict:
        calls["rerecord"] += 1
        return {}

    res = site_compiler.heal_site(
        "waf.example.test",
        "feed",
        sites_dir=tmp_path,
        rescan_fetch_fn=fake_rescan,
        rerecord=fake_rerecord,
        enforce_cooldown=False,
        bg_fetch_fn=lambda u, o: {
            "ok": False,
            "status": 403,
            "contentType": "text/html",
            "headers": {"cf-mitigated": "challenge"},
            "body": "<html>Just a moment...</html>",
        },
    )
    assert res["ok"] is False
    assert res["diagnostics"]["feed"]["failure_class"] == "waf_challenge"
    assert calls == {"rescan": 0, "rerecord": 0}


def test_recapture_root_path_and_daemon_heal_blocked_writes(tmp_path: Path, monkeypatch):
    root_adapter = {
        "domain": "root.example.test",
        "actions": {
            "home": {
                "side_effect": "read",
                "request": {"method": "GET", "url": "https://root.example.test/"},
            }
        },
    }
    res_root = site_heal.recapture_site_action(
        root_adapter,
        "home",
        capture_fn=lambda u, opts: [
            {"method": "POST", "url": "https://root.example.test/analytics", "status": 200},
            {
                "method": "GET",
                "url": "https://root.example.test/api/home",
                "status": 200,
                "mime_type": "application/json",
                "resource_type": "fetch",
                "response_json": {"items": [{"id": 1}]},
            },
        ],
    )
    assert res_root["ok"] is True and not res_root.get("became_write")

    # Verify daemon `op == "heal"` has execute_http_tier1 in scope and forwards Chrome blockedWrites
    from fmu.cua_runtime import FasterMacUseRuntime

    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    hf.save_adapter(
        {
            "domain": "bw.example.test",
            "actions": {
                "feed": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "request": {"method": "GET", "url": "https://bw.example.test/api/feed", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
                }
            },
        },
        sites_dir=tmp_path,
        merge=False,
    )

    class _Tab:
        tab_id = "t1"
        def goto(self, _u): return self
        def diff(self): return ""
        def close(self): return None

    class _Cua:
        def createBrowserTab(self, *_a, **_kw): return _Tab()

    class _Sess:
        cua = _Cua()

    class _Browser:
        def bg_fetch(self, _u, _o):
            return {"ok": False, "status": 404, "contentType": "text/html", "body": "missing"}
        def start_network_capture(self, _tid, _opts):
            return {"ok": True}
        def stop_network_capture(self, _tid):
            return {"records": [], "blockedWrites": [{"method": "DELETE", "url": "https://bw.example.test/api/feed"}]}

    rt = object.__new__(FasterMacUseRuntime)
    rt.browser = _Browser()
    rt._get_agent_session = lambda _aid="default": _Sess()
    rt._lazy_site_tab_fetch = lambda _d, _u, _o: {"ok": False, "status": 404, "contentType": "text/html", "body": "missing"}
    monkeypatch.setattr(hf, "execute_http_tier1", lambda *_a, **_kw: {"status": 200, "body": "<html></html>"})

    out = json.loads(rt._handle_headlessify_request({"op": "heal", "domain": "bw.example.test", "action": "feed", "force": True}))
    assert out["ok"] is False
    assert out["diagnostics"]["feed"].get("became_write") is True


def test_site_serve_rejects_malformed_pages_and_mcp_int_params(tmp_path: Path):
    import urllib.error
    import urllib.request

    srv = site_serve.create_site_http_server("127.0.0.1", 0, sites_dir=tmp_path)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/call/demo/feed",
            data=json.dumps({"pages": "not-an-int"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5)
        assert exc_info.value.code == 400

        req_mcp = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "site_call", "arguments": {"site": "demo", "action": "feed", "pages": "bad"}}}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_mcp:
            urllib.request.urlopen(req_mcp, timeout=5)
        assert exc_mcp.value.code == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_auto_headlessifier_draft_cap_and_enqueue_exchange(tmp_path: Path):
    auto = hf.AutoHeadlessifier(sites_dir=tmp_path, enabled=True)
    for i in range(270):
        res = auto.record_exchange(
            {
                "url": f"https://cap.example.test/api/ep{i}",
                "method": "GET",
                "status": 200,
                "mime_type": "application/json",
                "response_json": {"items": [{"id": i}]},
            },
            page_url="https://cap.example.test/",
        )
        assert res["status"] == "draft"
    assert len(auto._drafts) <= 256
    assert auto.enqueue_exchange({"url": "https://cap.example.test/api/ep0", "method": "POST", "status": 200}, page_url="https://cap.example.test/") is True


def test_compiled_adapter_preserves_content_fields_and_raw_flag(tmp_path: Path):
    payload = {
        "nbHits": 42,
        "page": 0,
        "hits": [
            {
                "objectID": "123",
                "title": "Faster Mac Use Audit",
                "url": "https://example.test/story",
                "author": "alice",
                "points": 199,
                "num_comments": 34,
                "email": "private@example.test",
            }
        ],
    }
    compiled = site_compiler.compile_samples(
        [
            {
                "url": "https://news.example.test/api/v1/search?query=fmu",
                "method": "GET",
                "status": 200,
                "mime_type": "application/json",
                "resource_type": "fetch",
                "request_headers": {"Accept": "application/json"},
                "response_json": payload,
            }
        ],
        name="news-demo",
    )["news.example.test"]
    action_name, action = next(iter(compiled["actions"].items()))
    fields = action["extract"]["fields"]
    assert {"title", "url", "author"} <= set(fields)
    assert "email" not in fields
    hf.save_adapter(compiled, sites_dir=tmp_path, merge=False)

    # Projected replay returns real content fields (never [{}])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            hf,
            "execute_http_tier1",
            lambda *_a, **_kw: {"ok": True, "status": 200, "json": payload, "body": json.dumps(payload), "ms": 5.0},
        )
        projected = hf.run_site_action("news-demo", action_name, {"query": "fmu"}, sites_dir=tmp_path)
        raw_res = hf.run_site_action("news-demo", action_name, {"query": "fmu"}, raw=True, sites_dir=tmp_path)

    assert projected["ok"] is True
    assert isinstance(projected["data"], list) and len(projected["data"]) == 1
    assert projected["data"][0]["title"] == "Faster Mac Use Audit"
    assert projected["data"][0]["author"] == "alice"
    assert "email" not in projected["data"][0]
    assert raw_res["ok"] is True
    assert raw_res["data"]["nbHits"] == 42
    assert raw_res["data"]["hits"][0]["points"] == 199


def test_site_auth_daemon_routing_and_runtime_handlers(tmp_path: Path, monkeypatch):
    from fmu import cli
    from fmu.cua_runtime import FasterMacUseRuntime

    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    hf.save_adapter(
        {
            "site": "priv-site",
            "domain": "priv.example.test",
            "actions": {
                "me": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "verified": True,
                    "request": {"method": "GET", "url": "https://priv.example.test/api/me", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json"},
                }
            },
        },
        sites_dir=tmp_path,
        merge=False,
    )

    class _Browser:
        def extension_connected(self) -> bool:
            return True

        def bg_fetch(self, _url: str, _opts: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True, "status": 200, "json": {"username": "lifan"}}

    rt = object.__new__(FasterMacUseRuntime)
    rt.browser = _Browser()
    rt._lazy_site_tab_fetch = lambda _d, _u, _o: {"ok": True, "status": 200, "json": {"username": "lifan"}}

    quick_rows = json.loads(rt._handle_headlessify_request({"op": "authStatus", "full": False}))
    assert len(quick_rows) == 1 and quick_rows[0]["status"] == "logged_in"

    full_rows = json.loads(rt._handle_headlessify_request({"op": "authStatus", "full": True}))
    assert len(full_rows) == 1 and full_rows[0]["status"] == "logged_in" and full_rows[0]["identity"] == "lifan"

    ref = json.loads(rt._handle_headlessify_request({"op": "authRefresh", "force": True}))
    assert ref["ok"] is True and [r["site"] for r in ref["refreshed"]] == ["priv-site"]

    # CLI routes via daemon when FMU_HOME / FMU_SITES_DIR are unset
    monkeypatch.delenv("FMU_SITES_DIR", raising=False)
    monkeypatch.delenv("FMU_HOME", raising=False)
    daemon_reqs: list[dict[str, Any]] = []

    def _fake_exec(req: dict[str, Any], _entry: Path) -> str:
        daemon_reqs.append(req)
        if req["headlessify"]["op"] == "authStatus":
            return json.dumps([{"site": "priv-site", "status": "logged_in"}])
        return json.dumps({"ok": True, "refreshed": ["priv-site"]})

    monkeypatch.setattr(cli, "execute_via_daemon", _fake_exec)
    assert cli._run_site_cli(["auth", "status", "--full", "priv-site"]) == 0
    assert cli._run_site_cli(["auth", "refresh", "--force", "priv-site"]) == 0
    assert daemon_reqs[0]["headlessify"] == {"op": "authStatus", "full": True, "sites": ["priv-site"]}
    assert daemon_reqs[1]["headlessify"] == {"op": "authRefresh", "force": True, "sites": ["priv-site"]}


def test_site_serve_enforces_sites_filter_and_sdk_uses_site_call(tmp_path: Path, monkeypatch):
    import urllib.error
    import urllib.request
    from fmu import site_mcp

    allowed = {
        "site": "allowed-site",
        "domain": "allowed.example.test",
        "actions": {
            "feed": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "request": {"method": "GET", "url": "https://allowed.example.test/feed", "auth": {"kind": "chrome_session"}},
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    blocked = {
        "site": "blocked-site",
        "domain": "blocked.example.test",
        "actions": {
            "feed": {
                "side_effect": "read",
                "tier": "http",
                "request": {"method": "GET", "url": "https://blocked.example.test/feed", "auth": {"kind": "public"}},
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    hf.save_adapter(allowed, sites_dir=tmp_path, merge=False)
    hf.save_adapter(blocked, sites_dir=tmp_path, merge=False)

    routed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        site_mcp,
        "site_call",
        lambda site, action="", args=None, **kw: (routed.append((site, action)), {"ok": True, "site": site, "action": action, "data": [1]})[1],
    )

    srv = site_serve.create_site_http_server("127.0.0.1", 0, sites=["allowed-site"], sites_dir=tmp_path)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        req_ok = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/call/allowed-site/feed",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=5) as resp:
            assert json.loads(resp.read().decode("utf-8"))["ok"] is True

        req_blocked = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/call/blocked-site/feed",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_blocked:
            urllib.request.urlopen(req_blocked, timeout=5)
        assert exc_blocked.value.code == 403

        req_mcp_blocked = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=json.dumps(
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "site_call", "arguments": {"site": "blocked-site", "action": "feed"}}}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_mcp:
            urllib.request.urlopen(req_mcp_blocked, timeout=5)
        assert exc_mcp.value.code == 400
    finally:
        srv.shutdown()
        srv.server_close()

    assert routed == [("allowed-site", "feed")]

    # Generated Python SDK routes through site_mcp.site_call
    py_sdk = site_codegen.generate_python_client(allowed)
    assert "from fmu.site_mcp import site_call" in py_sdk
    ns: dict[str, Any] = {}
    exec(compile(py_sdk, "allowed_site_client.py", "exec"), ns)
    client = ns["AllowedSiteClient"]()
    assert client.feed()["ok"] is True
    assert routed[-1] == ("allowed-site", "feed")


def test_stop_network_capture_preserves_blocked_writes_and_multi_action_heal(tmp_path: Path, monkeypatch):
    from fmu.browser_engine import BrowserEngine
    from fmu.cua_runtime import FasterMacUseRuntime

    # 1. Real BrowserEngine.stop_network_capture preserves blockedWrites from extension RPC
    eng = object.__new__(BrowserEngine)

    class _RawPage:
        chrome_tab_id = 77
        reuse_error = None

        def _rpc(self, method: str, _params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            assert method == "stopNetworkCapture"
            return {
                "ok": True,
                "records": [{"url": "https://ex.test/api/list", "method": "GET", "status": 200}],
                "blockedWrites": [{"url": "https://ex.test/api/delete", "method": "DELETE"}],
            }

    class _TabSess:
        is_extension = True
        _raw_page = _RawPage()
        _net_capture_lock = threading.Lock()
        _net_capture_active = True
        _net_capture_records: list[dict[str, Any]] = []
        _net_action_log: list[dict[str, Any]] = []

    eng._tabs = {"tab-1": _TabSess()}
    stopped = eng.stop_network_capture("tab-1")
    assert stopped["ok"] is True
    assert stopped["blockedWrites"] == [{"url": "https://ex.test/api/delete", "method": "DELETE"}]
    assert len(stopped["records"]) == 1

    # 2. Multi-action heal recaptures the specific drifting action (action2), not always action1
    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    hf.save_adapter(
        {
            "site": "multi-heal",
            "domain": "multi.example.test",
            "actions": {
                "first_ok": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "request": {"method": "GET", "url": "https://multi.example.test/api/first", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json", "required_keys": ["ok_items"]},
                },
                "second_drift": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "request": {"method": "GET", "url": "https://multi.example.test/api/old-second", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
                },
            },
        },
        sites_dir=tmp_path,
        merge=False,
    )

    recaptured_actions: list[str] = []

    def _fake_recapture(_adapter: dict[str, Any], action_name: str, **_kw: Any) -> dict[str, Any]:
        recaptured_actions.append(action_name)
        return {
            "ok": True,
            "action": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "request": {"method": "GET", "url": "https://multi.example.test/api/new-second", "auth": {"kind": "chrome_session"}},
                "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
            },
        }

    class _Browser:
        def bg_fetch(self, url: str, _opts: dict[str, Any]) -> dict[str, Any]:
            if url.endswith("/first"):
                return {"ok": True, "status": 200, "json": {"ok_items": [1]}}
            if url.endswith("/new-second"):
                return {"ok": True, "status": 200, "json": {"items": [{"id": 2}]}}
            return {"ok": False, "status": 404, "contentType": "text/html", "body": "gone"}

    rt = object.__new__(FasterMacUseRuntime)
    rt.browser = _Browser()
    rt._lazy_site_tab_fetch = lambda _d, url, opts: rt.browser.bg_fetch(url, opts)
    monkeypatch.setattr(hf, "execute_http_tier1", lambda *_a, **_kw: {"status": 200, "body": "<html></html>"})
    monkeypatch.setattr(site_heal, "recapture_site_action", _fake_recapture)

    out = json.loads(rt._handle_headlessify_request({"op": "heal", "domain": "multi-heal", "force": True}))
    assert out["ok"] is True
    assert recaptured_actions == ["second_drift"]
    assert out["healed"]["second_drift"]["level"] == "L3"


def test_run_site_action_catches_shape_baseline_degradation_and_graphql_partial_errors(tmp_path: Path):
    good = {
        "items": [
            {"id": "1", "title": "First item", "price": 10},
            {"id": "2", "title": "Second item", "price": 20},
            {"id": "3", "title": "Third item", "price": 30},
        ]
    }
    degraded = {
        "items": [
            {"id": "1", "title": "<div>N/A</div>", "price": None},
            {"id": "2", "title": "<div>N/A</div>", "price": None},
            {"id": "3", "title": "<div>N/A</div>", "price": None},
        ]
    }
    baseline = site_classify.shape_of(good, items_path="items")
    hf.save_adapter(
        {
            "site": "shape-demo",
            "domain": "shape.example.test",
            "actions": {
                "catalog": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "request": {"method": "GET", "url": "https://shape.example.test/api/catalog", "auth": {"kind": "chrome_session"}},
                    "extract": {"items": "items", "fields": ["id", "title", "price"]},
                    "contract": {
                        "status": 200,
                        "content_type": "json",
                        "required_keys": ["items"],
                        "shape_baseline": baseline,
                    },
                },
                "gql": {
                    "side_effect": "read",
                    "tier": "mv3_fetch",
                    "request": {"method": "POST", "url": "https://shape.example.test/graphql", "auth": {"kind": "chrome_session"}},
                    "contract": {"status": 200, "content_type": "json"},
                },
            },
        },
        sites_dir=tmp_path,
        merge=False,
    )

    res_deg = hf.run_site_action(
        "shape-demo",
        "catalog",
        sites_dir=tmp_path,
        bg_fetch_fn=lambda _u, _o: {"ok": True, "status": 200, "json": degraded},
    )
    assert res_deg["ok"] is False
    assert res_deg["drift_detected"] is True
    assert res_deg["failure_class"] == "drift"
    assert res_deg["should_heal"] is True

    res_gql = hf.run_site_action(
        "shape-demo",
        "gql",
        sites_dir=tmp_path,
        bg_fetch_fn=lambda _u, _o: {
            "ok": True,
            "status": 200,
            "json": {"data": {"viewer": None}, "errors": [{"message": "Unauthorized"}], "extensions": {"trace": "abc"}},
        },
    )
    assert res_gql["ok"] is False
    assert res_gql["failure_class"] == "auth_required"

    # Passive MV3 POST hints without response_json keep contract.content_type == "json" when mime_type is JSON
    auto = hf.AutoHeadlessifier(sites_dir=tmp_path, enabled=True)
    ev1 = {"url": "https://shape.example.test/api/search?q=alpha", "method": "GET", "status": 200, "mime_type": "application/json", "response_json": None}
    ev2 = {"url": "https://shape.example.test/api/search?q=beta", "method": "GET", "status": 200, "mime_type": "application/json", "response_json": None}
    assert auto.record_exchange(ev1, page_url="https://shape.example.test/")["status"] == "draft"
    promoted = auto.record_exchange(ev2, page_url="https://shape.example.test/", clean_call_fn=lambda *_a, **_kw: True)
    assert promoted["status"] == "confirmed"
    saved = hf.load_adapter("shape.example.test", sites_dir=tmp_path)
    assert saved is not None
    assert saved["actions"]["search"]["contract"]["content_type"] == "json"
