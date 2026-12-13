#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Regression tests for #303 (detached JS file inputs + >150MB uploads) and #300 (multi-hop redirect race)."""

from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest import mock
import urllib.error
import urllib.request

os.environ.setdefault("FMU_RUNTIME_SOCK", "/tmp/fmu-test-upload-nav.sock")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import run_bg_json, run_bg_node, spawn_bg_node, stop_bg_node  # noqa: E402

from fmu import browser_engine as be  # noqa: E402
from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402


class _ReusableTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_route_server(routes: dict[str, dict[str, Any]]) -> tuple[_ReusableTCPServer, int]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            path_only = self.path.split("?", 1)[0]
            spec = routes.get(self.path) or routes.get(path_only)
            if spec is None:
                self.send_response(404)
                self.end_headers()
                return
            status = int(spec.get("status", 200))
            headers = dict(spec.get("headers") or {})
            body = str(spec.get("body", "")).encode("utf-8")
            self.send_response(status)
            if "Content-Type" not in headers and status == 200:
                headers["Content-Type"] = "text/html; charset=utf-8"
            for hk, hv in headers.items():
                self.send_header(hk, hv)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

    srv = _ReusableTCPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


def _make_sparse_file(path: Path, size_bytes: int, head: bytes = b"FMU_HEAD", tail: bytes = b"FMU_TAIL") -> Path:
    with path.open("wb") as fp:
        fp.write(head)
        fp.seek(size_bytes - len(tail))
        fp.write(tail)
    assert path.stat().st_size == size_bytes
    return path


