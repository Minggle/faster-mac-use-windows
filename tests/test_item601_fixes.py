# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Regression tests for Item 601 (all 10 P0/P1/P2 FMU & Site2CLI fixes)."""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from fmu import autofill_bridge, cli, headlessify, mcp_schema, site_classify, site_extract, site_mcp
from fmu.browser_engine import BrowserEngine
from fmu.cua_runtime import FasterMacUseRuntime
from fmu.ext_bridge import ExtensionWebSocketBridge
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bg_harness import run_bg_json


# ---------------------------------------------------------------------------
# [P0-1] site_batch routes Tier-2 mv3_fetch through daemon runSiteBatch RPC
# ---------------------------------------------------------------------------

def test_p0_1_site_batch_routes_mv3_through_daemon(monkeypatch):
    monkeypatch.delenv("FMU_HOME", raising=False)
    monkeypatch.delenv("FMU_SITES_DIR", raising=False)
    adapter = {
        "site": "mv3-feed",
        "domain": "feed.example.test",
        "actions": {
            "list": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "verified": True,
                "request": {"method": "GET", "url": "https://feed.example.test/api/list", "auth": {"kind": "chrome_session"}},
            }
        },
    }
    monkeypatch.setattr(headlessify, "load_adapter", lambda site, **kw: adapter if site == "mv3-feed" else None)
    monkeypatch.setattr(cli, "can_connect_runtime_daemon", lambda: False)

    seen_reqs: list[dict[str, Any]] = []

    def fake_exec(req: dict[str, Any], _entry: Path) -> str:
        seen_reqs.append(req)
        return json.dumps({
            "ok": True,
            "count": 1,
            "single_ipc": True,
            "results": [{"ok": True, "site": "mv3-feed", "action": "list", "tier": "mv3_fetch", "status": 200, "data": [{"id": 1}]}],
        })

    monkeypatch.setattr(cli, "execute_via_daemon", fake_exec)
    res = site_mcp.call_tool(
        "site_batch",
        {"calls": [{"site": "mv3-feed", "action": "list", "args": {"limit": 2}}], "concurrency": 2},
    )
    assert res["ok"] is True
    assert res["single_ipc"] is True
    assert len(seen_reqs) == 1
    assert "runSiteBatch" in seen_reqs[0]
    assert seen_reqs[0]["runSiteBatch"]["concurrency"] == 2

    # Also verify `each` fan-out mode routes through runSiteBatch
    res_each = site_mcp.call_tool(
        "site_batch",
        {"site": "mv3-feed", "action": "list", "each": "tag", "values": ["a", "b"], "concurrency": 2},
    )
    assert res_each["ok"] is True
    assert len(seen_reqs) == 2
    assert seen_reqs[1]["runSiteBatch"]["each"] == "tag"
    assert seen_reqs[1]["runSiteBatch"]["values"] == ["a", "b"]


