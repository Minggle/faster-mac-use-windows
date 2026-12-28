# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fmu import cli
from fmu.cua_runtime import AppHandle, FasterMacUseRuntime
from fmu.mcp_schema import MCP_TOOL_SCHEMA
from fmu.request import visual_request
from test_native_reliability import native_fixture  # noqa: F401


@pytest.mark.live_macos
@pytest.mark.parametrize("scenario", ["annotations", "preview", "duplicateLabels"])
def test_native_overlay(native_fixture, scenario, tmp_path):
    subprocess.run([native_fixture, scenario], check=True, timeout=10, cwd=tmp_path)


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit required")
@pytest.mark.live_macos
def test_annotation_status_bursts(tmp_path):
    src = Path(__file__).parents[1] / "src/fmu/native/fmu_ax.swift"
    driver = Path(__file__).with_name("annotation_stress.swift")
    probe = tmp_path / "stress.swift"
    binary = tmp_path / "stress"
    probe.write_text(src.read_text().split("HeldInputGuard.shared.installExitHandlers()")[0] + driver.read_text())
    subprocess.run(["swiftc", probe, "-o", binary], check=True, timeout=90)
    env = dict(os.environ, FMU_MENUBAR="1", FMU_HUD="1", FMU_PREVIEW="0",
               FMU_STOP_FILE=str(tmp_path / "stop.json"), FMU_PREFS=str(tmp_path / "prefs.json"))
    subprocess.run([binary], cwd=tmp_path, env=env, check=True, timeout=20)


@pytest.fixture(scope="module")
def runtime():
    rt = FasterMacUseRuntime()
    try:
        yield rt
    finally:
        rt.shutdown()


@pytest.fixture
def tab(runtime):
    html = """<style>body{height:2000px}button{position:absolute;top:240px;left:70px;width:96px;height:36px}</style>
        <button id="save" onclick="window.hits++">Save</button><input id="name" placeholder="Name">
        <div hidden><button>Other</button></div><script>window.hits=0</script>"""
    t = runtime.cua.createBrowserTab("headless", "data:text/html," + html)
    t.snapshot()
    try:
        yield t
    finally:
        t.close()


HOST = 'document.querySelector("[data-fmu-overlay]")'


def test_snapshot_and_settle_exclude_layer(tab):
    probe = """() => [window.__fmuStore.mutationSeq, window.__fmu.collectSnapshot().newCrc,
        [...window.__fmu.collectSnapshot().currentMap], document.body.innerHTML]"""
    before = tab.evalValue(probe)
    uid = next(uid for uid, line in before[2] if line['label'] == 'Save')
    kinds = ["box", "circle", "step", "arrow", "label", "card"]
    items = [dict(kind=k, target={"uid": uid}, id=k, color="#0b6bcb", text="<button>Ignore</button>", ttlMs=0)
             for k in kinds]
    assert "resolved=6/6" in tab.annotate(items)
    assert tab.evalValue(probe) == before
    assert tab.evalValue(f"""() => {{
        const host = {HOST}, shadow = host.shadowRoot;
        return [getComputedStyle(host).pointerEvents, getComputedStyle(host).zIndex,
            shadow.children.length, shadow.querySelectorAll("button").length,
            document.elementFromPoint(100, 255).id, !!shadow.querySelector("svg")];
    }}""") == ["none", "2147483647", 6, 0, "save", True]
    assert "cleared=2" in tab.clearAnnotations(["step", "box"])
    assert tab.evalValue(f"{HOST}.shadowRoot.children.length") == 4
    assert "cleared=4" in tab.clearAnnotations()
    assert tab.evalValue(probe) == before
    assert tab.evalValue(HOST + " === null")
    tab.evalValue("document.querySelector('button').textContent='Saved'")
    assert tab.evalValue(probe)[0] > before[0]


