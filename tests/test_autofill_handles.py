# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Site-bound delivery through the local Unix socket and the MV3 document boundary."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import secrets
import socketserver
import subprocess
import sys
from threading import RLock, Thread
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fmu import autofill_broker, telemetry
from fmu.cua_runtime import FasterMacUseRuntime, TabHandle
from fmu.ext_bridge import _ExtensionPageAdapter
from fmu.replay import record_trace_step

ORIGIN = "http://127.0.0.1:8971"


@pytest.fixture
def broker(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.attempts += 1
            ok = (self.path == "/v1/redeem-local" and req["target_origin"] == req["document_origin"]
                  == ORIGIN and req["handle"] == state.envelope["handle"] and not state.spent)
            state.spent |= ok
            # Even a malformed/error response mentioning a value must not escape.
            body = json.dumps(state.values).encode()
            self.send_response(200 if ok else 403)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    state = SimpleNamespace(
        attempts=0, spent=False, values={"username": secrets.token_hex(12), "password": secrets.token_hex(23)},
        envelope={"handle": "afh_v1_" + secrets.token_hex(32), "fields": ["username", "password"], "expires_in": 60},
    )
    path = Path.home() / "broker.sock"
    monkeypatch.setenv("FMU_AUTOFILL_SOCKET", str(path))
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        path.chmod(0o600)
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()
            path.unlink()


@pytest.fixture
def client(monkeypatch):
    rt = FasterMacUseRuntime()
    rt._is_mcp_stdio = False
    bridge = rt.browser._ext_bridge
    page = _ExtensionPageAdapter(bridge, 10, initial_url=ORIGIN, profile_id="p")
    tab = TabHandle(rt, "t1", chrome_tab_id=10, defer_init=True)
    tab.initial_state = ""
    rt.cua.handles["t1"] = tab
    rt.browser._tabs["t1"] = SimpleNamespace(tab_id="t1", _raw_page=page, _exec_lock=RLock(), is_extension=True)
    state = SimpleNamespace(
        page=page, tab=tab, rt=rt, writes=0, origin=ORIGIN, document="first", reject=False,
        plan={"target_origin": ORIGIN, "chromeTabId": 10, "documentToken": "first", "formDocument": "first",
              "documentId": "doc", "formFields": {f"@u{i}": str(i) for i in range(6)},
              "fields": [{"uid": "@u1", "type": "email"}, {"uid": "@u2", "type": "password"}]},
    )

    def rpc(method, params, **kw):
        assert method == "autofill" and params["profile"] == "p"
        assert "handle" not in params
        if state.reject or state.document != params["token"]:
            return None
        if "values" in params:
            assert kw["client_id"] == "original" and params["documentId"] == "doc"
            if state.fail_write:
                raise RuntimeError(str(params["values"]))
            assert params["values"] == list(state.expected.values())
            state.writes += 1
        return dict(tabId=10, origin=state.origin, documentId="doc", clientId="original", filled="values" in params)

    state.fail_write = False
    monkeypatch.setattr(bridge, "is_connected", lambda: True)
    monkeypatch.setattr(bridge, "call_rpc", rpc)
    try:
        yield state
    finally:
        rt.browser._tabs.clear()
        rt.shutdown()


@pytest.mark.parametrize("fault", ["tab", "origin", "closed", "navigated", "reloaded", "replaced", "missing", "options",
                                  "documentId", "documentToken", "missingId"])
def test_invalid_target_never_consumes(broker, client, fault):
    options = {}
    if fault == "tab":
        client.plan["chromeTabId"] = 11
    if fault == "origin":
        client.plan["target_origin"] = ORIGIN + ".other"
    if fault == "closed":
        client.page._closed = True
    if fault == "navigated":
        client.origin = "http://localhost:8971"
    if fault == "reloaded":
        client.document = "second"
    if fault == "replaced":
        client.page.chrome_tab_id = 11
    if fault == "missing":
        client.reject = True
    if fault in ("documentId", "documentToken"):
        client.plan[fault] = "stale"
    if fault == "missingId":
        del client.plan["documentId"]
    if fault == "options":
        options["chromeTabId"] = 12
    with pytest.raises((ValueError, RuntimeError)):
        client.tab.applyAutofill(client.plan, broker.envelope, **options)
    assert broker.attempts == client.writes == 0


def test_login_receipt_replay_and_trace(broker, client, tmp_path, capsys):
    client.expected = broker.values
    code = f'cua.getTab("t1").applyAutofill({json.dumps(client.plan)}, {json.dumps(broker.envelope)}).diff()'
    out = client.rt.execute({"code": code})
    assert "[redacted]" in out
    assert client.writes == broker.attempts == 1
    with pytest.raises(RuntimeError, match="expired") as exc:
        client.tab.applyAutofill(client.plan, broker.envelope)
    assert client.writes == 1 and broker.attempts == 2
    assert not client.tab.has_pending()
    record_trace_step(tmp_path / "trace", {"code": code}, out, 1)
    captured = capsys.readouterr()
    observed = out + str(exc.value) + captured.out + captured.err + (tmp_path / "trace").read_text()
    assert not any(v in observed for v in [*broker.values.values(), broker.envelope["handle"]])


@pytest.mark.parametrize("fault", ["expired", "permissions", "peer", "write"])
def test_failure_paths_do_not_echo(broker, client, monkeypatch, fault):
    if fault == "expired":
        broker.spent = True
    if fault == "permissions":
        Path(os.environ["FMU_AUTOFILL_SOCKET"]).chmod(0o660)
    if fault == "peer":
        monkeypatch.setattr(autofill_broker, "_peer_uid", lambda _: os.geteuid() + 1)
    if fault == "write":
        client.fail_write = True
    with pytest.raises(RuntimeError) as exc:
        client.tab.applyAutofill(client.plan, broker.envelope)
    assert broker.attempts == int(fault in {"expired", "write"})
    assert client.writes == 0
    assert not any(v in str(exc.value) for v in [*broker.values.values(), broker.envelope["handle"]])


def test_split_code(broker, client):
    broker.values = {"code": "123456"}
    broker.envelope["fields"] = ["code"]
    client.expected = dict(enumerate(broker.values["code"]))
    client.plan["fields"] = [{"uid": f"@u{i}", "maxlength": 1, "type": "tel"} for i in range(6)]
    assert "[redacted]" in client.tab.applyAutofill(client.plan, otpCode=broker.envelope).diff()
    assert client.writes == broker.attempts == 1


def test_mv3_document_pinning_and_no_retarget():
    script = r"""
import {handleAutofill, prepareAutofill} from "./extension/lib/autofill.js";
import assert from "node:assert/strict";
const origin = "http://127.0.0.1:8971";
globalThis.self = globalThis.top = globalThis.window = globalThis;
globalThis.document = {};
globalThis.location = {origin};
globalThis.origin = origin;
let preparedCalls = 0, badPlan = null;
globalThis.__fmu = {
  fieldIdentity: () => "field",
  prepareAutofill: ({selector, chromeTabId, documentId}) => {
    preparedCalls++;
    const hit = preparedCalls > 1;
    return badPlan || {
      url: origin + "/login", chromeTabId, documentId, formDocument: "current", documentToken: "current",
      formFingerprint: "0123456789abcdef", cacheHit: hit, structureUnchanged: hit,
      fields: [], formFields: {}, payment_iframes: [], submit_controls: [], selector
    };
  }
};
globalThis.getComputedStyle = () => ({visibility:"visible",opacity:"1"});
let writes = 0, tab = {id: 10, url: origin+"/login"}, doc = "original";
globalThis.HTMLInputElement = class {
  type = "password"; autocomplete="current-password"; isConnected=true; ownerDocument=document;
  matches(){return false} getClientRects(){return [{}]} getAttribute(){return null} dispatchEvent(){}
  set value(v){this.v=v;writes++} get value(){return this.v}
};
const input = new HTMLInputElement();
globalThis.__fmuStore={waitDocument:"current",uidToRef:new Map([["@u1",new WeakRef(input)]])};
globalThis.chrome={tabs:{get: async()=>tab}, scripting:{executeScript:async ({target,func,args})=>{
  assert.equal(target.tabId,10);
  if(target.documentIds && target.documentIds[0]!==doc) throw Error("gone");
  return [{frameId:0,documentId:doc,result:func(...(args||[]))}];
}}};
const prep1 = await prepareAutofill(10, origin + "/login", "");
assert.equal(prep1.rawEvalValues[0].documentId, doc);
assert.equal(prep1.rawEvalValues[0].cacheHit, false);
assert.equal(prep1.rawEvalValues[0].formFingerprint, "0123456789abcdef");
const prep2 = await prepareAutofill(10, origin + "/login", "");
assert.equal(prep2.rawEvalValues[0].cacheHit, true);
assert.equal(prep2.rawEvalValues[0].structureUnchanged, true);
for (const bad of [
  {url: "http://localhost:8971/login", chromeTabId: 10, documentId: doc},
  {url: origin + "/login", chromeTabId: 11, documentId: doc},
  {url: origin + "/login", chromeTabId: 10, documentId: "stale"},
]) {
  badPlan = bad;
  await assert.rejects(() => prepareAutofill(10, origin + "/login", ""), /mismatch/);
}
badPlan = null;
await assert.rejects(() => prepareAutofill(10, "http://localhost:8971/login", ""), /mismatch/);
const p={origin,tabId:10,token:"current",documentId:doc,targets:[{uid:"@u1",field:"password",formField:"field"}]};
const check=await handleAutofill(p);
assert.equal(check.documentId,doc);
assert.equal(await handleAutofill({...p,documentId:"stale"}),null);
assert.equal(await handleAutofill({...p,targets:[{...p.targets[0],formField:"old"}]}),null);
const q={...p,documentId:doc,values:[crypto.randomUUID()]};
for(const bad of [{id:11},{pendingUrl:origin+"/next"},{url:origin+".other"},{discarded:true}]) {
  const orig=tab; tab={...tab,...bad}; assert.equal(await handleAutofill(p),null); tab=orig;
}
globalThis.origin="null"; assert.equal(await handleAutofill(p),null); globalThis.origin=origin;
assert.equal(await handleAutofill({...p,token:"old"}),null);
doc="replacement";assert.equal(await handleAutofill(q),null);doc="original";
input.type="submit";assert.equal(await handleAutofill(q),null);input.type="password";
assert.equal(writes,0);
const result=await handleAutofill(q);
assert.equal(result.filled,true);assert.equal(writes,1);
assert.equal(input.value,q.values[0]);assert(__fmuStore.autofilled.has(input));
assert(!JSON.stringify(result).includes(input.value));
"""
    subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, check=True, capture_output=True)