def test_p0_1_runtime_execute_run_site_batch_uses_bg_fetch_batch(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    for slug, dom in (("alpha-site", "alpha.example.test"), ("beta-site", "beta.example.test")):
        headlessify.save_adapter(
            {
                "site": slug,
                "domain": dom,
                "actions": {
                    "items": {
                        "side_effect": "read",
                        "tier": "mv3_fetch",
                        "verified": True,
                        "request": {"method": "GET", "url": f"https://{dom}/api/items", "auth": {"kind": "chrome_session"}},
                        "extract": {"items": "items", "fields": ["id"]},
                    }
                },
            },
            sites_dir=tmp_path,
            merge=False,
        )

    rt = FasterMacUseRuntime()
    try:
        captured: list[list[dict[str, Any]]] = []

        def fake_bg_batch(requests: list[dict[str, Any]], concurrency: int = 4) -> dict[str, Any]:
            captured.append(requests)
            return {
                "ok": True,
                "count": len(requests),
                "results": [
                    {"ok": True, "status": 200, "json": {"items": [{"id": idx + 1}]}}
                    for idx, _ in enumerate(requests)
                ],
            }

        monkeypatch.setattr(rt.browser, "bg_fetch_batch", fake_bg_batch)
        out_raw = rt.execute({
            "runSiteBatch": {
                "calls": [
                    {"site": "alpha-site", "action": "items"},
                    {"site": "beta-site", "action": "items"},
                ],
                "concurrency": 2,
            }
        })
        out = json.loads(out_raw)
        assert out["ok"] is True
        assert out["single_ipc"] is True
        assert out["count"] == 2
        assert len(captured) == 1 and len(captured[0]) == 2
    finally:
        rt.shutdown()


# ---------------------------------------------------------------------------
# [P0-2] mv3_fetch same-origin POST/PUT/GraphQL CORS via DNR session rules
# ---------------------------------------------------------------------------

def test_p0_2_mv3_bgfetch_post_rewrites_origin_referer_and_cleans_dnr_rules():
    preamble = """
    const dnrOps = [];
    const activeRuleIds = new Set();
    const fetchCalls = [];
    globalThis.chrome = {
      runtime: { id: "testextid123", onStartup: { addListener() {} }, onInstalled: { addListener() {} } },
      alarms: { create() {}, onAlarm: { addListener() {} } },
      tabs: { onRemoved: { addListener() {} }, onUpdated: { addListener() {} }, onActivated: { addListener() {} }, onReplaced: { addListener() {} }, query: async () => [] },
      tabGroups: { onRemoved: { addListener() {} }, onUpdated: { addListener() {} } },
      debugger: { onEvent: { addListener() {} }, onDetach: { addListener() {} } },
      downloads: { onCreated: { addListener() {} }, onChanged: { addListener() {} } },
      storage: { local: { get: async () => ({}), set: async () => {} }, session: { get: async () => ({}), set: async () => {} } },
      declarativeNetRequest: {
        getSessionRules: async () => Array.from(activeRuleIds).map(id => ({ id })),
        updateSessionRules: async (opts) => {
          dnrOps.push(opts);
          for (const id of (opts.removeRuleIds || [])) activeRuleIds.delete(id);
          for (const r of (opts.addRules || [])) activeRuleIds.add(r.id);
        }
      }
    };
    globalThis.fetch = async (url, init) => {
      fetchCalls.push({ url, method: init.method, headers: { ...(init.headers || {}) }, activeCount: activeRuleIds.size });
      if (url.includes("/boom")) throw new Error("network boom");
      return {
        ok: true,
        status: 200,
        url,
        headers: { get: (k) => k.toLowerCase() === "content-type" ? "application/json" : null, forEach: (fn) => fn("application/json", "content-type") },
        text: async () => JSON.stringify({ ok: true })
      };
    };
    """
    body = """
    const rPost = await handleBgFetch({
      url: "https://api.broker.example/v1/positions",
      method: "POST",
      headers: { "Content-Type": "application/json", "Origin": "https://broker.example" },
      body: { account: "demo" }
    });
    const rGet = await handleBgFetch({ url: "https://api.broker.example/v1/quote", method: "GET" });
    let boomCaught = false;
    try {
      await handleBgFetch({ url: "https://api.broker.example/boom", method: "POST", body: "{}" });
    } catch (_) {
      boomCaught = true;
    }
    const batchRes = await handleBgFetchBatch({
      requests: [
        { url: "https://api.broker.example/v1/a", method: "POST", body: "{}" },
        { url: "https://api.broker.example/v1/b", method: "PUT", body: "{}" }
      ],
      concurrency: 2
    });
    const addOps = dnrOps.filter(op => op.addRules && op.addRules.length);
    return {
      rPostOk: rPost.ok,
      rGetOk: rGet.ok,
      boomCaught,
      batchOk: batchRes.ok,
      remainingRuleIds: Array.from(activeRuleIds),
      fetchCalls,
      addedRules: addOps.map(op => op.addRules[0])
    };
    """
    res = run_bg_json(preamble, body)
    assert res["rPostOk"] is True
    assert res["rGetOk"] is True
    assert res["boomCaught"] is True
    assert res["batchOk"] is True
    assert res["remainingRuleIds"] == []  # Every session rule cleaned up in finally!
    # GET did NOT install a DNR rule (activeCount == 0); POST/PUT/boom DID (4 rules total)
    assert res["fetchCalls"][1]["method"] == "GET" and res["fetchCalls"][1]["activeCount"] == 0
    assert "Origin" not in res["fetchCalls"][0]["headers"]
    assert len(res["addedRules"]) == 4
    first_rule = res["addedRules"][0]
    assert first_rule["condition"]["tabIds"] == [-1]
    assert first_rule["condition"]["requestDomains"] == ["api.broker.example"]
    hdr_map = {h["header"]: h["value"] for h in first_rule["action"]["requestHeaders"]}
    assert hdr_map["Origin"] == "https://broker.example"
    assert hdr_map["Referer"] == "https://broker.example/"
    # Concurrent batch calls used distinct rule IDs
    assert res["addedRules"][2]["id"] != res["addedRules"][3]["id"]


# ---------------------------------------------------------------------------
# [P0-3] Site2CLI auth.kind="storage_token" (in-MV3 zero-plaintext Bearer)
# ---------------------------------------------------------------------------

def test_p0_3_storage_token_in_mv3_cache_refresh_and_zero_leakage():
    secret_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkZW1vX3VzZXIifQ.SUPER_SECRET_SIG_987654"
    secret_jwt_2 = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkZW1vX3VzZXIyIn0.REFRESHED_SECRET_SIG_12345"
    preamble = f"""
    const SECRET_1 = {json.dumps(secret_jwt)};
    const SECRET_2 = {json.dumps(secret_jwt_2)};
    let scriptCalls = 0;
    let fetchAttempt = 0;
    let seenAuthHeaders = [];
    let createdTabs = [];
    let removedTabs = [];
    let tabList = [{{ id: 77, url: "https://app.example.test/portfolio", discarded: false }}];
    globalThis.chrome = {{
      runtime: {{ id: "testextid123", onStartup: {{ addListener() {{}} }}, onInstalled: {{ addListener() {{}} }} }},
      alarms: {{ create() {{}}, onAlarm: {{ addListener() {{}} }} }},
      tabs: {{
        onRemoved: {{ addListener() {{}} }}, onUpdated: {{ addListener() {{}} }}, onActivated: {{ addListener() {{}} }}, onReplaced: {{ addListener() {{}} }},
        query: async () => tabList,
        create: async (opts) => {{ const t = {{ id: 99, url: opts.url, status: "complete" }}; createdTabs.push(t); return t; }},
        get: async (id) => ({{ id, status: "complete" }}),
        remove: async (id) => {{ removedTabs.push(id); }}
      }},
      tabGroups: {{ onRemoved: {{ addListener() {{}} }}, onUpdated: {{ addListener() {{}} }} }},
      debugger: {{ onEvent: {{ addListener() {{}} }}, onDetach: {{ addListener() {{}} }} }},
      downloads: {{ onCreated: {{ addListener() {{}} }}, onChanged: {{ addListener() {{}} }} }},
      storage: {{ local: {{ get: async () => ({{}}), set: async () => {{}} }}, session: {{ get: async () => ({{}}), set: async () => {{}} }} }},
      scripting: {{
        executeScript: async () => {{
          scriptCalls++;
          return [{{ result: {{ ok: true, value: scriptCalls === 1 ? SECRET_1 : SECRET_2 }} }}];
        }}
      }}
    }};
    globalThis.fetch = async (url, init) => {{
      fetchAttempt++;
      seenAuthHeaders.push(init.headers && init.headers.Authorization || "");
      // 3rd fetch simulates expired cached token -> 401 -> automatic refresh retry
      if (fetchAttempt === 3) {{
        return {{
          ok: false,
          status: 401,
          url,
          headers: {{ get: () => "application/json", forEach: () => {{}} }},
          text: async () => JSON.stringify({{ error: "expired" }})
        }};
      }}
      return {{
        ok: true,
        status: 200,
        url,
        headers: {{ get: () => "application/json", forEach: (fn) => {{ fn("application/json", "content-type"); fn("Bearer leaked", "authorization"); }} }},
        text: async () => JSON.stringify({{ account: "ok", attempt: fetchAttempt }})
      }};
    }};
    """
    body = """
    clearStorageTokenCache();
    const authSpec = {
      kind: "storage_token",
      origin: "https://app.example.test",
      storage: "localStorage",
      key: "web:auth_state",
      json_path: "access_token",
      header: "Authorization",
      prefix: "Bearer "
    };
    const r1 = await handleBgFetch({ url: "https://api.example.test/v1/holdings", method: "GET", storageAuth: authSpec });
    const r2 = await handleBgFetch({ url: "https://api.example.test/v1/holdings", method: "GET", storageAuth: authSpec });
    // 3rd call hits 401 with cached SECRET_1, auto-refreshes to SECRET_2 and succeeds!
    const r3 = await handleBgFetch({ url: "https://api.example.test/v1/holdings", method: "GET", storageAuth: authSpec });
    // No open tab -> ephemeral hidden tab created and immediately closed in finally!
    clearStorageTokenCache();
    tabList = [];
    const r4 = await handleBgFetch({ url: "https://api.example.test/v1/holdings", method: "GET", storageAuth: authSpec });
    return {
      r1, r2, r3, r4,
      scriptCalls,
      createdTabs: createdTabs.length,
      removedTabs,
      authMatched1: seenAuthHeaders[0] === "Bearer " + SECRET_1,
      authMatched2: seenAuthHeaders[1] === "Bearer " + SECRET_1,
      authMatchedRetry: seenAuthHeaders[3] === "Bearer " + SECRET_2
    };
    """
    res = run_bg_json(preamble, body)
    serialized_results = json.dumps([res["r1"], res["r2"], res["r3"], res["r4"]])
    assert secret_jwt not in serialized_results
    assert secret_jwt_2 not in serialized_results
    assert "authorization" not in (res["r1"].get("headers") or {})
    assert res["r1"]["ok"] is True and res["r2"]["ok"] is True
    assert res["r3"]["ok"] is True and res["r4"]["ok"] is True
    assert res["authMatched1"] is True
    assert res["authMatched2"] is True
    assert res["authMatchedRetry"] is True
    assert res["scriptCalls"] == 3  # 1st fetch, 401 refresh, ephemeral tab fetch (2nd fetch hit cache!)
    assert res["createdTabs"] == 1 and res["removedTabs"] == [99]


def test_p0_3_python_storage_token_adapter_audit_and_dispatch(tmp_path: Path):
    adapter = {
        "site": "spa-demo",
        "domain": "api.spa.example.test",
        "actions": {
            "holdings": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "verified": True,
                "request": {
                    "method": "GET",
                    "url": "https://api.spa.example.test/v1/holdings",
                    "auth": {
                        "kind": "storage_token",
                        "origin": "https://spa.example.test",
                        "storage": "localStorage",
                        "key": "web:auth_state",
                        "json_path": "access_token",
                        "header": "Authorization",
                        "prefix": "Bearer ",
                    },
                },
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    assert headlessify.audit_adapter_for_secrets(adapter) == []
    headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)

    seen_opts: list[dict[str, Any]] = []

    def fake_bg_fetch(url: str, opts: dict[str, Any]) -> dict[str, Any]:
        seen_opts.append(opts)
        return {"ok": True, "status": 200, "json": {"positions": [{"symbol": "NVDA"}]}}

    out = headlessify.run_site_action("spa-demo", "holdings", {}, sites_dir=tmp_path, bg_fetch_fn=fake_bg_fetch)
    assert out["ok"] is True
    assert out["data"] == {"positions": [{"symbol": "NVDA"}]}
    assert seen_opts[0]["storageAuth"]["kind"] == "storage_token"
    assert seen_opts[0]["storageAuth"]["key"] == "web:auth_state"


# ---------------------------------------------------------------------------
# [P1-1] site_list compact summary default + filter params in schema
# ---------------------------------------------------------------------------

def test_p1_1_site_list_compact_default_and_filter_schema(tmp_path: Path, monkeypatch):
    props = mcp_schema.SITE_LIST_TOOL_SCHEMA["inputSchema"]["properties"]
    for key in ("sites", "signatures", "query", "curated_only", "limit", "full"):
        assert key in props

    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    for i in range(12):
        headlessify.save_adapter(
            {
                "site": f"curated-{i}" if i < 6 else f"auto-{i}",
                "domain": f"site{i}.example.test",
                "auto_learned": i >= 6,
                "actions": {
                    "search": {
                        "description": f"Search records on site {i}" + (" finance" if i == 2 else ""),
                        "side_effect": "read",
                        "tier": "http",
                        "request": {
                            "method": "GET",
                            "url": f"https://site{i}.example.test/api/search",
                            "headers": {"X-Demo": "val"},
                            "query": {"q": "{{q}}", "page": "{{page}}"},
                        },
                        "extract": {"items": "results", "fields": ["id", "title", "summary", "url"]},
                        "contract": {"status": 200, "content_type": "json", "required_keys": ["results"]},
                    }
                },
            },
            sites_dir=tmp_path,
            merge=False,
        )

    compact = site_mcp.call_tool("site_list", {})
    full = site_mcp.call_tool("site_list", {"full": True})
    assert len(compact) == 12
    assert all(set(r.keys()) == {"site", "domain", "auto_learned", "actions"} for r in compact)
    assert len(json.dumps(compact)) < len(json.dumps(full)) * 0.4

    curated = site_mcp.call_tool("site_list", {"curated_only": True})
    assert len(curated) == 6
    assert all(not r["auto_learned"] for r in curated)

    queried = site_mcp.call_tool("site_list", {"query": "finance"})
    assert [r["site"] for r in queried] == ["curated-2"]

    limited = site_mcp.call_tool("site_list", {"limit": 3})
    assert len(limited) == 3

    sigs = site_mcp.call_tool("site_list", {"signatures": True, "curated_only": True, "limit": 2})
    assert len(sigs["signatures"]) == 2
    assert all("search(" in s for s in sigs["signatures"])


# ---------------------------------------------------------------------------
# [P1-2] --raw untruncated + declarative HTML extract: in Site2CLI YAML
# ---------------------------------------------------------------------------

def test_p1_2_raw_untruncated_and_html_extract_yaml(tmp_path: Path):
    big_text = "<html><body>" + ("A" * 40000) + "</body></html>"
    capped_zero, trunc_zero = headlessify.cap_site_output(big_text, 0)
    assert trunc_zero is False and len(capped_zero) == len(big_text)

    _, opts_raw = cli._parse_kv_flags(["--raw", "--json"])
    assert opts_raw["raw"] is True and opts_raw["max_chars"] == 0
    _, opts_mc0 = cli._parse_kv_flags(["--max-chars", "0"])
    assert opts_mc0["max_chars"] == 0

    sample_html = """<!doctype html>
    <html>
      <head>
        <title>NVDA Q3 Transcript</title>
        <meta property="og:title" content="NVDA Q3 2026 Earnings Call" />
        <meta name="description" content="Full verbatim earnings call transcript" />
        <script type="application/ld+json">
          {"@context":"https://schema.org","@graph":[
            {"@type":"Organization","name":"ROIC"},
            {"@type":"Article","headline":"NVDA Q3 Earnings","articleBody":"Revenue grew strongly."}
          ]}
        </script>
      </head>
      <body>
        <h1 class="page-title">NVDA Q3 2026 Transcript</h1>
        <article>
          <p class="para">CEO: Welcome to the call.</p>
          <p class="para">CFO: Record data center revenue.</p>
          <a class="source-link" href="https://example.test/filing">10-Q Filing</a>
        </article>
      </body>
    </html>""" + ("<!-- pad -->" * 3000)

    adapter = {
        "site": "transcript-demo",
        "domain": "transcript.example.test",
        "actions": {
            "transcript": {
                "side_effect": "read",
                "tier": "mv3_fetch",
                "verified": True,
                "request": {"method": "GET", "url": "https://transcript.example.test/NVDA"},
                "extract": {
                    "json_ld": {"type": "Article", "fields": ["headline", "articleBody"]},
                    "meta": {"og_title": "og:title"},
                    "css": {
                        "heading": "h1.page-title",
                        "paragraphs": {"selector": "article > p.para", "all": True},
                        "filing_href": "a.source-link@href",
                    },
                },
                "contract": {"status": 200, "content_type": "text"},
            }
        },
    }
    headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)

    fake_bg = lambda u, o: {"ok": True, "status": 200, "contentType": "text/html", "body": sample_html, "json": None}

    # Structured YAML HTML extract
    res_struct = headlessify.run_site_action("transcript-demo", "transcript", {}, sites_dir=tmp_path, bg_fetch_fn=fake_bg)
    assert res_struct["ok"] is True
    assert res_struct["data"]["json_ld"] == {"headline": "NVDA Q3 Earnings", "articleBody": "Revenue grew strongly."}
    assert res_struct["data"]["meta"] == {"og_title": "NVDA Q3 2026 Earnings Call"}
    assert res_struct["data"]["css"]["heading"] == "NVDA Q3 2026 Transcript"
    assert res_struct["data"]["css"]["paragraphs"] == ["CEO: Welcome to the call.", "CFO: Record data center revenue."]
    assert res_struct["data"]["css"]["filing_href"] == "https://example.test/filing"

    # --raw returns full untruncated >36k HTML without 16k cap
    res_raw = headlessify.run_site_action("transcript-demo", "transcript", {}, raw=True, sites_dir=tmp_path, bg_fetch_fn=fake_bg)
    assert res_raw["ok"] is True
    assert res_raw["output_truncated"] is False
    assert len(res_raw["data"]) == len(sample_html)


# ---------------------------------------------------------------------------
# [P1-3] Named tab.click("Log in") ranks <button> ahead of <h1> heading
# ---------------------------------------------------------------------------

def test_p1_3_named_click_prefers_button_over_heading():
    rt = FasterMacUseRuntime()
    try:
        html_doc = (
            "data:text/html,<!doctype html><html><body>"
            "<h1 id='h' onclick='window.__hClicked=(window.__hClicked||0)+1'>Log in</h1>"
            "<p>Enter credentials</p>"
            "<button id='b' type='button' onclick='window.__bClicked=(window.__bClicked||0)+1'>Log in</button>"
            "</body></html>"
        )
        tab = rt.cua.createBrowserTab("headless", html_doc)
        tab.click("Log in").flush()
        counts = tab.evalValue("({h: window.__hClicked || 0, b: window.__bClicked || 0})")
        assert counts == {"h": 0, "b": 1}
    finally:
        rt.shutdown()


# ---------------------------------------------------------------------------
# [P1-4] 2-step Auth0 identifier-first autofill & <select> saved-username
# ---------------------------------------------------------------------------

def test_p1_4_two_step_partial_autofill_and_select_username():
    # Step 1 (Auth0 identifier-first): only email/username field is mounted, password not mounted yet
    step1_fields = [
        {"uid": "@u1", "name": "username", "type": "email", "label": "Email address"},
    ]
    targets_s1 = autofill_bridge._handle_targets(step1_fields, ["password", "username"], None, None)
    assert targets_s1 == [{"op": "autofill", "uid": "@u1", "field": "username"}]

    # Step 2 (password-only or pre-selected non-matching username): only password mounted
    step2_fields = [
        {"uid": "@u2", "name": "password", "type": "password", "label": "Password"},
    ]
    targets_s2 = autofill_bridge._handle_targets(step2_fields, ["username", "password"], None, None)
    assert targets_s2 == [{"op": "autofill", "uid": "@u2", "field": "password"}]

    # Fidelity-style <select> saved-username + password form
    select_login_fields = [
        {"uid": "@u1", "name": "username", "type": "select", "role": "select", "label": "Username"},
        {"uid": "@u2", "name": "password", "type": "password", "label": "Password"},
    ]
    targets_sel = autofill_bridge._handle_targets(select_login_fields, ["username", "password"], None, None)
    assert targets_sel == [
        {"op": "autofill", "uid": "@u1", "field": "username"},
        {"op": "autofill", "uid": "@u2", "field": "password"},
    ]

    # Zero matching fields still raises ValueError
    with pytest.raises(ValueError, match="Missing or ambiguous autofill target"):
        autofill_bridge._handle_targets([{"uid": "@u1", "name": "q", "type": "search"}], ["username", "password"], None, None)

    # Verify extension/lib/autofill.js handles <select> saved-username (both matching option and pre-selected masked value)
    rt = FasterMacUseRuntime()
    try:
        html_doc = (
            "data:text/html,<!doctype html><html><body>"
            "<form>"
            "<select id='u' name='username'><option value='masked_saved_01' selected>j***@example.com</option></select>"
            "<input id='p' name='password' type='password' />"
            "<button type='submit'>Log in</button>"
            "</form></body></html>"
        )
        tab = rt.cua.createBrowserTab("headless", html_doc)
        tab.flush()
        af_js = (Path(__file__).resolve().parents[1] / "extension" / "lib" / "autofill.js").read_text(encoding="utf-8")
        # Extract fillDocument function body and run against live DOM in headless tab
        fn_start = af_js.index("function fillDocument(")
        fn_end = af_js.index("\nexport async function handleAutofill")
        fill_fn_src = af_js[fn_start:fn_end]
        ok = tab.evalValue(f"""(() => {{
          {fill_fn_src}
          const plan = window.__fmu.prepareAutofill({{ selector: '', chromeTabId: 1, documentId: 'd1' }});
          const uField = plan.fields.find(f => f.name === 'username');
          const pField = plan.fields.find(f => f.name === 'password');
          const res = fillDocument(
            location.origin,
            plan.documentToken,
            [
              {{ uid: uField.uid, field: 'username', formField: plan.formFields[uField.uid] }},
              {{ uid: pField.uid, field: 'password', formField: plan.formFields[pField.uid] }}
            ],
            ['real.user@example.com', 's3cr3t-pass']
          );
          return {{ ok: res, uVal: document.getElementById('u').value, pVal: document.getElementById('p').value }};
        }})()""")
        assert ok == {"ok": True, "uVal": "masked_saved_01", "pVal": "s3cr3t-pass"}
    finally:
        rt.shutdown()


# ---------------------------------------------------------------------------
# [P1-5] GraphQL HTTP-200 errors[] soft-auth detection + field consistency
# ---------------------------------------------------------------------------

def test_p1_5_graphql_soft_auth_detection_and_capture_field_consistency():
    # M1-style HTTP 200 GraphQL response with partial non-null anonymous viewer
    m1_payload = {
        "errors": [{"message": "Access denied", "extensions": {"code": "UNAUTHENTICATED"}}],
        "data": {"viewer": {"id": "Vmlld2VyOkFOT04="}},
    }
    err = headlessify.detect_soft_api_error(m1_payload)
    assert err is not None and "auth" in err.lower()

    clf = site_classify.classify_response(200, m1_payload, content_type="application/json")
    assert clf.category == "auth_required"
    assert clf.recovery == "relogin_autofill"

    # Even without extensions.code, base64 Viewer:ANON + errors[] is caught as auth_required
    anon_only = {
        "errors": [{"message": "Could not resolve account"}],
        "data": {"viewer": {"id": "Vmlld2VyOkFOT04="}},
    }
    assert headlessify.detect_soft_api_error(anon_only) is not None
    assert site_classify.classify_response(200, anon_only).category == "auth_required"

    # MV3 bgFetchBatch marks GraphQL auth errors as ok: false with authRequired: true
    preamble = """
    globalThis.chrome = {
      runtime: { id: "testextid123", onStartup: { addListener() {} }, onInstalled: { addListener() {} } },
      alarms: { create() {}, onAlarm: { addListener() {} } },
      tabs: { onRemoved: { addListener() {} }, onUpdated: { addListener() {} }, onActivated: { addListener() {} }, onReplaced: { addListener() {} } },
      tabGroups: { onRemoved: { addListener() {} }, onUpdated: { addListener() {} } },
      debugger: { onEvent: { addListener() {} }, onDetach: { addListener() {} } },
      downloads: { onCreated: { addListener() {} }, onChanged: { addListener() {} } },
      storage: { local: { get: async () => ({}), set: async () => {} }, session: { get: async () => ({}), set: async () => {} } }
    };
    globalThis.fetch = async (url) => ({
      ok: true,
      status: 200,
      url,
      headers: { get: () => "application/json", forEach: () => {} },
      text: async () => JSON.stringify({
        errors: [{ message: "Not logged in", extensions: { code: "UNAUTHENTICATED" } }],
        data: { viewer: { id: "Vmlld2VyOkFOT04=" } }
      })
    });
    """
    mv3_res = run_bg_json(
        preamble,
        'return await handleBgFetchBatch({ requests: [{ url: "https://gql.example.test/graphql", method: "POST", body: { query: "{ viewer { id } }" } }] });',
    )
    assert mv3_res["ok"] is False
    assert mv3_res["results"][0]["ok"] is False
    assert mv3_res["results"][0]["status"] == 200
    assert mv3_res["results"][0]["authRequired"] is True
    assert mv3_res["results"][0]["json"]["data"]["viewer"]["id"] == "Vmlld2VyOkFOT04="

    # start_network_capture preserves logical tabId instead of overwriting with numeric chromeTabId
    eng = BrowserEngine()
    try:
        class _FakeRawPage:
            chrome_tab_id = 4242

            def _rpc(self, method: str, params: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
                return {"ok": True, "tabId": 4242, "capturing": True}

        class _FakeSess:
            tab_id = "t1"
            is_extension = True
            _raw_page = _FakeRawPage()
            _net_capture_lock = threading.Lock()
            _net_capture_active = False
            _net_capture_records: list[Any] = []
            _net_action_seq = 0
            _net_action_log: list[Any] = []

        eng._tabs["t1"] = _FakeSess()  # type: ignore[assignment]
        eng._is_session_alive = lambda s: True  # type: ignore[method-assign]
        started = eng.start_network_capture("t1")
        assert started["tabId"] == "t1"
        assert started["chromeTabId"] == 4242
        assert started["capturing"] is True
    finally:
        eng.shutdown()


# ---------------------------------------------------------------------------
# [P2-1] Auto-learner telemetry blocklist + quiet cua tab observation
# ---------------------------------------------------------------------------

def test_p2_1_auto_learner_telemetry_blocklist_and_quiet_observe(tmp_path: Path):
    noisy_urls = [
        "https://app.example.test/api/client_offers",
        "https://app.example.test/signup_2/step",
        "https://app.example.test/kaizen/experiments/active",
        "https://app.example.test/v1/telemetry/events",
        "https://app.example.test/api/analytics/ping",
        "https://app.example.test/v2/metrics",
    ]
    learner = headlessify.AutoHeadlessifier(sites_dir=tmp_path, enabled=True)
    for u in noisy_urls:
        assert headlessify.is_noise_request(u, method="GET", mime_type="application/json") is True
        assert learner.on_json_endpoint_hint(u, page_url="https://app.example.test/") is False

    # Quiet mode on tab.goto / tab.waitFor returns 1-line receipt without DOM or CSP dump
    rt = FasterMacUseRuntime()
    try:
        html_doc = "data:text/html,<!doctype html><html><body><h1>Quiet Test</h1><button>Click Me</button></body></html>"
        tab = rt.cua.createBrowserTab("headless", "about:blank")
        out = tab.goto(html_doc, quiet=True).waitFor("Quiet Test", quiet=True).flush()
        assert out.startswith("# ok tab=")
        assert "@u" not in out
        assert "! page_errors" not in out
        assert len(out.splitlines()) == 1
    finally:
        rt.shutdown()


# ---------------------------------------------------------------------------
# [P2-2] Transient MV3 extension WebSocket disconnect grace/retry
# ---------------------------------------------------------------------------

def test_p2_2_transient_ws_disconnect_grace_and_retry(monkeypatch):
    bridge = ExtensionWebSocketBridge(preferred_port=0)
    # Simulate a bridge that was recently connected and momentarily has 0 clients
    bridge._last_connected_mono = time.monotonic()
    assert bridge.had_recent_connection(30.0) is True

    waited: list[float] = []

    class _FakeClient:
        client_id = "c1"
        profile_id = "p1"
        extension_origin = "chrome-extension://abc"
        hello_info: dict[str, Any] = {}

    fake_client = _FakeClient()

    def fake_wait(timeout: float = 2.0) -> bool:
        waited.append(timeout)
        with bridge._client_lock:
            bridge._clients["c1"] = fake_client  # type: ignore[assignment]
            bridge._ready_event.set()
        return True

    monkeypatch.setattr(bridge, "wait_connected", fake_wait)
    monkeypatch.setattr(bridge, "_call_rpc_on_client", lambda c, m, p, t, check_stopped=True: {"ok": True, "method": m})

    res = bridge.call_rpc("bgFetch", {"url": "https://example.test/api"})
    assert res == {"ok": True, "method": "bgFetch"}
    assert len(waited) == 1 and waited[0] >= 1.5