class TestDetachedAndLargeUploadsPlaywright(unittest.TestCase):
    _log_tmp: tempfile.TemporaryDirectory[str]
    _port_guard: socket.socket | None = None
    rt: FasterMacUseRuntime

    @classmethod
    def setUpClass(cls) -> None:
        cls._log_tmp = tempfile.TemporaryDirectory(prefix="fmu-up-nav-logs-")
        os.environ["FMU_LOG_DIR"] = cls._log_tmp.name
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", 19222))
            s.listen(1)
            cls._port_guard = s
        except OSError:
            s.close()
            cls._port_guard = None
        cls.rt = FasterMacUseRuntime()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.rt.shutdown()
        if cls._port_guard is not None:
            try:
                cls._port_guard.close()
            except Exception:
                pass
        cls._log_tmp.cleanup()

    def setUp(self) -> None:
        self.rt.execute({"reset": True, "resume": True})

    def test_303_detached_js_file_input_without_touching_unrelated_inputs(self) -> None:
        html = """<!doctype html>
<html><head><title>Studio Upload Fixture</title></head><body>
  <main id="app">
    <form id="studio-form">
      <div class="video-dropzone">
        <input id="main-video-file" type="file" accept="video/*" aria-label="Upload Video">
        <span id="video-status">VIDEO_EMPTY</span>
      </div>
      <div class="cover-widget">
        <button id="cover-btn" type="button" aria-label="Upload Cover">Upload Cover</button>
        <input id="cover-file" type="file" accept="image/*" style="display:none">
        <span id="cover-status">COVER_EMPTY</span>
      </div>
      <input name="title" value="Demo">
      <input name="tag1" value="a">
      <input name="tag2" value="b">
      <textarea name="desc">desc</textarea>
      <button type="submit">Save</button>
      <div id="subtitle-modal" role="dialog" aria-modal="true">
        <div class="modal-body">
          <button id="subtitle-detached-btn" type="button" aria-label="Upload Subtitle">Upload Subtitle</button>
        </div>
      </div>
      <div id="fixed-caption-modal" style="position:fixed; inset:0;">
        <div class="caption-inner">
          <button id="caption-detached-btn" type="button" aria-label="Upload Caption">Upload Caption</button>
        </div>
      </div>
    </form>
  </main>
  <script>
    document.getElementById('main-video-file').addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      document.getElementById('video-status').textContent = f ? ('VIDEO:' + f.name + ':' + f.size) : 'VIDEO_EMPTY';
    });
    document.getElementById('cover-file').addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      document.getElementById('cover-status').textContent = f ? ('COVER:' + f.name) : 'COVER_EMPTY';
    });
    const originalClick = HTMLInputElement.prototype.click;
    const hadOwnClick = Object.hasOwn(HTMLInputElement.prototype, 'click');
    window.changes = [];
    function triggerDetachedChooser() {
      const inp = document.createElement('input');
      inp.type = 'file';
      inp.accept = '.srt,.vtt';
      inp.onchange = () => changes.push(inp.files[0].name);
      if (this.id === 'caption-detached-btn') {
        inp.hidden = true;
        this.parentElement.append(inp);
      }
      inp.click();
    }
    document.getElementById('subtitle-detached-btn').addEventListener('click', triggerDetachedChooser);
    document.getElementById('caption-detached-btn').addEventListener('click', triggerDetachedChooser);
  </script>
</body></html>"""
        srv, port = _start_route_server({"/studio": {"status": 200, "body": html}})
        try:
            with tempfile.TemporaryDirectory(prefix="fmu-detached-") as tmpdir:
                srt_path = Path(tmpdir) / "episode.srt"
                srt_path.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
                cover_path = Path(tmpdir) / "thumb.png"
                cover_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")

                url = f"http://127.0.0.1:{port}/studio"
                self.rt.execute({"code": f"t = cua.createBrowserTab('headless', {url!r})"})

                # 1. The dialog creates an input without mounting it.
                sub_out = self.rt.execute(
                    {
                        "code": (
                            f"await t.upload('Upload Subtitle', {str(srt_path)!r});\n"
                            "return await t.eval(\"JSON.stringify({video: document.getElementById('video-status').textContent, "
                            "cover: document.getElementById('cover-status').textContent, "
                            "videoCount: document.getElementById('main-video-file').files.length, "
                            "coverCount: document.getElementById('cover-file').files.length})\");"
                        )
                    }
                )
                self.assertNotIn("! errors:", sub_out)
                tab = self.rt._repl_env["t"]
                self.assertEqual(tab.evalValue("changes"), ["episode.srt"])
                self.assertEqual(tab.evalValue("document.querySelectorAll('input[type=file]').length"), 2)
                self.assertTrue(tab.evalValue("originalClick === HTMLInputElement.prototype.click && hadOwnClick === Object.hasOwn(HTMLInputElement.prototype, 'click')"))
                self.assertIn('"video":"VIDEO_EMPTY"', sub_out)
                self.assertIn('"cover":"COVER_EMPTY"', sub_out)
                self.assertIn('"videoCount":0', sub_out)
                self.assertIn('"coverCount":0', sub_out)

                # 2. The fixed-position modal mounts its input during the click.
                cap_out = self.rt.execute(
                    {
                        "code": (
                            f"await t.upload('Upload Caption', {str(srt_path)!r});\n"
                            "return await t.eval(\"document.getElementById('main-video-file').files.length\");"
                        )
                    }
                )
                self.assertNotIn("! errors:", cap_out)
                self.assertEqual(tab.evalValue("changes"), ["episode.srt", "episode.srt"])
                self.assertEqual(tab.evalValue("document.querySelector('.caption-inner input').files[0].name"), "episode.srt")
                self.assertEqual(tab.evalValue("document.getElementById('main-video-file').files.length"), 0)

                # 3. Legitimate local sibling input still works cleanly without touching #main-video-file
                cover_out = self.rt.execute(
                    {
                        "code": (
                            f"await t.upload('Upload Cover', {str(cover_path)!r});\n"
                            "return await t.eval(\"document.getElementById('cover-status').textContent + '|' + document.getElementById('video-status').textContent\");"
                        )
                    }
                )
                self.assertNotIn("! errors:", cover_out)
                self.assertIn("COVER:thumb.png|VIDEO_EMPTY", cover_out)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_upload_rejects_chooser_in_another_dialog_and_restores_click(self) -> None:
        tab = self.rt.cua.createBrowserTab("headless")
        tab.evalValue("""() => {
          document.body.innerHTML = `<dialog open><button id="choose">Choose</button></dialog>
            <dialog open><input id="other" type="file"></dialog>`;
          window.originalClick = HTMLInputElement.prototype.click;
          document.querySelector('#choose').onclick = () => document.querySelector('#other').click();
        }""")
        out = tab.upload("#choose", __file__).flush()
        self.assertIn("Refusing to fall back to an unrelated page input", out)
        self.assertEqual(tab.evalValue("document.querySelector('#other').files.length"), 0)
        self.assertTrue(tab.evalValue("originalClick === HTMLInputElement.prototype.click"))
        self.assertFalse(tab.evalValue("Object.hasOwn(HTMLInputElement.prototype, 'click')"))

    def test_303_large_over_150mb_upload_playwright_direct_cdp(self) -> None:
        html = """<!doctype html>
<html><head><title>Large Upload</title></head><body>
  <input id="big-video" type="file" accept="video/*" aria-label="Upload Big Video">
  <div id="big-status">EMPTY</div>
  <script>
    document.getElementById('big-video').addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      document.getElementById('big-status').textContent = f ? (f.name + ':' + f.size) : 'EMPTY';
    });
  </script>
</body></html>"""
        srv, port = _start_route_server({"/big": {"status": 200, "body": html}})
        try:
            with tempfile.TemporaryDirectory(prefix="fmu-big-pw-") as tmpdir:
                size_bytes = 160 * 1024 * 1024
                big_file = _make_sparse_file(Path(tmpdir) / "clip_160mb.mp4", size_bytes)
                url = f"http://127.0.0.1:{port}/big"
                out = self.rt.execute(
                    {
                        "code": (
                            f"t = cua.createBrowserTab('headless', {url!r});\n"
                            f"await t.upload('Upload Big Video', {str(big_file)!r});\n"
                            "return await t.eval(\"document.getElementById('big-status').textContent\");"
                        )
                    }
                )
                self.assertNotIn("! errors:", out)
                self.assertIn(f"clip_160mb.mp4:{size_bytes}", out)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_300_ensure_runtime_survives_multi_hop_navigation_errors(self) -> None:
        fake_page = mock.Mock()
        fake_page.is_closed.return_value = False
        calls = {"n": 0}

        def _flaky_eval(_expr: str) -> Any:
            calls["n"] += 1
            if calls["n"] <= 3:
                raise RuntimeError(
                    "Page.evaluate: Execution context was destroyed, most likely because of a navigation"
                )
            return True

        fake_page.evaluate.side_effect = _flaky_eval
        sess = be.BrowserTabSession(
            engine=mock.Mock(),
            tab_id="t_nav",
            page=fake_page,
            cdp_session=mock.Mock(),
            is_extension=False,
        )
        sess.ensure_runtime(force=True)
        self.assertTrue(sess._runtime_ensured)
        self.assertEqual(calls["n"], 4)
        self.assertEqual(fake_page.wait_for_load_state.call_count, 3)

    def test_300_repeated_multi_hop_client_redirect_chain_no_context_destroyed(self) -> None:
        routes = {
            "/p": {"status": 302, "headers": {"Location": "/m"}, "body": ""},
            "/m": {
                "status": 200,
                "body": "<!doctype html><meta http-equiv=refresh content='0;url=/j?m=1#mh'><title>m</title>",
            },
            "/j": {
                "status": 200,
                "body": "<!doctype html><script>location.replace('/k?j=1')</script>",
            },
            "/k": {
                "status": 200,
                "body": "<!doctype html><script>location.assign('/r?k=1')</script>",
            },
            "/r": {
                "status": 200,
                "body": "<!doctype html><title>r</title><script>history.replaceState(null,'','/done?c=1#fin');document.title='chain_ok'</script>",
            },
        }
        srv, port = _start_route_server(routes)
        try:
            start_url = f"http://127.0.0.1:{port}/p"
            for i in range(5):
                var = f"t_hop_{i}"
                self.rt.execute({"code": f"{var} = cua.createBrowserTab('headless', {start_url!r})"})
                deadline = time.monotonic() + 4.0
                cur_url = ""
                cur_title = ""
                while time.monotonic() < deadline:
                    cur_url = self.rt.execute({"code": f"{var}.url()"})
                    cur_title = self.rt.execute({"code": f"{var}.title()"})
                    if "/done?c=1#fin" in cur_url and cur_title == "chain_ok":
                        break
                    time.sleep(0.03)
                self.assertIn("/done?c=1#fin", cur_url)
                self.assertEqual(cur_title, "chain_ok")
        finally:
            srv.shutdown()
            srv.server_close()


