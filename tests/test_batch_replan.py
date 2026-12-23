# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

_BENCH_DIR = str(Path(__file__).resolve().parents[1] / "benchmarks")
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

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


def test_browser_probes_propagate_programming_errors(web, monkeypatch):
    page_stub = Mock()
    page_stub.is_closed.side_effect = TypeError("navigation bug")
    with pytest.raises(TypeError, match="navigation bug"):
        web._settle_playwright_navigation(SimpleNamespace(is_extension=False, _raw_page=page_stub), "", "t1")

    page(web, "<canvas></canvas>")
    monkeypatch.setattr("fmu.browser_engine.evaluate_page", Mock(side_effect=TypeError("canvas bug")))
    with pytest.raises(TypeError, match="canvas bug"):
        batch(web, [], ocr=True)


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


@pytest.mark.parametrize("case", ["modal", "modalInside", "modalOff", "modalDialog", "modalAttached", "restart", "verifyOnce", "verifyPixels", "settleValueBearer"])
def test_native_sheet_and_verification(native_fixture, case):
    subprocess.run([native_fixture, case], check=True, timeout=10)


def test_concurrent_hud_and_status_stress(tmp_path):
    import concurrent.futures
    import os
    import struct
    import sys
    import tempfile
    import time
    import zlib
    from pathlib import Path

    if sys.platform != "darwin":
        pytest.skip("macOS fmu-ax HUD test")
    ax_bin = Path(__file__).parents[1] / "bin" / "fmu-ax"
    if not ax_bin.is_file():
        pytest.skip("bin/fmu-ax not built")
    from guard import BackgroundIntrusionGuard

    raw = b"".join(b"\x00" + b"\x40\x80\xc0\xff" * 160 for _ in range(100))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 160, 100, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    with tempfile.TemporaryDirectory(prefix="fmu-hud-", dir="/tmp") as sock_dir:
        png_path = Path(sock_dir) / "preview.png"
        png_path.write_bytes(png)
        snap_dir = Path(sock_dir) / "snaps"
        sock_path = Path(sock_dir) / "ax.sock"
        env = {
            **os.environ,
            "FMU_AX_SOCK": str(sock_path),
            "FMU_STOP_FILE": str(Path(sock_dir) / "stop.json"),
            "FMU_PREFS": str(Path(sock_dir) / "prefs.json"),
            "FMU_HUD": "1",
            "FMU_MENUBAR": "1",
            "FMU_PREVIEW": "1",
        }
        proc = subprocess.Popen([str(ax_bin), "--daemon", str(sock_path)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for _ in range(100):
                if sock_path.exists():
                    break
                time.sleep(0.05)
            assert sock_path.exists(), "fmu-ax daemon socket did not appear"

            def rpc(obj):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(5.0)
                    s.connect(str(sock_path))
                    s.sendall(json.dumps(obj).encode() + b"\n")
                    try:
                        s.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    out = b""
                    while True:
                        d = s.recv(4096)
                        if not d:
                            break
                        out += d
                    return out.decode("utf-8", "replace")

            assert "# fmu-menubar" in rpc({"liveView": True})
            errors = []
            with BackgroundIntrusionGuard(hz=50, cursor_tolerance_px=0.0) as guard:
                def worker(wid):
                    for i in range(12):
                        if proc.poll() is not None:
                            errors.append(f"daemon exited rc={proc.returncode}")
                            return
                        try:
                            mod = (wid + i) % 6
                            if mod == 0:
                                res = rpc({"statusUpdate": {"state": "working", "surface": "web", "target": f"Page{i}", "op": "click", "previewPath": str(png_path), "winW": 800, "winH": 600, "cursorX": 100 + i, "cursorY": 120, "cursorLabel": "Save", "isHeadless": True}})
                            elif mod == 1:
                                res = rpc({"statusUpdate": {"state": "frame", "surface": "web", "target": f"Page{i}", "op": "type", "previewPath": str(png_path), "winW": 800, "winH": 600, "cursorX": 140, "cursorY": 160, "cursorLabel": "Input", "isHeadless": True}})
                            elif mod == 2:
                                res = rpc({"statusUpdate": {"state": "done", "surface": "web", "target": f"Page{i}", "op": "click", "previewPath": str(png_path), "winW": 800, "winH": 600, "isHeadless": True}})
                            elif mod == 3:
                                res = rpc({"statusBar": True})
                            elif mod == 4:
                                res = rpc({"highlightWindow": True})
                            else:
                                res = rpc({"dumpUiSnapshots": str(snap_dir)})
                            if not res.startswith("# fmu-"):
                                errors.append(f"unexpected response: {res[:120]}")
                        except Exception as exc:
                            errors.append(repr(exc))
                            return

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                    for fut in [ex.submit(worker, w) for w in range(8)]:
                        fut.result()
            report = guard.stop()
            assert proc.poll() is None, f"fmu-ax aborted rc={proc.returncode}"
            assert not errors, errors[:5]
            if report.focus_monitored:
                assert report.focus_changes == 0, report
                assert report.cursor_moved_px == 0.0, report
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=5)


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


def test_mv3_form_batch_rechecks_document_after_history_update():
    result = run_bg_json(r"""
const origin = "https://fixture.test";
let doc = "original", nextDoc = doc, onUpdate;
const tab = {id:7, status:"complete", active:true, url:origin + "/checkout?step=2#city"};
globalThis.chrome = {
  tabs: { onRemoved: {addListener() {}}, onUpdated: {addListener(fn) {onUpdate = fn;}}, get: async () => tab },
  scripting: { executeScript: async () => [{frameId:0, documentId:doc, result:origin}] },
  alarms: { create() {}, onAlarm: {addListener() {}} },
  debugger: {
    async attach() {},
    async sendCommand(_target, method, params) {
      if (method !== "Runtime.evaluate" || !params.expression.includes("window.__fmu.executeBatch(")) {
        return {result:{value:true}};
      }
      doc = nextDoc;
      onUpdate(tab.id, {url:tab.url}, tab);
      return {result:{value:{ok:true}}};
    }
  }
};
""", r"""
const run = () => handleRpc({id:1, method:"executeBatch", params:{
  tabId:7, skipPreview:true, guardedSteps:[{op:"fill", selector:"#city", value:"Boston"}],
  formTarget:{tabId:7, origin, document:"token", documentId:"original", url:origin + "/checkout?step=1"}
}});
const same = await run();
nextDoc = "replacement";
const changed = await run();
const stale = await run();
return {same, changed, stale};
""")
    assert result["same"]["result"]["guarded"] is True
    assert "changed during execution" in result["changed"]["error"]
    assert "document changed" in result["stale"]["error"]


def test_returned_dialog_controls(web):
    page(web, """<button id="outside" onclick="window.hits++">Outside</button><dialog><button>Dismiss</button></dialog>""")
    out = batch(web, [{"eval": "document.querySelector('dialog').show()"}, {"click": "#outside"}])
    uid = re.search(r'\+ (@u\d+) button "Dismiss"', out)[1]
    assert "replan_needed" not in batch(web, [{"click": uid}])
    assert hits(web) == 0


def test_unexpected_route_change(web):
    from test_app_server import BenchWebServer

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
    from test_app_server import BenchWebServer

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
    from test_app_server import BenchWebServer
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
