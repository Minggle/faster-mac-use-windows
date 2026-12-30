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
            "FMU_PREVIEW_WATCHING_FILE": str(Path(sock_dir) / "watching"),
            "FMU_HUD": "1",
            "FMU_MENUBAR": "1",
            "FMU_PREVIEW": "1",
        }
        ax_stat = ax_bin.stat()
        Path(f"{sock_path}.boot.lock").write_text(f"{ax_stat.st_mtime_ns}:{ax_stat.st_size}", encoding="utf-8")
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


def test_option1_lazy_preview_watching_and_ring_paths(monkeypatch, tmp_path):
    import base64
    import os
    from fmu.browser_cdp import _preview_enabled, _write_web_preview_b64

    prefs_path = tmp_path / "prefs.json"
    watch_path = tmp_path / "watching"
    monkeypatch.setenv("FMU_PREFS", str(prefs_path))
    monkeypatch.setenv("FMU_PREVIEW_WATCHING_FILE", str(watch_path))
    monkeypatch.delenv("FMU_PREVIEW", raising=False)
    monkeypatch.delenv("FMU_MENUBAR", raising=False)

    fake_jpeg = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 96).decode("ascii")
    assert _preview_enabled() is False
    assert _write_web_preview_b64(fake_jpeg) is None

    # Opening popover touches the watching flag -> lazy preview activates immediately
    watch_path.write_text("1\n", encoding="utf-8")
    assert _preview_enabled() is True
    paths = [_write_web_preview_b64(fake_jpeg) for _ in range(10)]
    assert all(p is not None and Path(p).is_file() for p in paths)
    pid = os.getpid()
    assert all(Path(p).name.startswith(f"fmu-preview-web-{pid}-") for p in paths)
    assert len(set(paths[:8])) == 8
    assert paths[8] == paths[0]
    for p in set(paths):
        Path(p).unlink(missing_ok=True)

    # Closing popover removes the watching flag -> preview disables immediately
    watch_path.unlink()
    assert _preview_enabled() is False