class TestMv3UploadPlumbingAndLargeStream(unittest.TestCase):
    def setUp(self) -> None:
        self._log_tmp = tempfile.TemporaryDirectory(prefix="fmu-mv3-up-logs-")
        self._prev_log_dir = os.environ.get("FMU_LOG_DIR")
        os.environ["FMU_LOG_DIR"] = self._log_tmp.name
        self.bridge = be.ExtensionWebSocketBridge(preferred_port=0)

    def tearDown(self) -> None:
        self.bridge.shutdown()
        if self._prev_log_dir is None:
            os.environ.pop("FMU_LOG_DIR", None)
        else:
            os.environ["FMU_LOG_DIR"] = self._prev_log_dir
        self._log_tmp.cleanup()

    def _spawn_mv3_node(self, harness_js: str) -> subprocess.Popen[str]:
        proc = spawn_bg_node(harness_js, relay_port=self.bridge.port)
        self.assertTrue(self.bridge.wait_connected(timeout=4.0), "Node MV3 mock failed to connect")
        return proc

    @staticmethod
    def _stop_proc(proc: subprocess.Popen[str]) -> None:
        stop_bg_node(proc)

    def test_303_mv3_never_falls_back_to_unrelated_file_input_selector(self) -> None:
        harness = """
const state = { selectorsQueried: [], setFileCalls: [] };
globalThis.chrome = {
  storage: { session: { data: {}, async get(k) { return { [k]: this.data[k] }; }, async set(o) { Object.assign(this.data, o); } } },
  extension: { isAllowedFileSchemeAccess: async () => true },
  tabs: {
    query: async () => [{ id: 501, windowId: 50, groupId: -1, status: "complete", url: "https://member.bilibili.com/studio" }],
    get: async (id) => ({ id, windowId: 50, groupId: -1, status: "complete", url: "https://member.bilibili.com/studio" }),
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  tabGroups: { query: async () => [], update: async () => ({}) },
  windows: { getAll: async () => [{ id: 50, focused: false, type: "normal" }] },
  debugger: {
    attach: async () => {},
    sendCommand: async (_t, method, params) => {
      if (method === "DOM.getDocument") return { root: { nodeId: 1 } };
      if (method === "DOM.querySelector") {
        state.selectorsQueried.push(params.selector);
        // Only unrelated bare input[type='file'] exists; targeted uid does not exist
        if (params.selector === "input[type='file']") return { nodeId: 999 };
        return { nodeId: 0 };
      }
      if (method === "DOM.setFileInputFiles") {
        state.setFileCalls.push(params);
        return {};
      }
      if (method === "Runtime.evaluate") {
        const expr = String(params.expression || "");
        if (expr.includes("__getState")) return { result: { value: state } };
        return { result: { value: { found: false, fileCount: 0 } } };
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} },
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} } },
};
"""
        proc = self._spawn_mv3_node(harness)
        try:
            self.assertTrue(self.bridge.get_status()["client"].get("allowFileSchemeAccess"))
            page = be._ExtensionPageAdapter(self.bridge, 501, "https://member.bilibili.com/studio")
            with tempfile.NamedTemporaryFile("w", suffix=".srt", delete=False) as tf:
                tf.write("subtitle")
                srt_path = tf.name
            try:
                with self.assertRaises(RuntimeError) as ctx:
                    page.set_input_files('[data-fmu-upload-uid="@u42"]', [srt_path])
                self.assertIn("refusing to fall back to an unrelated input[type=\"file\"]", str(ctx.exception))
                st = self.bridge.call_rpc(
                    "evaluate",
                    {"tabId": 501, "expression": "() => '__getState'", "runtimeInit": True},
                    timeout=5.0,
                )
                self.assertNotIn("input[type='file']", st["selectorsQueried"])
                self.assertEqual(st["setFileCalls"], [])
            finally:
                Path(srt_path).unlink(missing_ok=True)
        finally:
            self._stop_proc(proc)

    def test_303_mv3_over_150mb_direct_cdp_skips_base64_and_succeeds(self) -> None:
        harness = """
const state = { setFileCalls: [] };
globalThis.chrome = {
  storage: { session: { data: {}, async get(k) { return { [k]: this.data[k] }; }, async set(o) { Object.assign(this.data, o); } } },
  extension: { isAllowedFileSchemeAccess: async () => true },
  tabs: {
    query: async () => [{ id: 502, windowId: 50, groupId: -1, status: "complete", url: "https://member.bilibili.com/studio" }],
    get: async (id) => ({ id, windowId: 50, groupId: -1, status: "complete", url: "https://member.bilibili.com/studio" }),
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  tabGroups: { query: async () => [], update: async () => ({}) },
  windows: { getAll: async () => [{ id: 50, focused: false, type: "normal" }] },
  debugger: {
    attach: async () => {},
    sendCommand: async (_t, method, params) => {
      if (method === "DOM.getDocument") return { root: { nodeId: 1 } };
      if (method === "DOM.querySelector") return { nodeId: 77 };
      if (method === "DOM.setFileInputFiles") {
        state.setFileCalls.push(params);
        return {};
      }
      if (method === "Runtime.evaluate") {
        const expr = String(params.expression || "");
        if (expr.includes("__getState")) return { result: { value: state } };
        if (expr.includes("fileCount")) return { result: { value: { found: true, fileCount: 1 } } };
        return { result: { value: true } };
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} },
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} } },
};
"""
        proc = self._spawn_mv3_node(harness)
        try:
            self.assertTrue(self.bridge.get_status()["client"].get("allowFileSchemeAccess"))
            page = be._ExtensionPageAdapter(self.bridge, 502, "https://member.bilibili.com/studio")
            with tempfile.TemporaryDirectory(prefix="fmu-cdp-160mb-") as tmpdir:
                size_bytes = 160 * 1024 * 1024
                big_path = _make_sparse_file(Path(tmpdir) / "movie_160mb.mp4", size_bytes)
                with mock.patch.object(be, "_build_inline_files_payload", side_effect=AssertionError("must not base64-encode when file URL access is enabled")):
                    res = page.set_input_files('[data-fmu-upload-uid="@u7"]', [str(big_path)])
                self.assertTrue(res.get("ok"))
                self.assertEqual(res.get("via"), "cdpSetFileInputFiles")
                st = self.bridge.call_rpc(
                    "evaluate",
                    {"tabId": 502, "expression": "() => '__getState'", "runtimeInit": True},
                    timeout=5.0,
                )
                self.assertEqual(len(st["setFileCalls"]), 1)
                self.assertEqual(st["setFileCalls"][0]["files"], [os.path.abspath(str(big_path))])
        finally:
            self._stop_proc(proc)

    def test_303_mv3_over_150mb_http_stream_zero_base64_when_file_urls_disabled(self) -> None:
        harness = """
const state = { streamedBytes: 0, streamedUrls: [], headHex: "", tailHex: "", inputEvents: [] };
globalThis.chrome = {
  storage: { session: { data: {}, async get(k) { return { [k]: this.data[k] }; }, async set(o) { Object.assign(this.data, o); } } },
  extension: { isAllowedFileSchemeAccess: async () => false },
  scripting: {
    executeScript: async ({ args, func }) => {
      // Minimal DOM + DataTransfer + File shim in Node, using real global fetch() against the Python HTTP stream!
      const fakeInput = {
        tagName: "INPUT",
        type: "file",
        files: [],
        dispatchEvent(ev) { state.inputEvents.push(ev.type); },
      };
      globalThis.document = {
        querySelector: (sel) => (sel.includes('@u9') ? fakeInput : null),
      };
      globalThis.Event = class Event { constructor(type) { this.type = type; } };
      globalThis.File = class File {
        constructor(parts, name, opts) {
          this.parts = parts;
          this.name = name;
          this.type = (opts && opts.type) || "";
          this.size = parts.reduce((acc, p) => acc + (p.size || p.byteLength || 0), 0);
        }
      };
      globalThis.DataTransfer = class DataTransfer {
        constructor() {
          this.files = [];
          this.items = { add: (f) => this.files.push(f) };
        }
      };
      // Wrap fetch to record URL and stream head/tail without extra copies
      const origFetch = globalThis.fetch;
      globalThis.fetch = async (url, opts) => {
        state.streamedUrls.push(url);
        const resp = await origFetch(url, opts);
        return {
          ok: resp.ok,
          status: resp.status,
          async blob() {
            let total = 0;
            let firstChunk = null;
            let lastBytes = Buffer.alloc(0);
            for await (const chunk of resp.body) {
              const buf = Buffer.from(chunk);
              if (!firstChunk && buf.length > 0) firstChunk = buf.subarray(0, 8);
              total += buf.length;
              if (buf.length >= 8) {
                lastBytes = buf.subarray(buf.length - 8);
              } else {
                lastBytes = Buffer.concat([lastBytes, buf]).subarray(-8);
              }
            }
            state.streamedBytes = total;
            state.headHex = firstChunk ? firstChunk.toString("ascii") : "";
            state.tailHex = lastBytes.toString("ascii");
            return { size: total };
          }
        };
      };
      try {
        const result = await func(...args);
        return [{ result }];
      } finally {
        globalThis.fetch = origFetch;
      }
    }
  },
  tabs: {
    query: async () => [{ id: 503, windowId: 50, groupId: -1, status: "complete", url: "https://member.bilibili.com/studio" }],
    get: async (id) => ({ id, windowId: 50, groupId: -1, status: "complete", url: "https://member.bilibili.com/studio" }),
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  tabGroups: { query: async () => [], update: async () => ({}) },
  windows: { getAll: async () => [{ id: 50, focused: false, type: "normal" }] },
  debugger: {
    attach: async () => {},
    sendCommand: async (_t, method, params) => {
      if (method === "Runtime.evaluate") {
        const expr = String(params.expression || "");
        if (expr.includes("__getState")) return { result: { value: state } };
        return { result: { value: true } };
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} },
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} } },
};
"""
        proc = self._spawn_mv3_node(harness)
        try:
            self.assertIs(self.bridge.get_status()["client"].get("allowFileSchemeAccess"), False)
            self.assertIsNone(be.MAX_CHUNKED_UPLOAD_BYTES)
            page = be._ExtensionPageAdapter(self.bridge, 503, "https://member.bilibili.com/studio")
            with tempfile.TemporaryDirectory(prefix="fmu-stream-160mb-") as tmpdir:
                size_bytes = 160 * 1024 * 1024
                big_path = _make_sparse_file(Path(tmpdir) / "stream_160mb.mp4", size_bytes, b"HEAD_160", b"TAIL_160")
                res = page.set_input_files('[data-fmu-upload-uid="@u9"]', [str(big_path)])
                self.assertTrue(res.get("ok"))
                self.assertEqual(res.get("via"), "httpStreamBlob")
                self.assertEqual(res.get("totalBytes"), size_bytes)

                st = self.bridge.call_rpc(
                    "evaluate",
                    {"tabId": 503, "expression": "() => '__getState'", "runtimeInit": True},
                    timeout=5.0,
                )
                self.assertEqual(st["streamedBytes"], size_bytes)
                self.assertEqual(st["headHex"], "HEAD_160")
                self.assertEqual(st["tailHex"], "TAIL_160")
                self.assertEqual(st["inputEvents"], ["input", "change"])

                # One-time token must be consumed and return 404 on replay
                self.assertEqual(len(st["streamedUrls"]), 1)
                with self.assertRaises(urllib.error.HTTPError) as http_err:
                    urllib.request.urlopen(st["streamedUrls"][0], timeout=3.0)
                self.assertEqual(http_err.exception.code, 404)
        finally:
            self._stop_proc(proc)

    def test_mv3_shadow_dom_upload_and_stream_timeout_chunked_fallback(self) -> None:
        """Shadow DOM <input type=file> resolves via deep lookup; stalled HTTP stream falls back to chunked upload."""
        harness = f"""
globalThis.chrome = {{
  extension: {{ isAllowedFileSchemeAccess: async () => false }},
  scripting: {{
    executeScript: async () => {{
      // Simulate stalled / blocked loopback fetch returning fetchError -> triggers chunked fallback
      return [{{ result: {{ found: true, fileCount: 0, fetchError: "AbortError: signal aborted" }} }}];
    }}
  }},
  tabs: {{
    query: async () => [{{ id: 504, windowId: 50, groupId: -1, status: "complete", url: "https://studio.youtube.com/videos/upload" }}],
    get: async (id) => ({{ id, windowId: 50, groupId: -1, status: "complete", url: "https://studio.youtube.com/videos/upload" }}),
    onRemoved: {{ addListener: () => {{}} }},
    onUpdated: {{ addListener: () => {{}} }},
  }},
  tabGroups: {{ query: async () => [], update: async () => ({{}}) }},
  windows: {{ getAll: async () => [{{ id: 50, focused: false, type: "normal" }}] }},
  debugger: {{
    attach: async () => {{}},
    sendCommand: async (_t, method, params) => {{
      if (method === "Runtime.evaluate") {{
        const expr = String(params.expression || "");
        const prevDoc = globalThis.document;
        const prevWin = globalThis.window;
        const prevDT = globalThis.DataTransfer;
        const prevFile = globalThis.File;
        const prevEvent = globalThis.Event;
        const prevBlob = globalThis.Blob;
        globalThis.__shadowEvents = globalThis.__shadowEvents || [];
        globalThis.__shadowFiles = globalThis.__shadowFiles || [];
        const shadowInput = {{
          tagName: "INPUT",
          type: "file",
          files: [],
          dispatchEvent: (ev) => globalThis.__shadowEvents.push(ev.type),
        }};
        const shadowRoot = {{
          querySelector: (sel) => (sel.includes('@u51') ? shadowInput : null),
          querySelectorAll: () => [],
        }};
        const hostEl = {{ tagName: "YTCP-UPLOADS-FILE-PICKER", shadowRoot }};
        globalThis.window = globalThis;
        globalThis.document = {{
          querySelector: () => null,
          querySelectorAll: () => [hostEl],
        }};
        globalThis.Event = class Event {{ constructor(t) {{ this.type = t; }} }};
        globalThis.Blob = class Blob {{
          constructor(parts) {{ this.parts = parts; this.size = parts.reduce((a, p) => a + (p.byteLength || p.size || 0), 0); }}
        }};
        globalThis.File = class File {{
          constructor(parts, name, opts) {{ this.parts = parts; this.name = name; this.type = (opts && opts.type) || ""; }}
        }};
        globalThis.DataTransfer = class DataTransfer {{
          constructor() {{ this.files = []; this.items = {{ add: (f) => this.files.push(f) }}; }}
        }};
        try {{
          const val = eval(expr);
          if (shadowInput.files && shadowInput.files.length) {{
            globalThis.__shadowFiles = shadowInput.files.map(f => f.name);
          }}
          if (expr.includes("__getShadowState")) {{
            return {{ result: {{ value: {{ files: globalThis.__shadowFiles, events: globalThis.__shadowEvents }} }} }};
          }}
          return {{ result: {{ value: val }} }};
        }} finally {{
          globalThis.document = prevDoc;
          globalThis.window = prevWin;
          globalThis.DataTransfer = prevDT;
          globalThis.File = prevFile;
          globalThis.Event = prevEvent;
          globalThis.Blob = prevBlob;
        }}
      }}
      return {{}};
    }},
    onDetach: {{ addListener: () => {{}} }},
    onEvent: {{ addListener: () => {{}} }},
  }},
  alarms: {{ create: () => {{}}, onAlarm: {{ addListener: () => {{}} }} }},
  runtime: {{ onInstalled: {{ addListener: () => {{}} }}, onStartup: {{ addListener: () => {{}} }} }},
}};
"""
        proc = self._spawn_mv3_node(harness)
        try:
            page = be._ExtensionPageAdapter(self.bridge, 504, "https://studio.youtube.com/videos/upload")
            with tempfile.TemporaryDirectory(prefix="fmu-shadow-up-") as tmpdir:
                # 1) Small file -> inlineDataTransfer into Shadow DOM input
                small_p = Path(tmpdir) / "small.txt"
                small_p.write_text("hello shadow", encoding="utf-8")
                res_inline = page.set_input_files('[data-fmu-upload-uid="@u51"]', [str(small_p)])
                self.assertTrue(res_inline.get("ok"))
                self.assertEqual(res_inline.get("via"), "inlineDataTransfer")

                # 2) > 25MB inline cap -> stream aborted -> chunkedDataTransfer fallback into Shadow DOM input
                p = _make_sparse_file(Path(tmpdir) / "clip.mp4", 26 * 1024 * 1024, b"SHDWHEAD", b"SHDWTAIL")
                res = page.set_input_files('[data-fmu-upload-uid="@u51"]', [str(p)])
                self.assertTrue(res.get("ok"))
                self.assertEqual(res.get("via"), "chunkedDataTransfer")
                st = self.bridge.call_rpc(
                    "evaluate",
                    {"tabId": 504, "expression": "() => '__getShadowState'", "runtimeInit": True},
                    timeout=5.0,
                )
                self.assertEqual(st["files"], ["clip.mp4"])
                self.assertIn("change", st["events"])
        finally:
            self._stop_proc(proc)


