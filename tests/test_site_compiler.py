from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from fmu import cli, headlessify, site_mcp
from fmu.site_compiler import coerce_args, compile_har, compile_samples, heal_site, probe_site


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
    encoded = base64.b64encode(json.dumps({"items": [{"id": 1}]}).encode("utf-8")).decode("ascii")
    wrapped = encoded[:12] + "\n" + encoded[12:]
    har.write_text(json.dumps({"log": {"entries": [{
        "request": {
            "url": "https://har.example.test/api/search?q=a",
            "method": "GET",
            "headers": [
                {"name": "Cookie", "value": "sid=secret"},
                {"name": "Cookie", "value": "csrf=tok123456"},
                {"name": "X-CSRF-Token", "value": "tok123456"},
            ],
        },
        "response": {
            "status": 200,
            "content": {"mimeType": "application/json", "encoding": "base64", "text": wrapped},
        },
    }]}}))
    adapter = compile_har(har, name="har-demo")["har.example.test"]
    assert adapter["site"] == "har-demo"
    assert adapter["actions"]["search"]["request"]["auth"] == {
        "kind": "cookie_to_header",
        "bindings": [{"header": "x-csrf-token", "cookie": "csrf"}],
    }
    assert headlessify.audit_adapter_for_secrets(adapter) == []


def test_compile_edge_cases_and_coerce_args():
    compiled = compile_samples([
        _sample(
            "https://api.example.test/v1/feed?after=c0",
            response={"@meta": {"v": 1}, "paging": {"nextCursor": "c1"}, "items": [{"id": 1}]},
        ),
        {
            "url": "https://api.example.test/v1/telemetry",
            "method": "POST",
            "status": 200,
            "mime_type": "application/json",
            "resource_type": "fetch",
            "request_body": [{"event": "click"}],
            "response_json": {"ok": True},
        },
        _sample(
            "https://api.example.test/graphql",
            method="POST",
            body={"operationName": "RemovePost", "variables": {"id": 42}},
            response={"data": {"removed": True}},
        ),
    ])["api.example.test"]
    assert "feed" in compiled["actions"]
    assert "post_telemetry" not in compiled["actions"]
    assert compiled["actions"]["feed"]["pagination"]["next"] == "paging.nextCursor"
    assert compiled["actions"]["gql_removepost"]["side_effect"] == "write"

    act = {"args": {"limit": {"type": "int", "required": False}, "after": {"type": "string", "required": False}, "score": {"type": "float", "required": False}}}
    assert coerce_args(act, {"limit": "10", "after": None}) == {"limit": 10, "after": None}
    with pytest.raises(ValueError, match="Expected int for limit"):
        coerce_args(act, {"limit": True})
    with pytest.raises(ValueError, match="Expected float for score"):
        coerce_args(act, {"score": False})
    with pytest.raises(ValueError, match="Unknown site argument: bogus"):
        coerce_args(act, {"bogus": 1})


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


