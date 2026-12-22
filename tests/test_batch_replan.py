# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import json
import re
import socket
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from _bg_harness import run_bg_json
from fmu import mac_engine
from fmu.browser_engine import BrowserEngine
from fmu.cua_runtime import AppHandle, TabHandle
from fmu.request import validate_execution
from fmu.telemetry import format_perf_report, summarize_perf_events
from test_native_reliability import native_fixture  # noqa: F401


@pytest.fixture(scope="module")
def web():
    engine = BrowserEngine()
    try:
        yield engine
    finally:
        engine.shutdown()


def batch(web, steps, **options):
    return web.execute_batch({"mode": "headless", "session": "replan", "steps": steps, **options})


def page(web, html):
    batch(web, [{"op": "eval", "code": f"document.body.innerHTML={json.dumps(html)}; window.hits=0"}],
          url="about:blank", abortOnModal=False)


def hits(web):
    return web.evaluate_value("window.hits", session="replan", mode="headless")


def test_inline_verification_skips_snapshot_settle(web, monkeypatch):
    page(web, """<button onclick="this.innerText='Saved'">Save</button>""")
    events = []
    monkeypatch.setattr("fmu.browser_engine.record_perf_event", events.append)
    out = batch(web, [{"click": "Save"}], observe="verify",
                expect=dict(text="Saved", urlContains="blank", selector="button", js="document.body.innerText.includes('Saved')"))
    assert re.fullmatch(r"# verified ok=true matched=text\+urlContains\+selector\+js ms=\d+", out), out
    assert (len(out)+3)//4 < 25
    event = events[-1]
    assert event["expect_verified"] == 1 and not event["replan_aborts"]
    assert event["timings_ms"]["in_page_settle"] == 0
    assert event["timings_ms"]["in_page_snap"] == 0
    header = batch(web, [{"op": "wait", "ms": 1}], observe="header")
    assert header.startswith("# web") and "\n" not in header


@pytest.mark.parametrize("tag", ['dialog open', 'div role="alertdialog"', 'div aria-modal="true"'])
@pytest.mark.parametrize("abort", [True, False])
def test_unexpected_modal(web, tag, abort, monkeypatch):
    page(web, f"""<button id="outside" onclick="window.hits++">Outside</button>
        <button id="trigger" onclick="document.querySelector('#box').style.display='block'">Trigger</button>
        <{tag} id="box" style="display:none" aria-label="Expired"><button>Retry</button></{tag.split()[0]}>""")
    events = []
    monkeypatch.setattr("fmu.browser_engine.record_perf_event", events.append)
    out = batch(web, [{"wait": 1}, {"click": "#trigger"}, {"click": "#outside"}, {"wait": 1}, {"wait": 1}],
                **({} if abort else {"abortOnModal": False}))
    if abort:
        assert '# replan_needed at_step=3/5 completed=2 reason="unexpected_modal"' in out, out
        assert "+ @u" in out and "Retry" in out and events[-1]["replan_aborts"] == 1
    else:
        assert "# replan_needed" not in out, out
    assert hits(web) == int(not abort)


def test_modal_step_target_and_existing_dialog(web):
    page(web, """<button id="outside" onclick="window.hits++">Outside</button>
        <dialog><button id="inside" onclick="window.hits++">Inside</button></dialog>""")
    out = batch(web, [{"eval": "document.querySelector('dialog').show()"}, {"click": "#inside"}])
    assert "# replan_needed" not in out and hits(web) == 1, out
    out = batch(web, [{"wait": 1}, {"click": "#outside"}])
    assert "# replan_needed" not in out and hits(web) == 2, out


def test_expect_mismatch_halts_before_suffix_and_close(web):
    page(web, """<button onclick="window.hits++">Outside</button>""")
    out = batch(web, [{"op": "wait", "ms": 1, "expect": {"text": "Absent", "timeoutMs": 10}},
                      {"click": "Outside"}, {"op": "close"}], observe="verify")
    assert "# verified ok=false missing=text" in out and "expect mismatch" in out, out
    assert "Outside" in out and hits(web) == 0


def test_modal_across_wait_and_step_expect(web):
    page(web, """<button onclick="window.hits++">Outside</button><dialog>Surprise</dialog>""")
    out = batch(web, [{"op": "eval", "code": "document.querySelector('dialog').show()",
                       "expect": {"selector": "dialog"}}, {"wait": 80}, {"click": "Outside"}])
    assert "reason=\"unexpected_modal\"" in out and hits(web) == 0, out