class TestEvalCompactionWaitForFastFailAndReload(unittest.TestCase):
    def test_mv3_evaluate_lost_reply_does_not_repeat_side_effect(self) -> None:
        preamble = r"""
const page = { saved: 0 };
let loseReply = "";
globalThis.chrome = {
  tabs: { onRemoved: { addListener() {} }, get: async id => ({ id, status: "complete" }) },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  debugger: {
    async attach() {},
    async sendCommand(_target, method, params) {
      if (method !== "Runtime.evaluate" || !params.expression.includes("page.")) return {};
      const value = Function("page", `return (${params.expression})`)(page);
      if (loseReply) {
        const message = loseReply;
        loseReply = "";
        throw new Error(message);
      }
      return { result: { value } };
    }
  }
};
"""
        body = r"""
const results = [];
for (const message of [
  "Execution context was destroyed, most likely because of a navigation",
  "Frame was detached",
  "Detached while handling command."
]) {
  page.saved = 0;
  loseReply = message;
  const write = await handleRpc({ id: 1, method: "evaluate", params: { tabId: 7, expression: "() => ++page.saved" } });
  const read = await handleRpc({ id: 2, method: "evaluate", params: { tabId: 7, expression: "page.saved" } });
  results.push({ message, write, read });
}
return results;
"""
        for case in run_bg_json(preamble, body):
            with self.subTest(error=case["message"]):
                self.assertEqual(case["read"], {"id": 2, "result": 1})
                self.assertNotIn("result", case["write"])
                self.assertIn("indeterminate", case["write"]["error"].lower())

    def test_large_eval_dedup_append_delta_and_diff_false_override(self) -> None:
        eng = be.BrowserEngine()
        try:
            html = (
                "<!doctype html><script>"
                "window._logs = 'line-' + 'A'.repeat(2000);"
                "</script><body>ready</body>"
            )
            url = "data:text/html," + urllib.parse.quote(html)
            base = "line-" + ("A" * 2000)
            step = {"op": "eval", "code": "return window._logs;"}

            out1 = eng.execute_batch({"mode": "headless", "session": "t_eval_cmp", "url": url, "steps": [step]})
            self.assertIn(base, out1)

            out2 = eng.execute_batch({"mode": "headless", "session": "t_eval_cmp", "steps": [step]})
            self.assertIn("= unchanged eval (", out2)
            self.assertNotIn("A" * 100, out2)

            eng.execute_batch(
                {
                    "mode": "headless",
                    "session": "t_eval_cmp",
                    "steps": [{"op": "eval", "code": "window._logs += '\\nstep 2 complete'; return 'ok';"}],
                }
            )
            out3 = eng.execute_batch({"mode": "headless", "session": "t_eval_cmp", "steps": [step]})
            self.assertIn("chars appended;", out3)
            self.assertIn("step 2 complete", out3)
            self.assertNotIn("A" * 100, out3)

            out4 = eng.execute_batch({"mode": "headless", "session": "t_eval_cmp", "diff": False, "steps": [step]})
            self.assertIn(base + "\nstep 2 complete", out4)
        finally:
            eng.shutdown()

    def test_waitfor_failon_and_terminal_404_fast_fail_and_fill_file_input(self) -> None:
        js_code = f"""
const listeners = [];
globalThis.window = globalThis;
globalThis.addEventListener = () => {{}};
globalThis.location = {{ href: "https://example.com/404", host: "example.com", hostname: "example.com", pathname: "/404" }};
globalThis.performance = {{ now: () => Date.now() }};
globalThis.MutationObserver = class {{ observe() {{}} disconnect() {{}} }};
globalThis.Element = class {{}};
globalThis.HTMLElement = class extends globalThis.Element {{}};
globalThis.HTMLInputElement = class extends globalThis.HTMLElement {{}};
const fileEl = Object.assign(new globalThis.HTMLInputElement(), {{
  tagName: "INPUT",
  type: "file",
  attrs: {{}},
  setAttribute(k, v) {{ this.attrs[k] = v; }},
  getAttribute(k) {{ return this.attrs[k] ?? null; }},
  removeAttribute(k) {{ delete this.attrs[k]; }},
  querySelectorAll() {{ return []; }},
  scrollIntoView() {{}},
  getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 100, height: 24, right: 100, bottom: 24 }}; }},
  dispatchEvent() {{}},
}});
globalThis.document = {{
  readyState: "complete",
  title: "Super.com - 422",
  body: {{ innerText: "Unprocessable Entity — Login Required", children: [], querySelectorAll: () => [] }},
  documentElement: {{ clientWidth: 1280, clientHeight: 800, querySelectorAll: () => [] }},
  querySelector: (s) => (s === "input[type='file']" ? fileEl : null),
  querySelectorAll: (s) => (s === "input[type='file']" ? [fileEl] : []),
  getElementById: () => null,
  addEventListener: () => {{}},
}};
globalThis.getComputedStyle = () => ({{ display: "block", visibility: "visible", opacity: "1", position: "static" }});
{be.IN_PAGE_RUNTIME_JS}
(async () => {{
  const t0 = Date.now();
  const rFailOn = await window.__fmu.executeBatch({{
    steps: [{{ op: "waitFor", text: "Choose your room", failOn: ["Login Required", "422"], timeoutMs: 8000 }}],
    skipSnapshot: true,
  }});
  const failOnMs = Date.now() - t0;

  const t1 = Date.now();
  const r404 = await window.__fmu.executeBatch({{
    steps: [{{ op: "waitFor", text: "Choose your room", timeoutMs: 8000 }}],
    skipSnapshot: true,
  }});
  const err404Ms = Date.now() - t1;

  const rFillFile = await window.__fmu.executeBatch({{
    steps: [{{ op: "fill", selector: "input[type='file']", value: "/tmp/demo.zip" }}],
    skipSnapshot: true,
  }});

  console.log(JSON.stringify({{
    failOnMs,
    failOnErrors: rFailOn.errors,
    err404Ms,
    err404Errors: r404.errors,
    fillFileEscs: rFillFile.escalations,
    fillFileErrors: rFillFile.errors,
    uploadUid: fileEl.attrs["data-fmu-upload-uid"] || null,
  }}));
}})();
"""
        res = subprocess.run(["node", "-e", js_code], capture_output=True, text=True, timeout=15, check=True)
        out = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertLess(out["failOnMs"], 1000)
        self.assertTrue(any("failOn matched" in e for e in out["failOnErrors"]), out["failOnErrors"])
        self.assertLess(out["err404Ms"], 2500)
        self.assertTrue(any("error page detected" in e for e in out["err404Errors"]), out["err404Errors"])
        self.assertEqual(out["fillFileErrors"], [])
        self.assertTrue(any(e.get("reason") == "file_input" for e in out["fillFileEscs"]), out["fillFileEscs"])
        self.assertTrue(bool(out["uploadUid"]))

    def test_waitfor_regex_cjk_login_redirect_and_waitfor_eval_change(self) -> None:
        js_code = f"""
globalThis.window = globalThis;
globalThis.addEventListener = () => {{}};
globalThis.location = {{
  href: "https://www.tencentcloud.com/account/login?next=/edgeone",
  host: "www.tencentcloud.com",
  hostname: "www.tencentcloud.com",
  pathname: "/account/login",
}};
globalThis.performance = {{ now: () => Date.now() }};
globalThis.MutationObserver = class {{ observe() {{}} disconnect() {{}} }};
globalThis.Element = class {{}};
globalThis.HTMLElement = class extends globalThis.Element {{}};
globalThis.HTMLInputElement = class extends globalThis.HTMLElement {{}};
globalThis.document = {{
  readyState: "complete",
  title: "Log in - Tencent Cloud",
  body: {{ innerText: "工具反饋 · 精選留言 · Log in", children: [], querySelectorAll: () => [] }},
  documentElement: {{ clientWidth: 1280, clientHeight: 800, querySelectorAll: () => [] }},
  querySelector: () => null,
  querySelectorAll: () => [],
  getElementById: () => null,
  addEventListener: () => {{}},
}};
globalThis.getComputedStyle = () => ({{ display: "block", visibility: "visible", opacity: "1", position: "static" }});
globalThis._counter = 0;
{be.IN_PAGE_RUNTIME_JS}
(async () => {{
  const rCjk = await window.__fmu.executeBatch({{
    steps: [{{ op: "waitFor", text: "工具反馈", timeoutMs: 2000 }}],
    skipSnapshot: true,
  }});
  const rRegex = await window.__fmu.executeBatch({{
    steps: [{{ op: "waitFor", text: "/置[顶頂]|精[选選]留言/i", timeoutMs: 2000 }}],
    skipSnapshot: true,
  }});
  const tLogin0 = Date.now();
  const rLogin = await window.__fmu.executeBatch({{
    intendedUrl: "https://console.tencentcloud.com/edgeone/makers",
    steps: [{{ op: "waitFor", text: "Production", timeoutMs: 8000 }}],
    skipSnapshot: true,
  }});
  const loginMs = Date.now() - tLogin0;
  setTimeout(() => {{ globalThis._counter = 1; }}, 80);
  const rEval = await window.__fmu.executeBatch({{
    steps: [{{ op: "waitFor", js: "return window._counter >= 1 ? 'READY_' + window._counter : false;", intervalMs: 50, timeoutMs: 2000 }}],
    skipSnapshot: true,
  }});
  setTimeout(() => {{ globalThis._counter = 2; }}, 80);
  const rChange = await window.__fmu.executeBatch({{
    steps: [{{ op: "waitFor", changeJs: "return 'v' + window._counter;", intervalMs: 50, timeoutMs: 2000 }}],
    skipSnapshot: true,
  }});
  const rCspWait = await window.__fmu.executeBatch({{
    strictCsp: true,
    steps: [{{ op: "waitFor", changeJs: "return window._counter;", intervalMs: 60, timeoutMs: 3000 }}],
    skipSnapshot: true,
  }});
  console.log(JSON.stringify({{
    cjkErrors: rCjk.errors,
    regexErrors: rRegex.errors,
    loginMs,
    loginErrors: rLogin.errors,
    evalErrors: rEval.errors,
    evalOuts: rEval.evalOutputs,
    changeErrors: rChange.errors,
    changeOuts: rChange.evalOutputs,
    cspEscs: rCspWait.escalations,
  }}));
}})();
"""
        res = subprocess.run(["node", "-e", js_code], capture_output=True, text=True, timeout=15, check=True)
        out = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(out["cjkErrors"], [])
        self.assertEqual(out["regexErrors"], [])
        self.assertLess(out["loginMs"], 2500)
        self.assertTrue(any("unexpected login redirect detected" in e for e in out["loginErrors"]), out["loginErrors"])
        self.assertEqual(out["evalErrors"], [])
        self.assertTrue(any(s.startswith("READY_") for s in out["evalOuts"]), out["evalOuts"])
        self.assertEqual(out["changeErrors"], [])
        self.assertTrue(any(s.startswith("v") for s in out["changeOuts"]), out["changeOuts"])
        self.assertTrue(any(e.get("reason") == "wait_eval_csp" and e.get("change") is True for e in out["cspEscs"]), out["cspEscs"])

    def test_mv3_on_demand_fetch_and_wait_eval_csp_polling(self) -> None:
        preamble = r"""
const cdpMethods = [];
let pollStep = 0;
globalThis.WebSocket = class {
  static OPEN = 1;
  static CONNECTING = 0;
  constructor() { this.readyState = 1; }
  send() {}
  close() {}
};
globalThis.chrome = {
  tabs: {
    get: async (id) => ({ id, windowId: 1, groupId: -1, status: "complete", url: "https://colab.research.google.com/drive/1" }),
    query: async () => [],
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  tabGroups: { query: async () => [], update: async () => ({}) },
  windows: { getAll: async () => [{ id: 1, focused: false, type: "normal" }] },
  downloads: { setUiOptions: async () => ({}), onCreated: { addListener: () => {} }, onDeterminingFilename: { addListener: () => {} }, onChanged: { addListener: () => {} } },
  debugger: {
    attach: async () => {},
    sendCommand: async (_t, method, params) => {
      cdpMethods.push(method);
      if (method === "Runtime.evaluate") {
        const expr = String((params && params.expression) || "");
        if (expr === "1") return { result: { value: 1 } };
        if (expr.startsWith("window.__fmu.executeBatch(")) {
          return {
            result: {
              value: {
                url: "https://colab.research.google.com/drive/1",
                title: "Colab",
                crc: "1111",
                seq: 1,
                count: 0,
                errors: [],
                evalOutputs: [],
                rawEvalValues: [],
                escalations: [{ step: 1, reason: "wait_eval_csp", code: "return window._log;", change: true, timeoutMs: 2000, intervalMs: 50, desc: "js change" }],
                lines: [],
                timings: { execMs: 1, settleMs: 0, snapMs: 0, totalInPageMs: 1 }
              }
            }
          };
        }
        if (expr.includes("__fmuRun")) {
          pollStep += 1;
          const v = pollStep >= 3 ? "epoch-2-done" : "epoch-1";
          return { result: { value: { __fmuEvalBox: true, hasValue: true, text: v, raw: v } } };
        }
        return { result: { value: true } };
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} },
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { getManifest: () => ({ version: "0.5.13" }), onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} } },
};
"""
        body = r"""
(async () => {
  extState.ws = new WebSocket();
  await ensureDebuggerAndFocusEmulation(801);
  const fetchAfterIdleAttach = cdpMethods.includes("Fetch.enable");
  beginAgentDownloadAction(801, "https://colab.research.google.com/drive/1");
  await new Promise(r => setTimeout(r, 20));
  const fetchDuringAction = cdpMethods.includes("Fetch.enable");
  endAgentDownloadAction(0);
  await new Promise(r => setTimeout(r, 20));
  const fetchDisabledAfterIdle = cdpMethods.includes("Fetch.disable");

  const rpcRes = await handleRpc({
    id: 1,
    method: "executeBatch",
    params: {
      tabId: 801,
      runtimeVersion: "0.5.13",
      batchReq: { steps: [{ op: "waitFor", changeJs: "return window._log;", timeoutMs: 2000, intervalMs: 50 }], skipSnapshot: true }
    }
  });
  console.log("OUT:" + JSON.stringify({
    fetchAfterIdleAttach,
    fetchDuringAction,
    fetchDisabledAfterIdle,
    evalOutputs: rpcRes.result.evalOutputs,
    errors: rpcRes.result.errors,
    pollStep,
  }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""
        proc = run_bg_node(preamble, body, timeout=15, check=True)
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("OUT:")][-1]
        out = json.loads(line[4:])
        self.assertFalse(out["fetchAfterIdleAttach"])
        self.assertTrue(out["fetchDuringAction"])
        self.assertTrue(out["fetchDisabledAfterIdle"])
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["evalOutputs"], ["epoch-2-done"])
        self.assertGreaterEqual(out["pollStep"], 3)

    def test_set_input_files_on_tab_survives_spa_unmount_after_cdp_change(self) -> None:
        preamble = r"""