def test_probe_accepts_full_post_action_spec_and_audits_headers():
    spec = {
        "domain": "example.test",
        "action": "search",
        "save": False,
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
    bad_spec = {
        **spec,
        "actionSpec": {
            **spec["actionSpec"],
            "request": {**spec["actionSpec"]["request"], "headers": {"Authorization": "Bearer secret-token-123456"}},
        },
    }
    with pytest.raises(ValueError, match="secret audit"):
        probe_site(bad_spec, lambda u, o: {}, lambda d, u, o: {})


def test_heal_site_l1_l2_l3_and_write_guard(tmp_path: Path):
    adapter = {"domain": "heal.example.test", "actions": {
        "read": {"side_effect": "read", "tier": "http", "request": {"method": "GET", "url": "https://heal.example.test/items"}},
        "write": {"side_effect": "write", "tier": "http", "request": {"method": "POST", "url": "https://heal.example.test/items"}},
    }}
    path = headlessify.save_adapter(adapter, sites_dir=tmp_path, merge=False)
    before = path.read_bytes()

    # Explicit unknown or write action fails cleanly without modifying the adapter.
    missing = heal_site("heal.example.test", "nope", sites_dir=tmp_path)
    assert not missing["ok"] and "Unknown action" in missing["error"]
    write_err = heal_site("heal.example.test", "write", sites_dir=tmp_path)
    assert not write_err["ok"] and "non-read" in write_err["error"]

    # Unhealed drift preserves prior adapter byte-for-byte with diagnostics.
    drift = heal_site("heal.example.test", "read", sites_dir=tmp_path, probe=lambda n, s: {"ok": False, "drift_detected": True})
    assert not drift["ok"]
    assert path.read_bytes() == before
    assert drift["diagnostics"]["read"]["prior_preserved"] is True
    assert "reprobe_command" in drift["diagnostics"]["read"]
    assert "contract_diff" in drift["diagnostics"]["read"]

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
    multi_rows, multi_trunc = cap_site_output([{"id": i, "title": "x" * 100} for i in range(20)], 1024)
    assert multi_trunc and multi_rows and len(json.dumps(multi_rows, ensure_ascii=False)) <= 1024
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
        "{bad json\n",
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "site_list", "arguments": {}}}) + "\n",
        json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "site_call", "arguments": {"site": "blocked.test", "action": "feed"}}}) + "\n",
        "",
    ])
    out: list[str] = []
    site_mcp.serve(read_line=lambda: next(lines, ""), write_line=out.append, sites=["mcp.example.test"])
    replies = [json.loads(item) for item in out]
    assert replies[0]["error"]["code"] == -32700
    assert replies[1]["result"]["serverInfo"]["name"] == "fmu-site"
    assert replies[2]["result"] == {}
    assert [t["name"] for t in replies[3]["result"]["tools"]] == [
        "site_list", "site_call", "site_result", "site_program", "site_batch"
    ]
    listed = replies[4]["result"]["structuredContent"]
    assert any(r["domain"] == "mcp.example.test" for r in listed)
    assert all("_path" not in r for r in listed)
    assert replies[5]["result"]["isError"] is True
    assert "not enabled" in replies[5]["result"]["structuredContent"]["error"]


def test_site_mcp_auto_action_routes_mv3_through_daemon(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("FMU_HOME", raising=False)
    monkeypatch.delenv("FMU_SITES_DIR", raising=False)
    adapter = {
        "site": "mv3-demo",
        "domain": "mv3.example.test",
        "actions": {
            "feed": {
                "side_effect": "read", "tier": "mv3_fetch", "verified": True,
                "request": {"method": "GET", "url": "https://mv3.example.test/feed", "auth": {"kind": "chrome_session"}},
            }
        },
    }
    monkeypatch.setattr(headlessify, "load_adapter", lambda site, **kw: adapter if site == "mv3-demo" else None)
    monkeypatch.setattr(cli, "can_connect_runtime_daemon", lambda: False)
    seen: list[dict] = []

    def fake_exec(req, entry):
        seen.append(req)
        return json.dumps({"ok": True, "site": "mv3-demo", "action": "feed", "tier": "mv3_fetch", "data": []})

    monkeypatch.setattr(cli, "execute_via_daemon", fake_exec)
    res = site_mcp.site_call("mv3-demo", "")
    assert res["ok"] is True
    assert seen and seen[0]["runSite"]["site"] == "mv3-demo"


def test_cli_heal_and_kv_flag_parsing(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    seen: list[tuple] = []
    from fmu import site_compiler

    def fake_heal(site, action=None, **kw):
        seen.append((site, action, kw.get("args"), kw.get("force")))
        return {"ok": True, "domain": site, "healed": {}, "failed": {}}

    monkeypatch.setattr(site_compiler, "heal_site", fake_heal)
    rc = cli._run_site_cli(["heal", "demo.test", "--arg", "q", "hello", "--force", "--json"])
    assert rc == 0 and seen[-1] == ("demo.test", None, {"q": "hello"}, True)
    rc = cli._run_site_cli(["heal", "demo.test", "--q", "world", "feed"])
    assert rc == 0 and seen[-1] == ("demo.test", "feed", {"q": "world"}, False)

    args, opts = cli._parse_kv_flags(["--pages=3", "--max-chars=4096", "--arg", "tag", "news"])
    assert opts["pages"] == 3 and opts["max_chars"] == 4096 and args == {"tag": "news"}
    for bad in (["--pages"], ["--pages", "abc"], ["--arg", "onlykey"], ["--max-chars"]):
        with pytest.raises(ValueError):
            cli._parse_kv_flags(bad)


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