@pytest.mark.parametrize("case", ["modal", "modalInside", "modalOff", "modalDialog", "modalAttached", "restart", "verifyOnce", "verifyPixels"])
def test_native_sheet_and_verification(native_fixture, case):
    subprocess.run([native_fixture, case], check=True, timeout=10)


def test_mv3_preserves_watcher_when_a_trusted_click_returns_to_host():
    result = run_bg_json(r"""
const slices = [];
let clicks = 0;
globalThis.chrome = {
  tabs: { onRemoved: { addListener() {} }, get: async id => ({ id, status: "complete", active: true, url: "https://fixture.test" }) },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  debugger: {
    async attach() {},
    async sendCommand(_target, method, params) {
      if (method === "Input.dispatchMouseEvent" && params.type === "mouseReleased") clicks++;
      const prefix = "window.__fmu.executeBatch(";
      if (method !== "Runtime.evaluate" || !params.expression.startsWith(prefix)) return { result: { value: true } };
      const req = JSON.parse(params.expression.slice(prefix.length, -1));
      slices.push([req.batchId, req.totalSteps, req.stepOffset, req.abortOnModal]);
      const value = slices.length === 1 ? { cdpClick: {x:10, y:10}, nextStepIndex: 2 }
        : { needs_replan: {reason:"unexpected_modal", at_step:3, completed:2, total:5} };
      return {result: {value}};
    }
  }
};
""", r"""
const out = await handleRpc({ id:1, method:"executeBatch", params:{
  tabId:7, runtimeJs:"true", runtimeVersion:"fixture", batchId:"probe", totalSteps:5,
  abortOnModal:true, skipPreview:true, steps:Array(5).fill({op:"click", target:"outside"})
}});
return {slices, clicks, out};
""")
    assert result["slices"] == [["probe", 5, i, True] for i in (0, 2)], result
    assert result["clicks"] == 1 and result["out"]["result"]["needs_replan"]["at_step"] == 3


def test_returned_dialog_controls(web):
    page(web, """<button id="outside" onclick="window.hits++">Outside</button><dialog><button>Dismiss</button></dialog>""")
    out = batch(web, [{"eval": "document.querySelector('dialog').show()"}, {"click": "#outside"}])
    uid = re.search(r'\+ (@u\d+) button "Dismiss"', out)[1]
    assert "replan_needed" not in batch(web, [{"click": uid}])
    assert hits(web) == 0


def test_unexpected_route_change(web):
    from benchmarks.test_app_server import BenchWebServer

    server = BenchWebServer().start()
    try:
        out = batch(web, [{"eval": "history.pushState(null, '', '/unplanned')"},
                          {"eval": "window.unplanned = 1"}], url=server.base_url + "/orders")
        assert 'at_step=2/2 completed=1 reason="unexpected_navigation"' in out
        assert not web.evaluate_value("!!window.unplanned", session="replan", mode="headless")
    finally:
        server.stop()


def test_strict_csp_checks_between_deferred_evals(web):
    page(web, "<dialog><button>Dismiss</button></dialog>")
    web.evaluate_value("window.__fmuStore.strictCsp = true", session="replan", mode="headless")
    out = batch(web, [{"eval": "document.querySelector('dialog').show()"}, {"eval": "window.hits++"}])
    assert "at_step=2/2 completed=1" in out and hits(web) == 0, out
    receipt = batch(web, [], expect={"js": "window.hits === 0", "timeoutMs": 50}, observe="verify")
    assert receipt.startswith("# verified ok=true matched=js"), receipt


def test_expect_handles():
    rt = SimpleNamespace(mac=Mock(), browser=Mock())
    AppHandle(rt, "Demo", defer_init=True).click("Go").expect(axLabel="Ready").flush()
    req = rt.mac.execute.call_args.args[0]
    assert req["expect"] == {"axLabel": "Ready"} and req["observe"] == "verify"
    TabHandle(rt, "t", defer_init=True).click("Go").expect({"text": "Here"}).flush(abortOnModal=False)
    req = rt.browser.execute_batch.call_args.args[0]
    assert req["expect"] == {"text": "Here"} and req["observe"] == "verify" and not req["abortOnModal"]


@pytest.mark.parametrize("req", [{"abortOnModal": 0}, {"observe": "unknown"},
                                 {"expect": {}}, {"expect": {"axLabel": "Wrong surface"}},
                                 {"steps": [{"expect": {"js": "true", "timeoutMs": -1}}]}])
def test_invalid_options(req):
    with pytest.raises(ValueError):
        validate_execution(req, native=False)


