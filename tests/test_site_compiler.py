from __future__ import annotations

import json
from pathlib import Path

from fmu import headlessify
from fmu.site_compiler import compile_har, compile_samples, heal_site, probe_site
from fmu.site_mcp import TOOLS


def _sample(url: str, *, method: str = "GET", body: dict | None = None, response: dict | None = None, headers: dict | None = None) -> dict:
    return {
        "url": url,
        "method": method,
        "status": 200,
        "mime_type": "application/json",
        "resource_type": "fetch",
        "request_body": body,
        "request_headers": headers or {},
        "response_json": response or {"items": [{"id": 1, "title": "sample"}]},
    }


def test_compile_multi_sample_path_query_and_secret_audit():
    adapter = compile_samples([
        _sample("https://api.example.test/v1/items/12?q=alpha&page=1", headers={"Cookie": "sid=supersecret", "Authorization": "Bearer hidden-token"}),
        _sample("https://api.example.test/v1/items/13?q=beta&page=2", headers={"Cookie": "sid=supersecret"}),
    ])["api.example.test"]
    action = adapter["actions"]["items"]
    assert action["samples"] == 2
    assert action["args"]["id"]["type"] == "int"
    assert action["request"]["query"]["q"] == "{{q}}"
    assert action["pagination"]["parameter"] == "page"
    assert headlessify.audit_adapter_for_secrets(adapter) == []
    text = json.dumps(adapter)
    assert "supersecret" not in text
    assert "hidden-token" not in text


def test_compile_graphql_variables_and_cursor():
    adapter = compile_samples([
        _sample("https://example.test/graphql", method="POST", body={"operationName": "Search", "variables": {"q": "alpha", "after": None}}, response={"data": {"search": {"edges": [{"node": {"id": 1}}], "pageInfo": {"endCursor": "c1"}}}}),
        _sample("https://example.test/graphql", method="POST", body={"operationName": "Search", "variables": {"q": "beta", "after": "c1"}}, response={"data": {"search": {"edges": [{"node": {"id": 2}}], "pageInfo": {"endCursor": "c2"}}}}),
    ])["example.test"]
    action = adapter["actions"]["gql_search"]
    assert action["side_effect"] == "read"
    assert action["request"]["body"]["variables"]["q"] == "{{q}}"
    assert action["request"]["body"]["variables"]["after"] == "{{after}}"
    assert action["pagination"] == {"mode": "cursor", "parameter": "after", "arg": "after", "next": "data.search.pageInfo.endCursor"}
    assert action["contract"]["operation_name"] == "Search"
    assert len(action["contract"]["fingerprint"]) == 16


def test_compile_har(tmp_path: Path):
    har = tmp_path / "capture.har"
    har.write_text(json.dumps({"log": {"entries": [{"request": {"url": "https://har.example.test/api/search?q=a", "method": "GET", "headers": [{"name": "Cookie", "value": "sid=secret"}]}, "response": {"status": 200, "content": {"mimeType": "application/json", "text": json.dumps({"items": [{"id": 1}]})}}}]}}))
    adapter = compile_har(har, name="har-demo")["har.example.test"]
    assert adapter["site"] == "har-demo"
    assert headlessify.audit_adapter_for_secrets(adapter) == []