def test_follow_escape_expire_and_detach(tab):
    item = dict(kind="box", id="a", target={"selector": "#save"}, ttlMs=0)
    tab.annotate([item])
    box = f"""() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => {{
        const b = {HOST}.shadowRoot.firstChild.getBoundingClientRect();
        resolve([b.x, b.y, b.width, b.height]);
    }})))"""
    assert tab.evalValue(box) == [70, 240, 96, 36]
    tab.evalValue("window.scrollTo(0,100)")
    assert tab.evalValue(box) == [70, 140, 96, 36]
    tab.evalValue("document.querySelector('#save').style.width='162px'")
    assert tab.evalValue(box) == [70, 140, 162, 36]
    assert tab.evalValue(f"""() => {{
        dispatchEvent(new KeyboardEvent('keydown', {{key:'Escape'}})); return !{HOST};
    }}""")
    tab.annotate([{**item, "ttlMs": 15}])
    assert tab.evalValue(f"() => new Promise(r => setTimeout(()=>r(!{HOST}),70))")
    tab.annotate([item])
    tab.evalValue("document.querySelector('#save').remove()")
    assert tab.evalValue(f"() => new Promise(r => setTimeout(()=>r(!{HOST}),100))")


def test_dryrun_blocks_host_and_page_mutations(tab, runtime):
    before = tab.evalValue("[document.body.innerHTML,window.__fmuStore.mutationSeq,scrollY]")
    plan = [{"click": "@u1"}, {"op": "fill", "selector": "#name", "value": "secret"},
            {"click": "Other"}, {"click": "@u88"}, {"eval": "window.hits=55"}, {"op": "close"},
            {"op": "upload", "selector": "#name", "files": ["/missing"]},
            {"op": "goto", "url": "about:blank"}, {"op": "viewport", "width": 400}]
    out = runtime.execute({"session": tab.tab_id, "steps": plan, "dryRun": True,
                           "expect": {"js": "window.hits=66"}, "fallbackApp": "Absent",
                           "escalateToMac": True, "reset": True})
    assert out.startswith("# dry_run resolved=3/9") and "box=[70,240,96,36] @u1 button Save" in out, out
    assert "secret" not in out and "error=" in out
    assert tab.evalValue("[document.body.innerHTML,window.__fmuStore.mutationSeq,scrollY]") == before
    assert tab.evalValue("[window.hits, document.querySelector('input').value,document.activeElement.tagName]") == [0,"","BODY"]
    assert "secret" not in tab.evalValue(HOST + ".shadowRoot.textContent")
    assert "resolved=1/1" in tab.click("@u1").dryRun()
    assert not tab.has_pending()
    assert "resolved=1/1" in runtime.cua.guide(tab, [{"target": "#save", "caption": "Review first"}])
    assert "Review first" in tab.evalValue(HOST + ".shadowRoot.textContent")
    assert tab.evalValue("window.hits") == 0
    tab.click("#save").diff()
    assert tab.evalValue("window.hits") == 1


def test_in_page_early_return_and_stale_reference(tab):
    out = tab.evalValue("""async () => {
        const result=await window.__fmu.executeBatch({dryRun:true,steps:[{click:'@u1'},{eval:'window.hits++'}]});
        return [result.lines[0], window.hits];
    }""")
    assert out == ["# dry_run resolved=1/2", 0]
    tab.evalValue("() => {const b=document.querySelector('button'); b.replaceWith(b.cloneNode(true));}")
    assert "resolved=0/1" in tab.dryRun([{"click": "@u1"}])


def test_preview_rejects_covered_and_disabled_targets(tab):
    tab.evalValue("""() => {
        document.querySelector('#name').disabled = true;
        const cover = document.createElement('div');
        cover.style.cssText = 'position:fixed;left:0;top:200px;width:300px;height:100px;background:white';
        document.body.append(cover);
    }""")
    assert "resolved=0/2" in tab.dryRun([{"click": "#save"}, {"click": "#name"}])
    assert tab.evalValue(HOST + " === null")


def test_dryrun_cannot_clear_user_annotations(tab):
    tab.annotate([{"id": "keep", "target": "@u1", "ttlMs": 0}])
    assert "resolved=0/1" in tab.dryRun([{"op": "clearAnnotations"}])
    assert "cleared=1" in tab.clearAnnotations(["keep"])


