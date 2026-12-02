# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Focused regression tests for cleaner-audit bundles #167-#171."""

from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

BG_JS_PATH = ROOT / "extension" / "background.js"


def _run_bg_node_script(preamble: str, body: str) -> dict[str, Any]:
    bg_js = BG_JS_PATH.read_text(encoding="utf-8")
    script = f"""
{preamble}
{bg_js}
(async () => {{
{body}
}})().then((res) => {{
  process.stdout.write(JSON.stringify(res));
  process.exit(0);
}}).catch((err) => {{
  process.stderr.write(String((err && err.stack) || err));
  process.exit(1);
}});
"""
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestAuditFixes167BackgroundJs(unittest.TestCase):
    def test_167_claims_use_session_storage_only_and_csp_uses_local(self) -> None:
        preamble = r"""
const localStore = {
  fmuAgentTabClaims: { "99": { owner: "stale:1:1:old", opened: true, agent: "old" } },
  fmuStrictCspHosts: ["persisted.example"]
};
const sessionStore = {};
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: {
    local: {
      async get(k) { return { [k]: localStore[k] }; },
      async set(o) { Object.assign(localStore, o); }
    },
    session: {
      async get(k) { return { [k]: sessionStore[k] }; },
      async set(o) { Object.assign(sessionStore, o); }
    }
  },
  tabs: {
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
await loadAgentTabClaims();
const hydratedStale = agentTabClaims.has(99);
await claimTab(101, "codex:1:2:/repo", true, "codex1");
await loadStrictCspHosts();
await rememberStrictCspHost("strict.example");
return {
  hydratedStale,
  sessionClaims: sessionStore.fmuAgentTabClaims || null,
  localClaimsStillOnlyStale: Object.keys(localStore.fmuAgentTabClaims || {}),
  localCspHosts: localStore.fmuStrictCspHosts || [],
  sessionCspHosts: sessionStore.fmuStrictCspHosts || null
};
"""
        res = _run_bg_node_script(preamble, body)
        self.assertFalse(res["hydratedStale"])
        self.assertIn("101", res["sessionClaims"])
        self.assertEqual(res["localClaimsStillOnlyStale"], ["99"])
        self.assertEqual(sorted(res["localCspHosts"]), ["persisted.example", "strict.example"])
        self.assertIsNone(res["sessionCspHosts"])

    def test_167_ensure_agent_group_serializes_parallel_calls(self) -> None:
        preamble = r"""
let nextGroupId = 500;
const groups = [];
const groupCalls = [];
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: {
    async group(opts) {
      groupCalls.push({ tabIds: opts.tabIds, groupId: opts.groupId ?? null });
      await new Promise(r => setTimeout(r, 15));
      if (opts.groupId !== undefined) {
        return opts.groupId;
      }
      const gid = nextGroupId++;
      groups.push({ id: gid, windowId: 10, title: "", color: "grey", collapsed: false });
      return gid;
    },
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  tabGroups: {
    async get(gid) {
      const g = groups.find(x => x.id === gid);
      if (!g) throw new Error("missing");
      return g;
    },
    async query(q) {
      return groups.filter(g => (!q.title || g.title === q.title) && (q.windowId === undefined || g.windowId === q.windowId));
    },
    async update(gid, opts) {
      await new Promise(r => setTimeout(r, 10));
      const g = groups.find(x => x.id === gid);
      if (g) Object.assign(g, opts);
      return g;
    }
  },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
const gids = await Promise.all([
  ensureAgentGroup(1, "Agent", "blue", 10),
  ensureAgentGroup(2, "Agent", "blue", 10),
  ensureAgentGroup(3, "Agent", "blue", 10)
]);
return { gids, groupCount: groups.length, groupCalls };
"""
        res = _run_bg_node_script(preamble, body)
        self.assertEqual(res["groupCount"], 1)
        self.assertEqual(res["gids"], [500, 500, 500])
        created = [c for c in res["groupCalls"] if c["groupId"] is None]
        reused = [c for c in res["groupCalls"] if c["groupId"] == 500]
        self.assertEqual(len(created), 1)
        self.assertEqual(len(reused), 2)

    def test_167_wait_for_tab_load_waits_past_stale_prev_url(self) -> None:
        preamble = r"""
let navPoll = 0;
let reloadPoll = 0;
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: {
    async get(tabId) {
      if (tabId === 10) {
        navPoll += 1;
        if (navPoll <= 2) return { id: 10, status: "complete", url: "https://shop.example/old", pendingUrl: "" };
        if (navPoll === 3) return { id: 10, status: "loading", url: "https://shop.example/old", pendingUrl: "https://shop.example/new" };
        return { id: 10, status: "complete", url: "https://shop.example/new", pendingUrl: "" };
      }
      reloadPoll += 1;
      if (reloadPoll <= 2) return { id: 11, status: "complete", url: "https://shop.example/same", pendingUrl: "" };
      if (reloadPoll === 3) return { id: 11, status: "loading", url: "https://shop.example/same", pendingUrl: "" };
      return { id: 11, status: "complete", url: "https://shop.example/same", pendingUrl: "" };
    },
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
await waitForTabLoad(10, 4000, "https://shop.example/new", "https://shop.example/old");
await waitForTabLoad(11, 4000, "https://shop.example/same", "https://shop.example/same");
return { navPoll, reloadPoll };
"""
        res = _run_bg_node_script(preamble, body)
        self.assertGreaterEqual(res["navPoll"], 4)
        self.assertGreaterEqual(res["reloadPoll"], 4)

    def test_167_screencast_and_preview_overlap_fencing(self) -> None:
        preamble = r"""
const cmds = [];
const wsSent = [];
const mkDeferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const deferredAttach = {};
const deferredShot = {};
let failAttachTab = null;
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: {
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  debugger: {
    async attach(target) {
      if (target.tabId === failAttachTab) throw new Error("Cannot attach to restricted tab");
      if (deferredAttach[target.tabId]) await deferredAttach[target.tabId].promise;
      return {};
    },
    async sendCommand(target, method, params) {
      cmds.push({ tabId: target.tabId, method });
      if (method === "Page.captureScreenshot") {
        if (deferredShot[target.tabId]) await deferredShot[target.tabId].promise;
        return { data: "J".repeat(80) + "_" + target.tabId };
      }
      if (method === "Page.getLayoutMetrics") {
        return { cssVisualViewport: { pageX: 0, pageY: 0, clientWidth: 1200, clientHeight: 800 } };
      }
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
ws = { readyState: 1, send: (d) => wsSent.push(JSON.parse(d)) };

// 1. Failing attach on tab 302 must stop orphaned active screencast on tab 301
await startLiveScreencast(301);
failAttachTab = 302;
await startLiveScreencast(302);
failAttachTab = null;
const afterFailActive = activeScreencastTabId;
const stopped301 = cmds.some(c => c.tabId === 301 && c.method === "Page.stopScreencast");

// 2. stopLiveScreencast(401) must NOT cancel pending startLiveScreencast(402)
cmds.length = 0;
await startLiveScreencast(401);
deferredAttach[402] = mkDeferred();
const p402 = startLiveScreencast(402);
const pStop401 = stopLiveScreencast(401);
deferredAttach[402].resolve();
await Promise.all([p402, pStop401]);
const afterSwitchActive = activeScreencastTabId;

// 3. Overlapping async preview for tab 501 superseded by tab 502 must not send stale 501 frame
wsSent.length = 0;
deferredShot[501] = mkDeferred();
scheduleAsyncPreviewPush(501, 5);
await new Promise(r => setTimeout(r, 20));
scheduleAsyncPreviewPush(502, 5);
await new Promise(r => setTimeout(r, 30));
deferredShot[501].resolve();
await new Promise(r => setTimeout(r, 20));
const previewTabIds = wsSent.filter(m => m.type === "screencastFrame").map(m => m.tabId);

return { afterFailActive, stopped301, afterSwitchActive, previewTabIds };
"""
        res = _run_bg_node_script(preamble, body)
        self.assertIsNone(res["afterFailActive"])
        self.assertTrue(res["stopped301"])
        self.assertEqual(res["afterSwitchActive"], 402)
        self.assertEqual(res["previewTabIds"], [502])