def test_run_site_action_pages_follows_cursor(tmp_path: Path):
    adapter = {
        "domain": "example.test",
        "actions": {
            "items": {
                "side_effect": "read", "tier": "mv3_fetch",
                "args": {"after": {"type": "string", "default": "start"}},
                "request": {"method": "GET", "url": "https://example.test/items", "query": {"after": "{{after}}"}, "auth": {"kind": "public"}},
                "pagination": {"mode": "cursor", "parameter": "after", "arg": "after"},
                "extract": {"items": "items", "fields": ["id"]},
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    seen: list[str] = []
    def fetch(url, spec):
        from urllib.parse import parse_qs, urlparse
        cursor = parse_qs(urlparse(url).query)["after"][0]
        seen.append(cursor)
        return {"ok": True, "status": 200, "json": {"items": [{"id": cursor}], "nextCursor": "done" if cursor == "start" else ""}}
    result = headlessify.run_site_action("example.test", "items", pages=2, sites_dir=tmp_path, bg_fetch_fn=fetch)
    assert seen == ["start", "done"]
    assert result["pages"] == 2
    assert result["data"] == [{"id": "start"}, {"id": "done"}]


def test_mcp_two_tools_only():
    assert [tool["name"] for tool in TOOLS] == ["site_list", "site_call"]


def test_probe_accepts_full_post_action_spec_and_audits_headers():
    spec = {
        "domain": "example.test",
        "action": "search",
        "actionSpec": {
            "request": {
                "url": "https://example.test/graphql",
                "method": "POST",
                "body": {"operationName": "Search", "variables": {"q": "hello"}},
                "headers": {"Content-Type": "application/json"},
                "auth": {"kind": "public"},
            },
            "contract": {"status": 200, "content_type": "json"},
        },
    }
    result = probe_site(
        spec,
        lambda url, opts: {"ok": True, "status": 200, "json": {"data": {"search": []}}},
        lambda domain, url, opts: {"ok": True, "status": 200, "json": {"data": {"search": []}}},
    )
    assert result["ok"]
    assert result["action"]["request"]["method"] == "POST"
    assert result["action"]["request"]["body"]["operationName"] == "Search"
    assert headlessify.audit_adapter_for_secrets({"domain": "example.test", "request": {"headers": {"Authorization": "Bearer secret"}}})


def test_heal_site_l1_l2_l3_and_write_guard(tmp_path: Path):
    adapter = {"domain": "heal.example.test", "actions": {
        "read": {"side_effect": "read", "tier": "http", "request": {"method": "GET", "url": "https://heal.example.test/items"}},
        "write": {"side_effect": "write", "tier": "http", "request": {"method": "POST", "url": "https://heal.example.test/items"}},
    }}
    headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    calls = []
    def probe(name, spec):
        calls.append(name)
        return {"ok": len(calls) > 1, "status": 401 if len(calls) == 1 else 200}
    result = heal_site("heal.example.test", sites_dir=tmp_path, probe=probe, relogin=lambda endpoint: True)
    assert result["ok"] and result["healed"]["read"]["level"] == "L1"
    assert calls == ["read", "read"]
    result2 = heal_site("heal.example.test", "read", sites_dir=tmp_path, probe=lambda n, s: {"ok": True, "status": 200})
    assert result2["healed"]["read"]["level"] == "L2"
    result3 = heal_site("heal.example.test", "read", sites_dir=tmp_path, probe=lambda n, s: {"ok": False, "drift_detected": True}, rerecord=lambda d, n: {"side_effect": "read", "tier": "http", "request": {"method": "GET", "url": "https://heal.example.test/items-v2"}})
    assert result3["healed"]["read"]["level"] == "L3"
    assert (tmp_path / "heal.example.test.yaml.bak").is_file()


def test_site_output_budget_preserves_rows_and_marks_truncation():
    from fmu.headlessify import cap_site_output
    rows, truncated = cap_site_output([{"id": i, "title": "x" * 100} for i in range(20)], 1024)
    assert truncated
    assert rows
    assert len(str(rows)) <= 1024


def test_heal_failure_preserves_prior_adapter(tmp_path: Path):
    adapter = {"domain": "stable.example.test", "actions": {"read": {"side_effect": "read", "tier": "http", "request": {"method": "GET", "url": "https://stable.example.test/items"}}}}
    path = headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    before = path.read_bytes()
    result = heal_site("stable.example.test", sites_dir=tmp_path, probe=lambda n, s: {"ok": False, "drift_detected": True})
    assert not result["ok"]
    assert path.read_bytes() == before
    assert result["diagnostics"]["read"]["prior_preserved"] is True
    assert "reprobe_command" in result["diagnostics"]["read"]
    assert "contract_diff" in result["diagnostics"]["read"]


def test_compile_one_trace_pagination_pn_and_fingerprint():
    adapter = compile_samples([
        _sample("https://api.example.test/v1/feed?pn=1&ps=10", response={"data": {"list": [{"id": 1, "views": 10}]}}),
        _sample("https://poe.ninja/poe2/api/data/index-state", response={"economyLeagues": [{"name": "Standard"}]}),
    ])
    action = adapter["api.example.test"]["actions"]["feed"]
    assert action["pagination"] == {"mode": "page", "parameter": "pn", "arg": "pn"}
    assert len(action["contract"]["fingerprint"]) == 16
    assert headlessify.audit_adapter_for_secrets(adapter["api.example.test"]) == []
    poe_act = adapter["poe.ninja"]["actions"]["data_index_state"]
    assert poe_act["request"]["url"] == "https://poe.ninja/poe2/api/data/index-state"
    assert poe_act["args"] == {}


def test_cap_site_output_oversized_row_and_auto_action_selection(tmp_path: Path):
    from fmu.headlessify import cap_site_output
    rows, truncated = cap_site_output([{"id": 1, "body": "a" * 2500}], 1024)
    assert truncated
    assert isinstance(rows, list) and len(rows) == 1
    assert len(json.dumps(rows, ensure_ascii=False)) <= 1024

    adapter = {
        "domain": "auto.example.test",
        "actions": {
            "post_item": {"side_effect": "write", "tier": "http", "request": {"method": "POST", "url": "https://auto.example.test/items"}},
            "feed": {
                "side_effect": "read", "tier": "mv3_fetch", "verified": True,
                "request": {"method": "GET", "url": "https://auto.example.test/feed", "auth": {"kind": "chrome_session"}},
                "extract": {"items": "items", "fields": ["id"]},
                "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
            },
        },
    }
    headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    res = headlessify.run_site_action(
        "auto.example.test", "auto", sites_dir=tmp_path,
        bg_fetch_fn=lambda u, o: {"ok": True, "status": 200, "json": {"items": [{"id": 7}]}},
    )
    assert res["ok"]
    assert res["action"] == "feed"
    assert res["data"] == [{"id": 7}]


def test_heal_preserves_sibling_actions_and_reports_contract_diff(tmp_path: Path):
    adapter = {
        "domain": "drift.example.test",
        "actions": {
            "feed": {
                "side_effect": "read", "tier": "mv3_fetch",
                "request": {"method": "GET", "url": "https://drift.example.test/feed", "auth": {"kind": "chrome_session"}},
                "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
            },
            "create": {
                "side_effect": "write", "tier": "mv3_fetch",
                "request": {"method": "POST", "url": "https://drift.example.test/feed", "auth": {"kind": "chrome_session"}},
            },
        },
    }
    path = headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    before = path.read_bytes()
    # Failing L3 replacement must preserve prior adapter byte-for-byte
    def bad_rerecord():
        return {"drift.example.test": {"actions": {"feed": {
            "side_effect": "read", "tier": "mv3_fetch",
            "request": {"method": "GET", "url": "https://drift.example.test/feed-v2", "auth": {"kind": "chrome_session"}},
            "contract": {"status": 200, "content_type": "json", "required_keys": ["items"]},
        }}}}
    res_fail = heal_site(
        "drift.example.test", "feed", sites_dir=tmp_path,
        rerecord=bad_rerecord,
        bg_fetch_fn=lambda u, o: {"ok": False, "status": 404, "contentType": "text/html", "body": "missing"},
    )
    assert not res_fail["ok"]
    assert path.read_bytes() == before
    assert res_fail["diagnostics"]["feed"]["contract_diff"]["actual_status"] == 404
    assert res_fail["diagnostics"]["feed"]["prior_preserved"] is True

    # Verified L3 replacement updates `feed` while preserving sibling `create`
    def good_bg(url, opts):
        if url.endswith("/feed-v2"):
            return {"ok": True, "status": 200, "contentType": "application/json", "json": {"items": [{"id": 1}]}}
        return {"ok": False, "status": 404, "contentType": "text/html", "body": "old"}

    res_ok = heal_site("drift.example.test", "feed", sites_dir=tmp_path, rerecord=bad_rerecord, bg_fetch_fn=good_bg)
    assert res_ok["ok"]
    assert res_ok["healed"]["feed"]["level"] == "L3"
    saved = headlessify.load_adapter("drift.example.test", sites_dir=tmp_path)
    assert saved is not None
    assert "create" in saved["actions"]
    assert saved["actions"]["feed"]["request"]["url"].endswith("/feed-v2")


def test_site_mcp_stdio_roundtrip(tmp_path: Path, monkeypatch):
    from fmu.site_mcp import serve

    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    adapter = {
        "domain": "mcp.example.test",
        "actions": {
            "feed": {
                "side_effect": "read", "tier": "http", "verified": True,
                "request": {"method": "GET", "url": "https://mcp.example.test/feed", "auth": {"kind": "public"}},
                "contract": {"status": 200, "content_type": "json"},
            }
        },
    }
    headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    lines = iter([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "site_list", "arguments": {}}}) + "\n",
        "",
    ])
    out: list[str] = []
    serve(read_line=lambda: next(lines, ""), write_line=out.append)
    replies = [json.loads(item) for item in out]
    assert replies[0]["result"]["serverInfo"]["name"] == "fmu-site"
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["site_list", "site_call"]
    assert any(r["domain"] == "mcp.example.test" for r in replies[2]["result"]["structuredContent"])