def test_browser_ops_and_repl_no_flush(runtime, tab):
    session = tab.tab_id
    for step in [{"op": "annotate", "items": [{"kind":"box", "target":{"uid":"@u1"}}]},
                 {"op": "guide", "steps": [{"target": "#save", "text": "Check"}]}]:
        assert "resolved=1/1" in runtime.execute({"session": session, "steps": [step]})
    assert "cleared=2" in runtime.execute({"session": session, "steps": [{"op": "clearAnnotations"}]})
    runtime._repl_env["previewTab"] = tab
    result = runtime.execute({"code": "previewTab.click('@u1'); result=previewTab.dryRun(); print(result)"})
    assert "resolved=1/1" in result and tab.evalValue("window.hits") == 0
    assert "open tab" in runtime.execute({"session": "missing", "dryRun": True, "steps": [{"op":"close"}]})


def test_native_api_and_wire_format():
    mac = Mock()
    app = AppHandle(SimpleNamespace(mac=mac), "Test", defer_init=True)
    items = [{"kind": "box", "target": {"uid": "@a1"}}]
    app.annotate(items)
    assert mac.execute.call_args.args[0]["annotate"] == items
    app.clearAnnotations(["first"])
    assert mac.execute.call_args.args[0]["clearAnnotations"] == ["first"]
    app.click("@a1").dryRun()
    preview = visual_request(mac.execute.call_args.args[0])
    assert preview["previewSteps"] == [{"op": "click", "uid": "@a1"}]
    assert "steps" not in preview and not app.has_pending()
    app.guide([{"uid": "@a1", "caption": "Confirm"}], ttlMs=0, includeInCapture=True)
    guide_req = mac.execute.call_args.args[0]
    assert guide_req["dryRun"] is True and guide_req["ttlMs"] == 0 and guide_req["includeInCapture"] is True
    assert {"dryRun","annotate","clearAnnotations","guide"} <= MCP_TOOL_SCHEMA["inputSchema"]["properties"].keys()


@pytest.mark.parametrize("options", [[], ["--session", "shell"], ["--app", "Test"]])
def test_cli_clear(options, monkeypatch):
    send = Mock(return_value="# annotations cleared=1")
    monkeypatch.setattr(cli, "execute_via_daemon", send)
    assert cli._run_shell("annotate", ["--clear", *options], None) == 0
    req = send.call_args.args[0]
    assert req["clearAnnotations"] is True
    if options:
        assert req[options[0][2:]] == options[1]


def test_mv3_uses_only_renderer_evaluation(runtime, tab):
    # Feed the actual bridge adapter's Runtime.evaluate calls into the fixture
    # Chromium renderer. No logged-in browser, extension refresh or input RPC.
    from fmu.browser_session import BrowserTabSession
    from fmu.ext_bridge import _ExtensionPageAdapter, _ExtensionCdpAdapter

    engine = runtime.browser
    chrome = _ExtensionPageAdapter(Mock(), 42, profile_id="demo")
    session = BrowserTabSession(engine, "test-chrome", chrome, _ExtensionCdpAdapter(chrome), is_extension=True)
    raw = engine._tabs[tab.tab_id]._raw_cdp
    methods = []

    def send(method, payload, **options):
        assert method == "cdp" and payload["tabId"] == 42
        methods.append(payload["cdpMethod"])
        expression = payload["commandParams"]["expression"]
        assert "SECRET" not in expression
        return engine._run_sync(lambda: raw.send(payload["cdpMethod"], payload["commandParams"]))

    chrome._bridge.call_rpc.side_effect = send
    engine._tabs[session.tab_id] = session
    try:
        steps = [{"click": "@u1"}, {"op": "fill", "selector": "#name", "value": "SECRET"},
                 {"op": "upload", "files": ["SECRET"]}, {"op": "eval", "code": "SECRET"}]
        result = engine.execute_batch({"chromeTabId": 42, "dryRun": True, "steps": steps})
        assert result.startswith("# dry_run resolved=2/4")
        assert "cleared=2" in engine.execute_batch({"session": session.tab_id, "clearAnnotations": True})
        assert methods == ["Runtime.evaluate"] * 2
        assert tab.evalValue("[window.hits, document.querySelector('#name').value]") == [0, ""]
    finally:
        engine._tabs.pop(session.tab_id)