class TestAuditFixes168CdpAndIframe(unittest.TestCase):
    def test_168_dispatch_cdp_text_keys_unicode_and_crlf(self) -> None:
        preamble = r"""
const events = [];
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: {
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  debugger: {
    async attach() { return {}; },
    async sendCommand(_t, method, params) {
      if (method === "Input.dispatchKeyEvent" || method === "Input.insertText") {
        events.push({ method, type: params.type || null, key: params.key || null, text: params.text || null });
      }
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
await dispatchCdpTextKeys(77, "A🚀\r\nB\nC");
return { events };
"""
        res = _run_bg_node_script(preamble, body)
        events = res["events"]
        insert_texts = [e["text"] for e in events if e["method"] == "Input.insertText"]
        self.assertEqual(insert_texts, ["🚀"])
        enter_downs = [e for e in events if e["method"] == "Input.dispatchKeyEvent" and e["type"] == "keyDown" and e["key"] == "Enter"]
        self.assertEqual(len(enter_downs), 2)

    def test_168_python_dispatch_cdp_text_keys_normalizes_crlf(self) -> None:
        from fmu.browser_engine import BrowserEngine

        sent: list[tuple[str, dict[str, Any]]] = []
        sess = mock.Mock()
        sess._raw_cdp.send.side_effect = lambda method, params: sent.append((method, params))
        eng = BrowserEngine()
        eng._dispatch_cdp_text_keys(sess, "a\r\n🚀\nb")
        enter_downs = [p for m, p in sent if m == "Input.dispatchKeyEvent" and p.get("type") == "keyDown" and p.get("key") == "Enter"]
        inserts = [p["text"] for m, p in sent if m == "Input.insertText"]
        self.assertEqual(len(enter_downs), 2)
        self.assertEqual(inserts, ["🚀"])

    def test_168_probe_iframe_strict_origin_name_index_and_no_unrelated_fallback(self) -> None:
        preamble = r"""
globalThis.__tabUrl = "https://shop.example/checkout";
globalThis.__mockFrames = [];
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 3; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: {
    async get(tabId) { return { id: tabId, url: globalThis.__tabUrl }; },
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  scripting: {
    async executeScript({ target, args, func }) {
      const arg = args[0];
      const frames = target.allFrames
        ? globalThis.__mockFrames
        : globalThis.__mockFrames.filter(f =>
            (target.documentIds && target.documentIds.includes(f.documentId))
            || (target.frameIds && target.frameIds.includes(f.frameId))
          );
      const out = [];
      for (const f of frames) {
        const el = {
          tagName: "INPUT",
          type: "text",
          disabled: false,
          readOnly: false,
          value: "",
          isConnected: true,
          getBoundingClientRect: () => ({ width: 100, height: 24 }),
          focus: () => {},
          select: () => {},
          dispatchEvent: () => true
        };
        const winObj = {
          location: { href: f.href },
          name: f.name || "",
          getComputedStyle: () => ({ display: "block", visibility: "visible" })
        };
        const topObj = { length: Math.max(0, (f.frameIndex ?? -1) + 1) };
        if (f.frameIndex >= 0) topObj[f.frameIndex] = winObj;
        winObj.top = topObj;
        winObj.parent = f.frameIndex >= 0 ? topObj : { nested: true };
        const docObj = {
          activeElement: f.hasFocus ? el : null,
          hasFocus: () => Boolean(f.hasFocus),
          querySelectorAll: () => [el]
        };
        const prevWin = globalThis.window, prevDoc = globalThis.document, prevLoc = globalThis.location;
        globalThis.window = winObj; globalThis.document = docObj; globalThis.location = winObj.location;
        let res = null;
        try { res = func(arg); } finally { globalThis.window = prevWin; globalThis.document = prevDoc; globalThis.location = prevLoc; }
        out.push({ frameId: f.frameId, documentId: f.documentId, result: res });
      }
      return out;
    }
  },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
// 1. Relative frameSrc resolves against top-level tab URL (shop.example), rejecting evil.example
globalThis.__mockFrames = [
  { frameId: 1, documentId: "d1", href: "https://evil.example/card", name: "", frameIndex: 0, hasFocus: true },
  { frameId: 2, documentId: "d2", href: "https://shop.example/card", name: "", frameIndex: 1, hasFocus: false }
];
const relResolved = await probeAndPrepIframeInTab(1, { action: "probe", frameSrc: "/card" });

// 2. Relative frameSrc with no tab URL cannot match evil.example via curHref fallback
globalThis.__tabUrl = "";
globalThis.__mockFrames = [
  { frameId: 1, documentId: "d1", href: "https://evil.example/card", name: "", frameIndex: 0, hasFocus: true }
];
const relNoOrigin = await probeAndPrepIframeInTab(1, { action: "probe", frameSrc: "/card" });

// 3. Mismatched frameName is rejected even when frameSrc matches
globalThis.__tabUrl = "https://shop.example/checkout";
globalThis.__mockFrames = [
  { frameId: 3, documentId: "d3", href: "https://pay.example/card", name: "other-frame", frameIndex: 0, hasFocus: true }
];
const badNameWithSrc = await probeAndPrepIframeInTab(1, { action: "probe", frameSrc: "https://pay.example/card", frameName: "secure-pan" });
const badNameNoSrc = await probeAndPrepIframeInTab(1, { action: "probe", frameName: "secure-pan" });

// 4. Strict frameIndex when frameSrc & frameName are empty
globalThis.__mockFrames = [
  { frameId: 4, documentId: "d4", href: "about:srcdoc", name: "", frameIndex: 0, hasFocus: true }
];
const wrongIdx = await probeAndPrepIframeInTab(1, { action: "probe", frameIndex: 2 });
const rightIdx = await probeAndPrepIframeInTab(1, { action: "probe", frameIndex: 0 });

// 5. No selectors at all never falls back to unrelated editable iframe
const noSelectors = await probeAndPrepIframeInTab(1, { action: "probe", frameSrc: "", frameName: "", frameIndex: -1 });

return { relResolved, relNoOrigin, badNameWithSrc, badNameNoSrc, wrongIdx, rightIdx, noSelectors };
"""
        res = _run_bg_node_script(preamble, body)
        self.assertTrue(res["relResolved"]["matched"])
        self.assertEqual(res["relResolved"]["frameId"], 2)
        self.assertFalse(res["relNoOrigin"]["matched"])
        self.assertFalse(res["badNameWithSrc"]["matched"])
        self.assertFalse(res["badNameNoSrc"]["matched"])
        self.assertFalse(res["wrongIdx"]["matched"])
        self.assertTrue(res["rightIdx"]["matched"])
        self.assertEqual(res["rightIdx"]["frameId"], 4)
        self.assertFalse(res["noSelectors"]["matched"])

    def test_168_measure_iframe_src_resolves_relative_url_in_runtime_js(self) -> None:
        from fmu.browser_engine import IN_PAGE_RUNTIME_JS

        self.assertIn("function resolveIframeSrc(el)", IN_PAGE_RUNTIME_JS)
        self.assertIn("frameSrc: resolveIframeSrc(el)", IN_PAGE_RUNTIME_JS)