def test_warm_site_tab_reuse_and_shutdown_cleanup():
    import threading
    from fmu.cua_runtime import FasterMacUseRuntime

    rt = object.__new__(FasterMacUseRuntime)
    rt._global_lock = threading.RLock()
    rt._site_warm_tabs = {}
    created: list[str] = []
    closed: list[str] = []

    class FakeTab:
        def __init__(self, tid: str):
            self.tab_id = tid
            self.alive = True
        def close(self):
            self.alive = False
            closed.append(self.tab_id)

    class FakeBrowser:
        def __init__(self):
            self._tabs: dict[str, FakeTab] = {}
        def _is_session_alive(self, sess):
            return bool(sess and sess.alive)
        def _find_session_for_tab_or_domain(self, domain):
            for s in self._tabs.values():
                if s.alive:
                    return s
            return None
        def tab_fetch(self, domain, url, opts):
            return {"ok": True, "status": 200, "url": url, "json": {"ok": True}}

    class FakeCua:
        def __init__(self, browser):
            self.browser = browser
        def createBrowserTab(self, mode, url, opts):
            tid = f"warm-{len(created) + 1}"
            created.append(tid)
            t = FakeTab(tid)
            self.browser._tabs[tid] = t
            return t

    class FakeSession:
        def __init__(self, browser):
            self.cua = FakeCua(browser)

    rt.browser = FakeBrowser()
    rt._get_agent_session = lambda agent_id="default": FakeSession(rt.browser)

    for _ in range(3):
        res = rt._lazy_site_tab_fetch("warm.example.test", "https://warm.example.test/api", {})
        assert res["ok"]
    assert created == ["warm-1"]
    assert closed == []
    rt._close_warm_site_tabs(max_age=None)
    assert closed == ["warm-1"]
    assert rt._site_warm_tabs == {}