def test_option1_multi_session_fifo_popover_and_stop_resume():
    import os
    import struct
    import tempfile
    import time
    import zlib

    if sys.platform != "darwin":
        pytest.skip("macOS fmu-ax test")
    ax_bin = Path(__file__).parents[1] / "bin" / "fmu-ax"
    if not ax_bin.is_file():
        pytest.skip("bin/fmu-ax not built")

    raw = b"".join(b"\x00" + b"\x40\x80\xc0\xff" * 80 for _ in range(60))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 80, 60, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

    with tempfile.TemporaryDirectory(prefix="fmu-opt1-", dir="/tmp") as sock_dir:
        png_path = Path(sock_dir) / "frame.png"
        png_path.write_bytes(png)
        sock_path = Path(sock_dir) / "ax.sock"
        watch_path = Path(sock_dir) / "watching"
        stop_path = Path(sock_dir) / "stop.json"
        prefs_path = Path(sock_dir) / "prefs.json"
        env = {
            **os.environ,
            "FMU_AX_SOCK": str(sock_path),
            "FMU_STOP_FILE": str(stop_path),
            "FMU_PREFS": str(prefs_path),
            "FMU_PREVIEW_WATCHING_FILE": str(watch_path),
            "FMU_HUD": "1",
            "FMU_MENUBAR": "1",
            "FMU_PREVIEW": "1",
        }
        ax_stat = ax_bin.stat()
        Path(f"{sock_path}.boot.lock").write_text(f"{ax_stat.st_mtime_ns}:{ax_stat.st_size}", encoding="utf-8")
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

            # 1. Default-off auto-floating HUD, no OS status item on temp socket, and no watching flag
            st0 = rpc({"statusBar": True})
            assert "visible=false" in st0 and "liveView=false" in st0 and "hud=false" in st0 and "popover=false" in st0, st0
            assert not watch_path.exists()

            # 2. Left-click toggles popover and lazily writes/unlinks watching flag (NEVER pauses/stops)
            st_open = rpc({"clickStatusBar": True})
            assert "popover=true" in st_open and "stopped=false" in st_open, st_open
            assert watch_path.exists()
            st_close = rpc({"clickStatusBar": True})
            assert "popover=false" in st_close and "stopped=false" in st_close, st_close
            assert not watch_path.exists()

            # 2b. 1-click Live Preview disable via menu item & CLI `fmu preview off|on|status`
            outline = rpc({"menuOutline": True})
            assert "[x] Live Preview +icon" in outline, outline
            assert 'performed "Live Preview"' in rpc({"menuAction": "Live Preview"})
            st_prev_off = rpc({"statusBar": True})
            assert "livePreview=false" in st_prev_off and "preview=false" in st_prev_off, st_prev_off
            # Opening popover while preview is disabled must NOT activate watching flag
            st_pop_disabled = rpc({"clickStatusBar": True})
            assert "popover=true" in st_pop_disabled and "preview=false" in st_pop_disabled and "stopped=false" in st_pop_disabled, st_pop_disabled
            assert not watch_path.exists()
            rpc({"clickStatusBar": True})
            # Re-enable via CLI `fmu preview on` and verify `fmu preview off` / `status`
            cli_env = {**env, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
            r_on = subprocess.run([sys.executable, "-m", "fmu.cli", "preview", "on"], env=cli_env, capture_output=True, text=True, check=True)
            assert "livePreview=true" in r_on.stdout, r_on.stdout
            r_off = subprocess.run([sys.executable, "-m", "fmu.cli", "preview", "off"], env=cli_env, capture_output=True, text=True, check=True)
            assert "livePreview=false" in r_off.stdout and "liveView=false" in r_off.stdout, r_off.stdout
            assert not watch_path.exists()
            r_st = subprocess.run([sys.executable, "-m", "fmu.cli", "preview", "status"], env=cli_env, capture_output=True, text=True, check=True)
            assert "livePreview=false" in r_st.stdout and "enabled=false" in r_st.stdout, r_st.stdout
            # Turn back on for multi-session check
            subprocess.run([sys.executable, "-m", "fmu.cli", "preview", "on"], env=cli_env, capture_output=True, text=True, check=True)

            # 3. Persistent keepAlive socket with multi-session strict FIFO ordering
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as ks:
                ks.settimeout(5.0)
                ks.connect(str(sock_path))

                def send_ka(payload):
                    ks.sendall((json.dumps({"statusUpdate": payload, "keepAlive": True}) + "\n").encode("utf-8"))
                    buf = bytearray()
                    while b"\n" not in buf:
                        c = ks.recv(4096)
                        assert c, "keepAlive socket closed unexpectedly"
                        buf.extend(c)
                    return buf.decode("utf-8", "replace").strip()

                r1 = send_ka({"state": "working", "surface": "web", "target": "Alpha", "op": "click", "agent": "Codex", "previewPath": str(png_path), "winW": 800, "winH": 600})
                r2 = send_ka({"state": "working", "surface": "web", "target": "Beta", "op": "type", "agent": "Claude", "previewPath": str(png_path), "winW": 800, "winH": 600})
                assert 'state="working"' in r1 and 'state="working"' in r2 and "sessions=2" in r2, (r1, r2)
                # Clicking menu bar while working MUST NEVER pause or stop running agents!
                st_click_working = rpc({"clickStatusBar": True})
                assert 'state="working"' in st_click_working and "stopped=false" in st_click_working and "popover=true" in st_click_working, st_click_working
                assert not stop_path.exists()
                st_click_working2 = rpc({"clickStatusBar": True})
                assert 'state="working"' in st_click_working2 and "stopped=false" in st_click_working2 and "popover=false" in st_click_working2, st_click_working2
                assert not stop_path.exists()
                sel = rpc({"selectSession": "Codex"})
                assert 'target="Alpha"' in sel, sel
                r3 = send_ka({"state": "done", "surface": "web", "target": "Alpha", "op": "click", "agent": "Codex"})
                assert 'state="working"' in r3, f"Claude still active so state must remain working: {r3}"
                r4 = send_ka({"state": "done", "surface": "web", "target": "Beta", "op": "type", "agent": "Claude"})
                assert 'state="working"' in r4 or 'state="idle"' in r4

            # 4. Stop / Resume latch
            st_stop = rpc({"stop": True})
            assert 'state="stopped"' in st_stop and "stopped=true" in st_stop, st_stop
            assert stop_path.exists()
            st_res = rpc({"resume": True})
            assert 'state="idle"' in st_res and "stopped=false" in st_res, st_res
            assert not stop_path.exists()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            # `fmu preview on` invokes MacNativeEngine.ensure_daemon(), which may replace `proc`
            # with a launchctl-detached fmu-ax bound to `sock_path`. Always reap it so no orphan
            # menu bar icon remains after the test exits.
            from fmu.platform.macos.desktop import _pkill_daemon_pattern

            subprocess.run(
                ["pkill", "-f", _pkill_daemon_pattern(str(sock_path))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


def test_option1_browser_engine_profile_match_and_no_stale_done_preview(monkeypatch):
    import base64
    from fmu.browser_session import BrowserTabSession

    eng = BrowserEngine()
    try:
        page_a = SimpleNamespace(chrome_tab_id=77, profile_id="prof-a", is_closed=lambda: False)
        page_b = SimpleNamespace(chrome_tab_id=77, profile_id="prof-b", is_closed=lambda: False)
        sess_a = BrowserTabSession(eng, "a:t1", page_a, None, group_name="Codex", last_url="https://a.example", is_extension=True)
        sess_b = BrowserTabSession(eng, "b:t1", page_b, None, group_name="Claude", last_url="https://b.example", is_extension=True)
        sess_a.last_preview_path = "/tmp/old-a.jpg"
        sess_b.last_preview_path = "/tmp/old-b.jpg"
        eng._tabs["a:t1"] = sess_a
        eng._tabs["b:t1"] = sess_b

        captured = []
        monkeypatch.setattr("fmu.browser_engine.notify_menubar_status", lambda state, **kw: captured.append((state, kw)))
        monkeypatch.setattr("fmu.browser_engine._write_web_preview_b64", lambda _b64: "/tmp/new-b.jpg")
        eng._on_extension_event({
            "type": "screencastFrame",
            "tabId": 77,
            "profileId": "prof-b",
            "data": base64.b64encode(b"x" * 80).decode("ascii"),
            "vw": 1200,
            "vh": 700,
        })
        assert sess_a.last_preview_path == "/tmp/old-a.jpg"
        assert sess_b.last_preview_path == "/tmp/new-b.jpg"
        assert captured[-1][0] == "frame" and captured[-1][1]["agent"] == "Claude"

        # Exception path in _execute_batch_inner must not send stale initial_prev in done_payload
        captured.clear()
        monkeypatch.setattr(eng, "_execute_batch_core", Mock(side_effect=RuntimeError("boom")))
        with pytest.raises(RuntimeError, match="boom"):
            eng._execute_batch_inner({"session": "a:t1", "steps": [{"op": "click", "target": "Go"}]})
        done_calls = [kw for st, kw in captured if st == "done"]
        assert len(done_calls) == 1
        assert "preview_path" not in done_calls[0]
    finally:
        eng.shutdown()


def test_option1_extension_screencast_finally_and_throttled_preview():
    preamble = r"""
const cmds = [];
const wsSent = [];
const removedTabIds = new Set();
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} }, local: { async get() { return {}; }, async set() {} } },
  tabs: {
    async query() { return []; },
    async create() { return { id: 801, windowId: 1, url: "https://fail.example", status: "loading" }; },
    async get() { throw new Error("tab vanished during nav"); },
    async group() { return 10; },
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} },
    onActivated: { addListener() {} },
    onReplaced: { addListener() {} }
  },
  tabGroups: {
    async query() { return []; },
    async update() { return {}; },
    onRemoved: { addListener() {} }
  },
  windows: { async getAll() { return [{ id: 1, focused: false }]; } },
  downloads: {
    onCreated: { addListener() {} },
    onChanged: { addListener() {} },
    setShelfEnabled() {},
    setUiOptions() {}
  },
  debugger: {
    async attach() { return {}; },
    async detach() { return {}; },
    async sendCommand(target, method) {
      cmds.push({ tabId: target.tabId, method });
      if (method === "Page.captureScreenshot") return { data: "K".repeat(80) };
      if (method === "Page.getLayoutMetrics") return { cssVisualViewport: { pageX: 0, pageY: 0, clientWidth: 1200, clientHeight: 800 } };
      return {};
    },
    onDetach: { addListener() {} },
    onEvent: { addListener() {} }
  },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
    body = r"""
extState.ws = { readyState: 1, send: (d) => wsSent.push(JSON.parse(d)) };

// 1. Failed handleCreateBrowserTab navigation must stop screencast in finally
let createThrew = false;
try {
  await handleCreateBrowserTab(1, { url: "https://fail.example", timeoutMs: 25, recycle: false }, async () => ({}));
} catch (_) {
  createThrew = true;
}
await extState.screencastTransitionChain;
const leakedAfterFail = extState.activeScreencastTabId !== null || extState.desiredScreencastTabId !== null;

// 2. Rapid consecutive scheduleAsyncPreviewPush for same tab does not cancel pending capture and throttles repeat
wsSent.length = 0;
scheduleAsyncPreviewPush(901, 15);
const gen1 = extState.previewGeneration;
scheduleAsyncPreviewPush(901, 15);
const gen2 = extState.previewGeneration;
await new Promise(r => setTimeout(r, 60));
const firstBurstCount = wsSent.filter(m => m.type === "screencastFrame" && m.tabId === 901).length;
// Immediately schedule another push for 901 -> should be throttled (~500ms), not fire within 60ms
scheduleAsyncPreviewPush(901, 10);
await new Promise(r => setTimeout(r, 60));
const afterThrottleWaitCount = wsSent.filter(m => m.type === "screencastFrame" && m.tabId === 901).length;

return { createThrew, leakedAfterFail, genSame: gen1 === gen2, firstBurstCount, afterThrottleWaitCount };
"""
    res = run_bg_json(preamble, body)
    assert res["leakedAfterFail"] is False
    assert res["genSame"] is True
    assert res["firstBurstCount"] == 1
    assert res["afterThrottleWaitCount"] == 1