class TestAuditFixes169MacEngine(unittest.TestCase):
    def test_169_engage_and_clear_stop_raise_when_both_file_and_rpc_fail(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            # Directory path forces write_text and unlink to raise IsADirectoryError (OSError)
            dir_as_stop = Path(tmp) / "not-a-file"
            dir_as_stop.mkdir()
            with (
                mock.patch.dict(os.environ, {"FMU_STOP_FILE": str(dir_as_stop)}),
                mock.patch.object(mac_engine.MacNativeEngine, "execute", side_effect=OSError("daemon down")),
            ):
                with self.assertRaisesRegex(RuntimeError, "Failed to engage stop"):
                    mac_engine.engage_user_stop()
                with self.assertRaisesRegex(RuntimeError, "Failed to clear stop"):
                    mac_engine.clear_user_stop()

            # When file succeeds and RPC fails, fallback status string is still returned
            good_stop = Path(tmp) / "stop.json"
            with (
                mock.patch.dict(os.environ, {"FMU_STOP_FILE": str(good_stop)}),
                mock.patch.object(mac_engine.MacNativeEngine, "execute", side_effect=OSError("daemon down")),
            ):
                stopped = mac_engine.engage_user_stop()
                self.assertIn("stopped=true", stopped)
                self.assertTrue(good_stop.exists())
                resumed = mac_engine.clear_user_stop()
                self.assertIn("stopped=false", resumed)
                self.assertFalse(good_stop.exists())

    def test_169_atomic_copy_replaces_inode(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "new-bin"
            dst = Path(tmp) / "cached-bin"
            src.write_bytes(b"new-macho-bytes")
            dst.write_bytes(b"old-macho-bytes")
            old_ino = dst.stat().st_ino
            # Keep an open fd to the old inode so the OS cannot reuse old_ino immediately
            with dst.open("rb"):
                mac_engine._atomic_copy_binary(src, dst)
                new_ino = dst.stat().st_ino
            self.assertNotEqual(old_ino, new_ino)
            self.assertEqual(dst.read_bytes(), b"new-macho-bytes")

    def test_169_pkill_pattern_anchored_and_escaped(self) -> None:
        from fmu.mac_engine import _pkill_daemon_pattern

        pat = _pkill_daemon_pattern("/tmp/fmu-ax.sock")
        self.assertIsNotNone(re.search(pat, "/Users/lfan/bin/fmu-ax --daemon /tmp/fmu-ax.sock"))
        self.assertIsNotNone(re.search(pat, "fmu-ax --daemon /tmp/fmu-ax.sock"))
        self.assertIsNone(re.search(pat, "/Users/lfan/bin/fmu-ax --daemon /tmp/fmu-ax.sock2"))
        self.assertIsNone(re.search(pat, "/Users/lfan/bin/fmu-ax --daemon /tmp/fmu-axXsock"))
        self.assertIsNone(re.search(pat, "/Users/lfan/bin/other-fmu-ax --daemon /tmp/fmu-ax.sock"))

    def test_169_ensure_daemon_uses_flock_lock_file(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "ax.sock"
            fake_bin = Path(tmp) / "fmu-ax"
            fake_bin.write_bytes(b"#!/bin/sh\n")
            lock_path = Path(f"{sock_path}.boot.lock")
            identity = f"{fake_bin.resolve()}:{fake_bin.stat().st_mtime_ns}"
            Path(f"{sock_path}.bin").write_text(identity, encoding="utf-8")

            entered = threading.Event()
            finished = threading.Event()

            with open(lock_path, "a+", encoding="utf-8") as holder:
                fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
                eng = mac_engine.MacNativeEngine(socket_path=str(sock_path))

                def _worker() -> None:
                    entered.set()
                    with (
                        mock.patch.object(mac_engine, "_resolve_ax_binary", return_value=fake_bin),
                        mock.patch.object(eng, "_can_connect", return_value=True),
                    ):
                        eng.ensure_daemon()
                    finished.set()

                t = threading.Thread(target=_worker)
                t.start()
                self.assertTrue(entered.wait(timeout=2.0))
                time.sleep(0.05)
                self.assertFalse(finished.is_set())
                fcntl.flock(holder.fileno(), fcntl.LOCK_UN)
                t.join(timeout=2.0)
                self.assertTrue(finished.is_set())

    def test_169_tcc_retry_prefix_gated_so_ui_text_never_replays(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "ui-tcc.sock"
            responses = ['# app="Notes" ms=1.0 els=1\n@a1 text "AXIsProcessTrusted=false"']
            calls: list[dict[str, Any]] = []

            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(4)

            def _serve() -> None:
                srv.settimeout(2.0)
                while True:
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        break
                    with conn:
                        data = conn.recv(65536).decode("utf-8")
                        calls.append(json.loads(data))
                        reply = responses.pop(0) if responses else "ok"
                        conn.sendall(reply.encode("utf-8"))

            t = threading.Thread(target=_serve, daemon=True)
            t.start()
            try:
                eng = mac_engine.MacNativeEngine(socket_path=str(sock_path))
                with (
                    mock.patch.object(eng, "ensure_daemon", return_value=False) as ensure_mock,
                    mock.patch.object(mac_engine, "record_perf_event"),
                ):
                    out = eng.execute({"app": "Notes", "steps": [{"op": "click", "uid": "@a1"}]})
                self.assertIn("AXIsProcessTrusted=false", out)
                self.assertEqual(len(calls), 1)
                self.assertEqual(ensure_mock.call_count, 1)

                # Real Error: prefix still triggers a single forced restart + retry
                responses.extend(
                    [
                        "Error: macOS Accessibility permission not granted (AXIsProcessTrusted=false) for fmu-ax (pid=1)",
                        '# app="Notes" ms=1.0 els=0',
                    ]
                )
                calls.clear()
                with (
                    mock.patch.object(eng, "ensure_daemon", side_effect=[False, True, False]) as ensure_mock2,
                    mock.patch.object(mac_engine, "record_perf_event"),
                ):
                    out2 = eng.execute({"app": "Notes"})
                self.assertEqual(out2, '# app="Notes" ms=1.0 els=0')
                self.assertEqual(len(calls), 2)
                self.assertTrue(
                    any(c.kwargs.get("force_restart") is True for c in ensure_mock2.call_args_list)
                )
            finally:
                srv.close()


class TestAuditFixes170CliGuardSessions(unittest.TestCase):
    def test_170_cli_wait_budget_handles_dict_shorthand_before_socket_write(self) -> None:
        from fmu import cli

        est = cli._estimate_request_wait_s(
            {
                "steps": [
                    {"wait": {"text": "Ready", "timeoutMs": 12000}},
                    {"wait": {"ms": 3000}},
                    {"wait": {"text": "NoTimeout"}},
                    {"wait": "Ready"},
                    {"wait": 2000},
                ]
            }
        )
        self.assertAlmostEqual(est, 17.0, places=3)

        # Verify wait estimation runs BEFORE socket connect/sendall
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "rt.sock"
            with (
                mock.patch.object(cli, "can_connect_runtime_daemon", return_value=True),
                mock.patch.object(cli, "_estimate_request_wait_s", side_effect=RuntimeError("boom-before-send")),
                mock.patch.object(cli.socket, "socket") as sock_cls,
            ):
                with self.assertRaisesRegex(RuntimeError, "boom-before-send"):
                    cli.execute_via_daemon({"steps": [{"wait": {"text": "ok"}}]}, ROOT / "bin/fmu", str(sock_path))
                sock_cls.assert_not_called()

            # Live socket round-trip with dict wait shorthand succeeds without crashing after sendall
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(2)

            def _serve() -> None:
                srv.settimeout(2.0)
                while True:
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        break
                    with conn:
                        data = conn.recv(65536)
                        if not data:
                            continue
                        conn.sendall(b"# web ok\n")

            t = threading.Thread(target=_serve, daemon=True)
            t.start()
            try:
                out = cli.execute_via_daemon(
                    {"steps": [{"wait": {"text": "Done", "timeoutMs": 5000}}]},
                    ROOT / "bin/fmu",
                    str(sock_path),
                )
                self.assertEqual(out, "# web ok")
            finally:
                srv.close()

    def test_170_guard_samples_final_focus_for_sub_100ms_runs(self) -> None:
        from fmu import guard as guard_mod

        front_state = {"asn": "ASN:1"}

        with (
            mock.patch.object(guard_mod, "get_cursor_position", return_value=(100.0, 100.0)),
            mock.patch.object(guard_mod, "get_frontmost_app_id", side_effect=lambda: front_state["asn"]),
            mock.patch.object(guard_mod, "human_hid_moved_recently", return_value=False),
            mock.patch.object(guard_mod, "human_hid_interacted_recently", return_value=False),
        ):
            g = guard_mod.BackgroundIntrusionGuard(hz=50.0)
            g.start()
            time.sleep(0.015)
            front_state["asn"] = "ASN:2"
            report = g.stop()

        self.assertEqual(report.focus_changes, 1)
        self.assertFalse(report.passed_background_invariant)
        self.assertTrue(report.focus_monitored)

    def test_170_sessions_key_owner_by_canonical_repo_path(self) -> None:
        from fmu import sessions

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo_a = base / "org-a" / "shared-app"
            repo_b = base / "org-b" / "shared-app"
            (repo_a / ".git").mkdir(parents=True)
            (repo_a / "packages" / "web").mkdir(parents=True)
            (repo_b / ".git").mkdir(parents=True)
            host_dir = base / "host"
            host_dir.mkdir()

            host_proc = sessions.ProcInfo(pid=100, ppid=1, start=12345, name="codex")
            child_a1 = sessions.ProcInfo(pid=101, ppid=100, start=12346, name="python3")
            child_a2 = sessions.ProcInfo(pid=102, ppid=100, start=12347, name="python3")
            child_b = sessions.ProcInfo(pid=103, ppid=100, start=12348, name="python3")
            procs = {100: host_proc, 101: child_a1, 102: child_a2, 103: child_b}
            cwds = {
                100: str(host_dir),
                101: str(repo_a),
                102: str(repo_a / "packages" / "web"),
                103: str(repo_b),
            }

            with (
                mock.patch.object(sessions, "proc_info", side_effect=lambda p: procs.get(p)),
                mock.patch.object(sessions, "proc_cwd", side_effect=lambda p: cwds.get(p, "")),
            ):
                ident_a1 = sessions.resolve_caller(101)
                ident_a2 = sessions.resolve_caller(102)
                ident_b = sessions.resolve_caller(103)

            assert ident_a1 is not None and ident_a2 is not None and ident_b is not None
            self.assertEqual(ident_a1.project, "shared-app")
            self.assertEqual(ident_b.project, "shared-app")
            self.assertEqual(ident_a1.owner, ident_a2.owner)
            self.assertNotEqual(ident_a1.owner, ident_b.owner)
            self.assertIn(str(repo_a), ident_a1.owner)
            self.assertIn(str(repo_b), ident_b.owner)

            reg = sessions.SessionRegistry()
            client_a1 = reg.client_for(ident_a1)
            client_a2 = reg.client_for(ident_a2)
            client_b = reg.client_for(ident_b)
            self.assertEqual(client_a1.short_id, client_a2.short_id)
            self.assertNotEqual(client_a1.short_id, client_b.short_id)
            self.assertEqual(client_a1.label, "Codex · shared-app")
            self.assertEqual(client_b.label, "Codex · shared-app 2")


class TestAuditFixes171TelemetryAndReplay(unittest.TestCase):
    def test_171_sanitize_error_redacts_quoted_json_secret_keys(self) -> None:
        from fmu.telemetry import sanitize_error

        raw = '{"password": "hunter2", "api_token": "tok_abc123", "cvv": "918", "opinion": "great"}'
        clean = sanitize_error(raw)
        self.assertNotIn("hunter2", clean)
        self.assertNotIn("tok_abc123", clean)
        self.assertNotIn("918", clean)
        self.assertIn('"password": <redacted>', clean)
        self.assertIn('"api_token": <redacted>', clean)
        self.assertIn('"cvv": <redacted>', clean)
        self.assertIn('"opinion": "great"', clean)

        escaped = r'{\"passcode\": \"8844\"}' + " and {'secret': 'top-val'}"
        clean_esc = sanitize_error(escaped)
        self.assertNotIn("8844", clean_esc)
        self.assertNotIn("top-val", clean_esc)

    def test_171_jsonl_readers_split_on_lf_only_preserving_u2028_u2029(self) -> None:
        from fmu.replay import load_trace
        from fmu.telemetry import load_perf_events

        with tempfile.TemporaryDirectory() as tmp:
            trace_path = Path(tmp) / "trace.jsonl"
            rec = {"ts": "2026-12-01T00:00:00.000Z", "req": {"url": "https://a.test"}, "out": "line1\u2028line2\u2029line3", "ms": 12.0}
            trace_path.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
            loaded = load_trace(trace_path)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["out"], "line1\u2028line2\u2029line3")

            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            perf_path = Path(tmp) / f"perf-{today}.jsonl"
            perf_rec = {"surface": "web", "target": "a.test", "errors": ["err\u2028part\u2029end"], "timings_ms": {"total": 5.0}}
            perf_path.write_text(json.dumps(perf_rec, ensure_ascii=False) + "\n", encoding="utf-8")
            events = load_perf_events(days=7, log_dir=Path(tmp))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["errors"], ["err\u2028part\u2029end"])

    def test_171_replay_svg_and_html_deduplicate_chart_rects_to_linear(self) -> None:
        from fmu.replay import build_frames, render_html, render_svg

        n = 60
        records = [
            {"ts": f"2026-12-01T00:00:{i:02d}.000Z", "surface": "web", "target": "example.com", "ms": 10.0 + i, "errors": []}
            for i in range(n)
        ]
        frames = build_frames(records)
        svg = render_svg(frames)
        html_doc = render_html(frames)

        # Linear O(N) rect count: shared backdrop + N base bars + N*(HUD + 1 active bar) = 3N + 2 (~182), not O(N^2) (~3720)
        self.assertLess(svg.count("<rect "), 5 * n)
        self.assertLess(html_doc.count("<rect "), 5 * n)
        self.assertEqual(svg.count('fill="#7cc4fa"'), n)
        self.assertEqual(html_doc.count('fill="#7cc4fa"'), n)
        self.assertIn(f"1/{n}</text>", svg)
        self.assertIn(f"{n}/{n}</text>", svg)
        self.assertIn('<use href="#fmu-chart-bars"/>', html_doc)


if __name__ == "__main__":
    unittest.main()
