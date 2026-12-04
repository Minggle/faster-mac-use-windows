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

    def test_303_detached_js_file_input_fails_loudly_without_touching_unrelated_inputs(self) -> None:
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
    function triggerDetachedChooser() {
      const inp = document.createElement('input');
      inp.type = 'file';
      inp.accept = '.srt,.vtt';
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

                # 1. Dialog modal detached JS file input must fail loudly and leave unrelated inputs untouched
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
                self.assertIn("! errors:", sub_out)
                self.assertIn("detached JS file input", sub_out)
                self.assertIn("Refusing to fall back to an unrelated page input[type=\"file\"]", sub_out)
                self.assertIn('"video":"VIDEO_EMPTY"', sub_out)
                self.assertIn('"cover":"COVER_EMPTY"', sub_out)
                self.assertIn('"videoCount":0', sub_out)
                self.assertIn('"coverCount":0', sub_out)

                # 2. Fixed-position modal without role="dialog" must also fail loudly
                cap_out = self.rt.execute(
                    {
                        "code": (
                            f"await t.upload('Upload Caption', {str(srt_path)!r});\n"
                            "return await t.eval(\"document.getElementById('main-video-file').files.length\");"
                        )
                    }
                )
                self.assertIn("! errors:", cap_out)
                self.assertIn("detached JS file input", cap_out)
                self.assertTrue(cap_out.rstrip().endswith("\n0"), cap_out)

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
        bg_js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8").replace(
            "ws://127.0.0.1:19222/ext", f"ws://127.0.0.1:{self.bridge.port}/ext"
        )
        script = f"{harness_js}\n{bg_js}\nsetInterval(() => {{}}, 1000);\n"
        proc = subprocess.Popen(
            ["node", "-e", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertTrue(self.bridge.wait_connected(timeout=4.0), "Node MV3 mock failed to connect")
        return proc

    @staticmethod
    def _stop_proc(proc: subprocess.Popen[str]) -> None:
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except Exception:
            proc.kill()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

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


if __name__ == "__main__":
    unittest.main()