let mounted = true;
const changeListeners = [];
const pageWindow = {};
const inputEl = {
  tagName: "INPUT",
  type: "file",
  files: [],
  addEventListener: (ev, fn) => { if (ev === "change") changeListeners.push(fn); },
  removeEventListener: (ev, fn) => {
    const index = changeListeners.indexOf(fn);
    if (index >= 0) changeListeners.splice(index, 1);
  },
  dispatchEvent: () => true,
};
const pageDoc = {
  querySelector: (sel) => (mounted && sel.includes("@u51") ? inputEl : null),
  querySelectorAll: () => [],
};
globalThis.WebSocket = class {
  static OPEN = 1;
  static CONNECTING = 0;
  constructor() { this.readyState = 1; }
  send() {}
  close() {}
};
globalThis.chrome = {
  extension: { isAllowedFileSchemeAccess: async () => true },
  tabs: {
    get: async (id) => ({ id, windowId: 1, groupId: -1, status: "complete", url: "https://studio.youtube.com/videos/upload" }),
    query: async () => [],
    onRemoved: { addListener: () => {} },
    onUpdated: { addListener: () => {} },
  },
  tabGroups: { query: async () => [], update: async () => ({}) },
  windows: { getAll: async () => [{ id: 1, focused: false, type: "normal" }] },
  downloads: { setUiOptions: async () => ({}), onCreated: { addListener: () => {} }, onDeterminingFilename: { addListener: () => {} }, onChanged: { addListener: () => {} } },
  debugger: {
    attach: async () => {},
    sendCommand: async (_t, method, params) => {
      if (method === "DOM.getDocument") return { root: { nodeId: 1 } };
      if (method === "DOM.querySelector") return { nodeId: mounted ? 42 : 0 };
      if (method === "DOM.setFileInputFiles") {
        // Simulate SPA change handler synchronously unmounting the <input type="file">
        for (const fn of changeListeners.splice(0)) fn();
        mounted = false;
        return {};
      }
      if (method === "Runtime.evaluate") {
        const expr = String((params && params.expression) || "");
        if (expr === "1") return { result: { value: 1 } };
        const fn = new Function("window", "document", `return (${expr});`);
        return { result: { value: fn(pageWindow, pageDoc) } };
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} },
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { getManifest: () => ({ version: "0.5.13" }), onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} } },
};
"""
        body = r"""