@pytest.mark.parametrize("response,expected", [
    ('# app="Example" ms=15\n# verified ok=true matched=axLabel ms=2', (0, 1, 3)),
    ('# replan_needed at_step=3/3 completed=2 reason="unexpected_modal" ms=0.2', (1, 0, 2)),
])
def test_native_execution_telemetry(monkeypatch, response, expected):
    engine = mac_engine.MacNativeEngine()
    sock, log = Mock(), Mock()
    monkeypatch.setattr(engine, "ensure_daemon", lambda: False)
    monkeypatch.setattr(socket, "socket", lambda *args: sock)
    monkeypatch.setattr(mac_engine, "record_perf_event", log)
    sock.recv.side_effect = [response.encode(), b""]
    engine.execute({"app": "Example", "steps": [{"click": "Outside"}] * 3,
                    "observe": "header", "expect": {"axLabel": "Saved"}})
    event = log.call_args.args[0]
    assert (event["replan_aborts"], event["expect_verified"], event["step_count"]) == expected


def test_report_counts_replans_and_explicit_checks():
    events = [dict(surface="web", timings_ms={"total": t}, replan_aborts=int(t == 1),
                   expect_verified=int(t == 2)) for t in [1, 2, 7]]
    summary = summarize_perf_events(events)
    assert summary["expect_verified"] == summary["replan_aborts"] == 1
    assert "Replans 1 · Verified 1" in format_perf_report(summary)


def test_normal_batch_reads_once_and_reports_actual_diff(web, monkeypatch):
    page(web, """<button onclick="this.innerText='Saved'">Save</button>""")
    events = []
    monkeypatch.setattr("fmu.browser_engine.record_perf_event", events.append)
    out = batch(web, [{"click": "Save"}], observe="diff")
    assert "Saved" in out and "# verified" not in out, out
    assert len(events) == 1 and events[0]["expect_verified"] == 0


def test_expect_only_waits_for_requested_condition(web):
    page(web, "<output>Pending</output>")
    out = batch(web, [{"eval": "setTimeout(() => document.querySelector('output').innerText='Done', 40)"}],
                expect={"text": "Done", "timeoutMs": 1000}, observe="verify")
    assert out.startswith("# verified ok=true matched=text"), out


def test_virtual_macro_snapshot_includes_next_frame(web):
    page(web, """<button onclick="requestAnimationFrame(() => this.textContent='Saved')">Save</button>""")
    result = web.evaluate_value("""async () => {
        const raf = window.requestAnimationFrame;
        window.requestAnimationFrame = cb => setTimeout(cb, 25);
        try {
            const result = await window.__fmu.executeBatch({
                virtualTools: [{name: 'save', steps: [{click: 'Save'}]}],
                steps: [{op:'callTool', tool:'save'}], diff: false
            });
            return result.lines;
        } finally { window.requestAnimationFrame = raf; }
    }""", session="replan", mode="headless")
    assert "Saved" in str(result)


def test_cross_origin_click_transfers_focus_before_keyboard_suffix(web):
    from benchmarks.test_app_server import BenchWebServer

    server = BenchWebServer().start()
    try:
        batch(web, [], url=server.base_url + "/checkout")
        result = web.evaluate_value("""async () => {
            const frame = '#first-data-payment-field-card';
            const result = await window.__fmu.executeBatch({
                cdpClick: true, steps: [{click:frame}, {press:'Backspace'}]
            });
            return !!result.cdpClick && document.activeElement === document.querySelector(frame);
        }""", session="replan", mode="headless")
        assert result is True
    finally:
        server.stop()


def test_adapter_miss_reused_until_publish(web, monkeypatch, tmp_path):
    from benchmarks.test_app_server import BenchWebServer
    from fmu import headlessify

    monkeypatch.setenv("FMU_SITES_DIR", str(tmp_path))
    lookup = Mock(wraps=headlessify.load_adapter)
    monkeypatch.setattr(headlessify, "load_adapter", lookup)
    server = BenchWebServer().start()
    try:
        batch(web, [], url=server.base_url + "/orders")
        batch(web, [], observe="diff")
        assert lookup.call_count == 1
        host = headlessify.normalize_domain(server.base_url)
        (tmp_path / "fixture.json").write_text(json.dumps(
            {"domain": host, "site": "fixture", "actions": {"get": {"verified": True}}}))
        out = batch(web, [], observe="diff")
        assert 'headless_site="fixture"' in out and lookup.call_count == 2
    finally:
        server.stop()