def test_native_agent_autofill_broker(client, monkeypatch):
    """Run with FMU_TEST_BROKER pointing at a disposable Agent Autofill Rust build."""
    import time

    binary = os.getenv("FMU_TEST_BROKER")
    if not binary:
        pytest.skip("Set FMU_TEST_BROKER to a test build of agent-autofill-rs")
    af = pytest.importorskip("agent_autofill.service")
    store = pytest.importorskip("agent_autofill.storage")
    handles = pytest.importorskip("agent_autofill.handles")
    home = Path.home()  # isolated by _test_env
    path = home / ".local/state/agent-autofill/broker.sock"
    monkeypatch.setenv("FMU_AUTOFILL_SOCKET", str(path))
    proc = subprocess.Popen([binary, "daemon", "run"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for _ in range(200):
            if path.is_socket() or proc.poll() is not None:
                break
            time.sleep(0.02)
        assert proc.poll() is None and path.is_socket()
        broker = af.Broker(store.Store(":memory:", key=secrets.token_bytes(32)))
        broker.handles = handles.Handles(shared=True)
        broker.create_agent("service:fixture")
        broker.enable_trusted_local("service:fixture")
        client.expected = {"username": secrets.token_hex(14), "password": secrets.token_hex(20)}
        broker.put_credential("demo", "Test", ORIGIN, **client.expected)
        issued = broker.request_credential("service:fixture", "fmu", "demo", target_origin=ORIGIN, purpose="login")
        with pytest.raises(RuntimeError):
            autofill_broker.redeem(issued["handle"], ORIGIN + "0", ORIGIN + "0")
        output = client.tab.applyAutofill(client.plan, issued).diff()
        with pytest.raises(RuntimeError, match="already used"):
            client.tab.applyAutofill(client.plan, issued)
        assert client.writes == 1
        telemetry.flush_telemetry()
    finally:
        proc.terminate()
        streams = proc.communicate(timeout=4)
    observed = output.encode() + b"".join(streams)
    assert not any(v.encode() in observed for v in [*client.expected.values(), issued["handle"]])