(async () => {
  const res = await setInputFilesOnTab(801, '[data-fmu-upload-uid="@u51"]', ["/tmp/video.mp4"]);
  console.log("OUT:" + JSON.stringify({ res, mounted, remainingKeys: Object.keys(pageWindow) }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""
        proc = run_bg_node(preamble, body, timeout=15, check=True)
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("OUT:")][-1]
        out = json.loads(line[4:])
        self.assertTrue(out["res"]["ok"], out)
        self.assertEqual(out["res"]["via"], "cdpSetFileInputFiles")
        self.assertTrue(out["res"]["clearedByPage"])
        self.assertFalse(out["mounted"])
        self.assertEqual(out["remainingKeys"], [])

    def test_execute_batch_preserves_multiple_upload_uids_in_one_batch(self) -> None:
        js_code = f"""
globalThis.window = globalThis;
globalThis.addEventListener = () => {{}};
globalThis.location = {{ href: "https://example.com/upload", host: "example.com", hostname: "example.com", pathname: "/upload" }};
globalThis.performance = {{ now: () => Date.now() }};
globalThis.MutationObserver = class {{ observe() {{}} disconnect() {{}} }};
globalThis.Element = class {{}};
globalThis.HTMLElement = class extends globalThis.Element {{}};
globalThis.HTMLInputElement = class extends globalThis.HTMLElement {{}};
function makeFileInput(id) {{
  const attrs = {{ id, type: "file" }};
  const el = Object.assign(new globalThis.HTMLInputElement(), {{
    tagName: "INPUT",
    nodeType: 1,
    id,
    type: "file",
    attrs,
    children: [],
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    setAttribute: (k, v) => {{ attrs[k] = String(v); }},
    removeAttribute: (k) => {{ delete attrs[k]; }},
    hasAttribute: (k) => (k in attrs),
    matches: (s) => s === "#" + id || s === "input[type='file']",
    querySelectorAll: () => [],
    closest: () => null,
    scrollIntoView: () => {{}},
    focus: () => {{}},
    getBoundingClientRect: () => ({{ left: 10, top: 10, width: 100, height: 30, right: 110, bottom: 40 }}),
  }});
  return el;
}}
const f1 = makeFileInput("file1");
const f2 = makeFileInput("file2");
const allInputs = [f1, f2];
globalThis.document = {{
  readyState: "complete",
  title: "Multi Upload",
  body: {{ innerText: "Upload files", children: allInputs, querySelectorAll: () => allInputs }},
  documentElement: {{ clientWidth: 1280, clientHeight: 800, querySelectorAll: () => allInputs }},
  querySelector: (sel) => (sel === "#file1" ? f1 : sel === "#file2" ? f2 : null),
  querySelectorAll: (sel) => {{
    if (sel === "[data-fmu-upload-uid]") return allInputs.filter(e => e.hasAttribute("data-fmu-upload-uid"));
    if (sel === "#file1") return [f1];
    if (sel === "#file2") return [f2];
    if (sel === "*") return allInputs;
    return [];
  }},
  getElementById: (id) => (id === "file1" ? f1 : id === "file2" ? f2 : null),
  addEventListener: () => {{}},
}};
globalThis.getComputedStyle = () => ({{ display: "block", visibility: "visible", opacity: "1", position: "static" }});
{be.IN_PAGE_RUNTIME_JS}
(async () => {{
  const res = await window.__fmu.executeBatch({{
    steps: [
      {{ op: "fill", selector: "#file1", value: "/tmp/a.png" }},
      {{ op: "fill", selector: "#file2", value: "/tmp/b.png" }},
    ],
    skipSnapshot: true,
  }});
  console.log(JSON.stringify({{
    errors: res.errors,
    escalations: res.escalations,
    u1: f1.getAttribute("data-fmu-upload-uid"),
    u2: f2.getAttribute("data-fmu-upload-uid"),
  }}));
}})();
"""
        res = subprocess.run(["node", "-e", js_code], capture_output=True, text=True, timeout=15, check=True)
        out = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertEqual(out["errors"], [])
        self.assertEqual(len(out["escalations"]), 2)
        self.assertTrue(bool(out["u1"]), out)
        self.assertTrue(bool(out["u2"]), out)
        self.assertNotEqual(out["u1"], out["u2"])


if __name__ == "__main__":
    unittest.main()