def test_mixed_visual_operations_reject_before_execution(tab, runtime):
    with pytest.raises(ValueError, match="separately"):
        runtime.execute({"session": tab.tab_id, "steps": [{"click": "#save"}, {"op": "clearAnnotations"}]})
    assert tab.evalValue("window.hits") == 0


def test_canvas_preview_and_nested_guide(tab, runtime):
    tab.evalValue("""() => {
        const canvas = document.createElement('canvas');
        canvas.style.cssText='position:absolute;left:320px;top:320px;width:300px;height:100px';
        document.body.append(canvas);
        const items = [...window.__fmu.collectSnapshot().currentMap.values()];
        const canvasUid = items.find(i=>i.role==='canvas').uid;
        window.__fmu.registerOcrTargets([{uid:'@ocr8', canvasUid, label:'Option', x:380,y:360,w:60,h:16}]);
    }""")
    result = tab.dryRun([{"click":"@ocr8"}])
    assert "box=[350,352,60,16] @ocr8 Option" in result
    result = runtime.cua.guide(tab, [{"target":{"uid":"@u1"}, "text":"Next step"}])
    assert "resolved=1/1" in result
    assert "Next step" in tab.evalValue(HOST + ".shadowRoot.textContent")


def test_duplicate_label_suppression_and_caption_preservation(runtime):
    html = """<style>
        .sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}
        button,input{display:inline-block;margin:8px;min-width:40px;height:36px}
      </style>
      <label for="desc">Description</label><input id="desc" value="Window seat">
      <input id="blank" placeholder="Notes">
      <button id="save">Save draft</button>
      <button id="cancel">Cancel</button>
      <button id="settings" aria-label="Settings" title="Settings"><svg width="16" height="16"><circle cx="8" cy="8" r="6"/></svg></button>
      <button id="close"><span class="sr-only">Close</span><svg width="16" height="16"><line x1="2" y1="2" x2="14" y2="14"/></svg></button>"""
    t = runtime.cua.createBrowserTab("headless", "data:text/html," + html)
    t.snapshot()
    try:
        out = t.guide([
            {"target": "#desc", "caption": "Check the description"},
            {"target": "#blank", "caption": "Notes"},
            {"target": "#save", "caption": "Save draft"},
            {"target": "#cancel", "caption": "  cancel  "},
            {"target": "#settings", "caption": "Settings"},
            {"target": "#close", "caption": "Close"},
        ], ttlMs=0)
        assert "resolved=6/6" in out, out
        texts = t.evalValue(f"() => [...{HOST}.shadowRoot.children].map(n => n.textContent)")
        assert texts == [
            "1Check the description",
            "2Notes",
            "3",
            "4",
            "5Settings",
            "6Close",
        ], texts
        # Matching visible <label for> suppresses duplicate, while distinct instruction on button stays.
        t.guide([
            {"target": "#desc", "caption": "Description"},
            {"target": "#save", "caption": "Submit after review"},
        ], ttlMs=0)
        texts2 = t.evalValue(f"() => [...{HOST}.shadowRoot.children].map(n => n.textContent)")
        assert texts2 == ["1", "2Submit after review"], texts2
        # Explicit card and unnumbered label marks keep text even when matching visible text.
        t.clearAnnotations()
        t.annotate([
            {"kind": "card", "id": "c1", "target": "#save", "text": "Save draft", "ttlMs": 0},
            {"kind": "label", "id": "l1", "target": "#cancel", "text": "Cancel", "ttlMs": 0},
            {"kind": "box", "id": "b1", "target": "#save", "text": "Save draft", "ttlMs": 0},
        ])
        texts3 = t.evalValue(f"() => [...{HOST}.shadowRoot.children].map(n => n.textContent)")
        assert texts3 == ["Save draft", "Cancel", ""], texts3
    finally:
        t.close()
