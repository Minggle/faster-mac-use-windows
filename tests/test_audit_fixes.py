# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Focused regression tests for cleaner-audit bundles #167-#171."""

from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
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
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import run_bg_json  # noqa: E402


def _run_bg_node_script(preamble: str, body: str) -> dict[str, Any]:
    return run_bg_json(preamble, body, timeout=20)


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
extState.ws = { readyState: 1, send: (d) => wsSent.push(JSON.parse(d)) };

// 1. Failing attach on tab 302 must stop orphaned active screencast on tab 301
await startLiveScreencast(301);
failAttachTab = 302;
await startLiveScreencast(302);
failAttachTab = null;
const afterFailActive = extState.activeScreencastTabId;
const stopped301 = cmds.some(c => c.tabId === 301 && c.method === "Page.stopScreencast");

// 2. stopLiveScreencast(401) must NOT cancel pending startLiveScreencast(402)
cmds.length = 0;
await startLiveScreencast(401);
deferredAttach[402] = mkDeferred();
const p402 = startLiveScreencast(402);
const pStop401 = stopLiveScreencast(401);
deferredAttach[402].resolve();
await Promise.all([p402, pStop401]);
const afterSwitchActive = extState.activeScreencastTabId;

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

    def test_ax_build_signs_before_install_without_syncing_cache(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src/fmu/native/fmu_ax.swift"
            source.parent.mkdir(parents=True)
            source.touch()
            cache = root / "cache"
            cache.mkdir()
            cached = cache / "fmu-ax"
            cached.write_bytes(b"live")
            with (
                mock.patch.object(mac_engine, "ROOT", root),
                mock.patch.object(mac_engine, "PKG_DIR", source.parents[1]),
                mock.patch.object(mac_engine.subprocess, "run") as run,
                mock.patch.dict(os.environ, {"FMU_CODESIGN_IDENTITY": "Local Test"}),
            ):
                target = mac_engine._resolve_ax_binary(cache_dir=cache)
                compile_cmd, sign_cmd = [c.args[0] for c in run.call_args_list]
                self.assertEqual(sign_cmd, ["codesign", "-f", "-s", "Local Test", "--identifier",
                                            "com.lifanbuilds.fmu-ax", compile_cmd[-1]])
                self.assertEqual(target, root / "bin/fmu-ax")
                self.assertEqual(mac_engine._resolve_ax_binary(cache_dir=cache), target)
                self.assertEqual(cached.read_bytes(), b"live")

    def test_identical_ax_binaries_reuse_one_daemon_across_install_paths(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            binaries = [Path(tmp) / name for name in ("first", "second")]
            for path in binaries:
                path.write_bytes(b"same bytes")
            sock = str(Path(tmp) / "ax.sock")
            marker = Path(f"{sock}.bin")
            with (
                mock.patch.object(mac_engine, "_resolve_ax_binary", side_effect=binaries),
                mock.patch.object(mac_engine.MacNativeEngine, "_can_connect", return_value=True),
                mock.patch.object(mac_engine.subprocess, "run") as kill,
                mock.patch.object(mac_engine.subprocess, "Popen") as spawn,
            ):
                self.assertTrue(mac_engine.MacNativeEngine(sock).ensure_daemon())
                self.assertEqual(marker.read_text(), hashlib.sha256(b"same bytes").hexdigest())
                self.assertFalse(mac_engine.MacNativeEngine(sock).ensure_daemon())
                spawn.assert_called_once()
                kill.assert_called_once()

    def test_169_ensure_daemon_uses_flock_lock_file(self) -> None:
        from fmu import mac_engine

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "ax.sock"
            fake_bin = Path(tmp) / "fmu-ax"
            fake_bin.write_bytes(b"#!/bin/sh\n")
            lock_path = Path(f"{sock_path}.boot.lock")
            identity = hashlib.sha256(fake_bin.read_bytes()).hexdigest()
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
            srv.listen(4)
            ready = threading.Event()

            def _serve() -> None:
                srv.settimeout(10.0)
                ready.set()
                while True:
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        break
                    with conn:
                        chunks = []
                        while True:
                            chunk = conn.recv(65536)
                            if not chunk:
                                break
                            chunks.append(chunk)
                            if chunk.endswith(b"\n"):
                                break
                        if not chunks:
                            continue
                        if json.loads(b"".join(chunks)).get("runtimeHandshake"):
                            conn.sendall(json.dumps({"runtimeVersion": cli.RUNTIME_VERSION}).encode())
                        else:
                            conn.sendall(b"# web ok\n")

            t = threading.Thread(target=_serve, daemon=True)
            t.start()
            ready.wait(timeout=2.0)
            try:
                out = cli.execute_via_daemon(
                    {"steps": [{"wait": {"text": "Done", "timeoutMs": 5000}}]},
                    ROOT / "bin/fmu",
                    str(sock_path),
                )
                self.assertEqual(out, "# web ok")
            finally:
                srv.close()
                t.join(timeout=2.0)

    def test_170b_cli_wait_budget_scales_code_loops_and_default_nav_waits(self) -> None:
        from fmu import cli

        # Unparameterized goto + waitFor receives a non-zero default budget
        est_single = cli._estimate_request_wait_s(
            {"code": "tab.goto('https://example.com'); tab.waitFor({'anyText': ['Ready']})"}
        )
        self.assertGreaterEqual(est_single, 13.0)

        # Nested loop over goto + waitFor(timeoutMs=6000) scales above the 45s floor
        nested_loop_code = (
            "for label, vid in vids:\n"
            "    for sub, url in tabs:\n"
            "        tab.goto(url)\n"
            "        tab.waitFor({'anyText': ['Views']}, timeoutMs=6000)\n"
        )
        est_loop = cli._estimate_request_wait_s({"code": nested_loop_code})
        self.assertGreaterEqual(est_loop, 80.0)
        self.assertLessEqual(est_loop, 155.0)

        # Loops without browser nav/wait calls do not inflate the wait budget
        self.assertEqual(cli._estimate_request_wait_s({"code": "for x in [1, 2, 3]: print(x)"}), 0.0)

        # Literal range(N) and range(start, stop) bounds scale above the naive 4x multiplier
        poll_25 = "for i in range(25):\n    tab.wait(2000)\n"
        self.assertAlmostEqual(cli._estimate_request_wait_s({"code": poll_25}), 50.0, places=3)

        poll_slice = "for step in range(4, 14):\n    gtab.wait(6000)\n"
        self.assertAlmostEqual(cli._estimate_request_wait_s({"code": poll_slice}), 60.0, places=3)

        sleep_loop = "for i in range(10):\n    time.sleep(3)\n"
        self.assertAlmostEqual(cli._estimate_request_wait_s({"code": sleep_loop}), 30.0, places=3)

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


class TestVerifiedAudit14Bugs(unittest.TestCase):
    def test_01_download_oom_skips_get_response_body_for_over_50mb(self) -> None:
        preamble = r"""
const cmds = [];
const uiCalls = [];
global.WebSocket = class {
  static OPEN = 1;
  constructor() { this.readyState = 1; }
  send() {}
  close() {}
};
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: { onRemoved: { addListener() {} }, onCreated: { addListener() {} }, onUpdated: { addListener() {} } },
  debugger: {
    onDetach: { addListener() {} },
    onEvent: { addListener() {} },
    async sendCommand(_t, method, params) {
      cmds.push({ method, params });
      return {};
    }
  },
  downloads: {
    setUiOptions(opts) { uiCalls.push(opts); },
    onCreated: { addListener() {} },
    onDeterminingFilename: { addListener() {} },
    onChanged: { addListener() {} }
  },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
extState.ws = { readyState: WebSocket.OPEN, send() {} };
agentTabClaims.set(42, { owner: "agent:1", opened: true, agent: "a1" });
handleFetchRequestPaused(42, {
  requestId: "req-huge",
  responseStatusCode: 200,
  request: { url: "https://cdn.example.com/archive.zip", method: "GET" },
  responseHeaders: [
    { name: "Content-Disposition", value: 'attachment; filename="archive.zip"' },
    { name: "Content-Length", value: String(60 * 1024 * 1024) }
  ]
});
await new Promise(r => setTimeout(r, 30));
return {
  methods: cmds.map(c => c.method),
  downloadUiSuppressed: extState.downloadUiSuppressed,
  uiCalls
};
"""
        res = _run_bg_node_script(preamble, body)
        self.assertNotIn("Fetch.getResponseBody", res["methods"])
        self.assertIn("Fetch.continueResponse", res["methods"])
        self.assertFalse(res["downloadUiSuppressed"])

    def test_02_download_ui_restored_when_fetch_body_or_bridge_fails(self) -> None:
        preamble = r"""
const cmds = [];
const uiCalls = [];
let failBody = true;
global.WebSocket = class {
  static OPEN = 1;
  constructor() { this.readyState = 1; }
  send() {}
  close() {}
};
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: { onRemoved: { addListener() {} }, onCreated: { addListener() {} }, onUpdated: { addListener() {} } },
  debugger: {
    onDetach: { addListener() {} },
    onEvent: { addListener() {} },
    async sendCommand(_t, method, params) {
      cmds.push({ method, params });
      if (method === "Fetch.getResponseBody") {
        if (failBody) throw new Error("body read failed");
        return { body: "SGVsbG8=", base64Encoded: true };
      }
      return {};
    }
  },
  downloads: {
    setUiOptions(opts) { uiCalls.push(opts); },
    onCreated: { addListener() {} },
    onDeterminingFilename: { addListener() {} },
    onChanged: { addListener() {} }
  },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
extState.ws = {
  readyState: WebSocket.OPEN,
  send(raw) {
    const msg = JSON.parse(raw);
    const waiter = pendingBridgeAcks.get(msg.reqId);
    if (waiter) waiter({ ok: false, error: "disk full" });
  }
};
agentTabClaims.set(42, { owner: "agent:1", opened: true, agent: "a1" });
extState.downloadUiHoldUntil = 0;
handleFetchRequestPaused(42, {
  requestId: "req-err1",
  responseStatusCode: 200,
  request: { url: "https://cdn.example.com/a.csv", method: "GET" },
  responseHeaders: [{ name: "Content-Disposition", value: 'attachment; filename="a.csv"' }]
});
await new Promise(r => setTimeout(r, 40));
const suppressedAfterBodyErr = extState.downloadUiSuppressed;

failBody = false;
handleFetchRequestPaused(42, {
  requestId: "req-err2",
  responseStatusCode: 200,
  request: { url: "https://cdn.example.com/b.csv", method: "GET" },
  responseHeaders: [{ name: "Content-Disposition", value: 'attachment; filename="b.csv"' }]
});
await new Promise(r => setTimeout(r, 40));
const suppressedAfterBridgeErr = extState.downloadUiSuppressed;
return {
  suppressedAfterBodyErr,
  suppressedAfterBridgeErr,
  continueCount: cmds.filter(c => c.method === "Fetch.continueResponse").length,
  enabledCalls: uiCalls.filter(c => c.enabled === true).length
};
"""
        res = _run_bg_node_script(preamble, body)
        self.assertFalse(res["suppressedAfterBodyErr"])
        self.assertFalse(res["suppressedAfterBridgeErr"])
        self.assertEqual(res["continueCount"], 2)
        self.assertGreaterEqual(res["enabledCalls"], 2)

    def test_03_unclaimed_tab_does_not_hijack_manual_download(self) -> None:
        preamble = r"""
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 1; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: { onRemoved: { addListener() {} }, onCreated: { addListener() {} }, onUpdated: { addListener() {} } },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
extState.ws = { readyState: WebSocket.OPEN, send() {} };
extState.downloadUiHoldUntil = 0;
extState.inFlightAgentDownloadActions = 0;
const params = {
  requestId: "req-manual",
  responseStatusCode: 200,
  request: { url: "https://example.com/report.pdf", method: "GET" },
  responseHeaders: [{ name: "Content-Disposition", value: 'attachment; filename="report.pdf"' }]
};
const unclaimedIdle = isDownloadDocumentResponse(999, params);
agentTabClaims.set(998, { owner: "agent:1", opened: false, agent: "a1" });
const attachedIdle = isDownloadDocumentResponse(998, params);
agentTabClaims.set(997, { owner: "agent:1", opened: true, agent: "a1" });
const openedIdle = isDownloadDocumentResponse(997, params);
extState.downloadUiHoldUntil = Date.now() + 5000;
const unclaimedActiveWindow = isDownloadDocumentResponse(999, params);
return { unclaimedIdle, attachedIdle, openedIdle, unclaimedActiveWindow };
"""
        res = _run_bg_node_script(preamble, body)
        self.assertIsNone(res["unclaimedIdle"])
        self.assertIsNone(res["attachedIdle"])
        self.assertIsNotNone(res["openedIdle"])
        self.assertIsNotNone(res["unclaimedActiveWindow"])

    def test_04_blob_revoke_deferred_and_cached_across_slices(self) -> None:
        from fmu import browser_engine as be

        self.assertIn("__fmuBlobCache", be.IN_PAGE_RUNTIME_JS)
        self.assertIn("__fmuReleaseBlob", be.IN_PAGE_RUNTIME_JS)

        preamble = r"""
const sent = [];
let fetchCount = 0;
const fakeWindow = {
  __fmuBlobRevokeHooked: false
};
const revoked = [];
const timers = [];
const fakeURL = {
  revokeObjectURL(u) { revoked.push(u); }
};
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 1; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: { onRemoved: { addListener() {} }, onCreated: { addListener() {} }, onUpdated: { addListener() {} } },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  scripting: {
    async executeScript({ func, args }) {
      const prevWin = global.window;
      const prevFetch = global.fetch;
      const prevFR = global.FileReader;
      global.window = fakeWindow;
      global.fetch = async (u) => {
        fetchCount += 1;
        if (fetchCount > 1) throw new Error("blob url already revoked on second fetch!");
        const raw = Buffer.alloc(5 * 1024 * 1024, 0x41);
        return {
          ok: true,
          headers: { get() { return String(raw.length); } },
          async blob() {
            return {
              size: raw.length,
              slice(s, e) { return { _buf: raw.subarray(s, e) }; }
            };
          }
        };
      };
      global.FileReader = class {
        readAsDataURL(b) {
          this.result = "data:application/octet-stream;base64," + b._buf.toString("base64");
          if (this.onloadend) this.onloadend();
        }
      };
      try {
        const r = await func(...(args || []));
        return [{ frameId: 0, result: r }];
      } finally {
        global.window = prevWin;
        global.fetch = prevFetch;
        global.FileReader = prevFR;
      }
    }
  },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
// 1. Test BLOB_REVOKE_DEFER_SCRIPT extends deferral while __fmuBlobCache holds the blob
const hookFn = new Function("window", "URL", "setTimeout", "clearTimeout", BLOB_REVOKE_DEFER_SCRIPT);
hookFn(
  fakeWindow,
  fakeURL,
  (fn, ms) => { const id = timers.length + 1; timers.push({ id, fn, ms, cleared: false }); return id; },
  (id) => { const t = timers.find(x => x.id === id); if (t) t.cleared = true; }
);
fakeWindow.__fmuBlobCache = new Map([["blob:https://app.test/1", { size: 100 }]]);
fakeURL.revokeObjectURL("blob:https://app.test/1");
// Fire first 15s timer while blob is still cached -> must NOT revoke, must reschedule!
timers[0].fn();
const revokedWhileCached = revoked.slice();
const rescheduledCount = timers.length;
// Now release blob -> must clear cache and execute deferred revoke
fakeWindow.__fmuReleaseBlob("blob:https://app.test/1");
const revokedAfterRelease = revoked.slice();

// 2. Test streamBlobUrlFromTabToBridge caches blob on first read & fetches only ONCE across slices
extState.ws = {
  readyState: WebSocket.OPEN,
  send(raw) {
    const msg = JSON.parse(raw);
    sent.push(msg.type);
    const waiter = pendingBridgeAcks.get(msg.reqId);
    if (!waiter) return;
    if (msg.type === "saveAgentDownloadStart") waiter({ ok: true, transferId: "tr-1" });
    else waiter({ ok: true });
  }
};
const ok = await streamBlobUrlFromTabToBridge(77, "blob:https://app.test/big", "big.bin");
const cacheHasBigAfterDone = Boolean(fakeWindow.__fmuBlobCache && fakeWindow.__fmuBlobCache.has("blob:https://app.test/big"));
return {
  revokedWhileCached,
  rescheduledCount,
  revokedAfterRelease,
  ok,
  fetchCount,
  chunkCount: sent.filter(t => t === "saveAgentDownloadChunk").length,
  cacheHasBigAfterDone
};
"""
        res = _run_bg_node_script(preamble, body)
        self.assertEqual(res["revokedWhileCached"], [])
        self.assertEqual(res["rescheduledCount"], 2)
        self.assertEqual(res["revokedAfterRelease"], ["blob:https://app.test/1"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["fetchCount"], 1)
        self.assertEqual(res["chunkCount"], 2)
        self.assertFalse(res["cacheHasBigAfterDone"])

    def test_05_data_url_base64_urldecode_whitespace_and_non_b64_cap(self) -> None:
        preamble = r"""
const chunks = [];
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 1; } close() {} };
global.chrome = {
  storage: { session: { async get() { return {}; }, async set() {} } },
  tabs: { onRemoved: { addListener() {} }, onCreated: { addListener() {} }, onUpdated: { addListener() {} } },
  debugger: { onDetach: { addListener() {} }, onEvent: { addListener() {} } },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
// Base64 with URL-encoded %2B (+), %2F (/), %3D (=), and embedded %0A newlines + spaces
const origBytes = Buffer.from([0xfb, 0xef, 0xbe, 0x01, 0x02, 0x03, 0xff]);
const origB64 = origBytes.toString("base64"); // ++-- etc containing + / =
const encodedBody = encodeURIComponent(origB64.slice(0, 4) + "\r\n " + origB64.slice(4));
const decodedB64 = decodeDataUrlToBase64("data:application/octet-stream;base64," + encodedBody);

// streamBase64ToBridge strips whitespace before slicing on 4-char boundaries
extState.ws = {
  readyState: WebSocket.OPEN,
  send(raw) {
    const msg = JSON.parse(raw);
    if (msg.type === "saveAgentDownloadChunk") chunks.push(msg.dataBase64);
    const waiter = pendingBridgeAcks.get(msg.reqId);
    if (!waiter) return;
    if (msg.type === "saveAgentDownloadStart") waiter({ ok: true, transferId: "tr-b64" });
    else waiter({ ok: true });
  }
};
const bigRaw = Buffer.alloc(4 * 1024 * 1024 + 9, 0x61);
const bigB64 = bigRaw.toString("base64");
const messyB64 = " \n" + bigB64.slice(0, 100) + "\r\n" + bigB64.slice(100);
const streamed = await streamBase64ToBridge({ filename: "x.bin", url: "data:x", tabId: 1, dataBase64: messyB64 });
const reassembled = Buffer.concat(chunks.map(c => Buffer.from(c, "base64")));
const capSrc = decodeDataUrlToBase64.toString();
return {
  decodedMatches: decodedB64 === origB64,
  streamed,
  chunkMods: chunks.slice(0, -1).map(c => c.length % 4),
  reassembledMatch: reassembled.equals(bigRaw),
  usesStreamMaxBytes: capSrc.includes("AGENT_DOWNLOAD_STREAM_MAX_BYTES")
};
"""
        res = _run_bg_node_script(preamble, body)
        self.assertTrue(res["decodedMatches"])
        self.assertTrue(res["streamed"])
        self.assertEqual(res["chunkMods"], [0])
        self.assertTrue(res["reassembledMatch"])
        self.assertTrue(res["usesStreamMaxBytes"])

    def test_06_ws_unmask_frame_cap_and_inline_write_all(self) -> None:
        import base64
        import struct
        from fmu import browser_engine as be

        mask = b"\x37\xfa\x21\x3d"
        for size in (0, 1, 3, 4, 7, 13, 65535, 65536, 65537, 131075):
            plain = bytes((i * 31) & 0xFF for i in range(size))
            masked = bytes(b ^ mask[i & 3] for i, b in enumerate(plain))
            unmasked = be.ExtensionWebSocketBridge._unmask_ws_payload(masked, mask)
            self.assertEqual(unmasked, plain, f"mismatch for length={size}")

        bridge = be.ExtensionWebSocketBridge(preferred_port=0)
        try:
            # Oversized frame header (> MAX_WS_FRAME_BYTES) must raise ValueError immediately
            huge_len = bridge.MAX_WS_FRAME_BYTES + 1
            bad_hdr = bytes([0x82, 0x7F]) + struct.pack("!Q", huge_len)
            s_srv, s_cli = socket.socketpair()
            try:
                s_cli.sendall(bad_hdr)
                with self.assertRaises(ValueError):
                    bridge._read_ws_frame_raw(s_srv)
            finally:
                s_srv.close()
                s_cli.close()

            # Inline saveAgentDownload uses _write_all (survives partial os.write)
            with tempfile.TemporaryDirectory() as tmpdir:
                payload = b"0123456789abcdef" * 100
                orig_write = os.write
                write_calls: list[int] = []

                def partial_write(fd: int, data: bytes | memoryview) -> int:
                    chunk = bytes(data)[:17]
                    write_calls.append(len(chunk))
                    return orig_write(fd, chunk)

                fake_conn = mock.Mock()
                with (
                    mock.patch.object(bridge, "_resolve_download_dir", return_value=Path(tmpdir)),
                    mock.patch.object(bridge, "_send_ws_frame") as mock_send,
                    mock.patch("os.write", side_effect=partial_write),
                ):
                    bridge._handle_save_agent_download(
                        fake_conn,
                        {
                            "reqId": 1,
                            "filename": "partial.bin",
                            "dataBase64": base64.b64encode(payload).decode("ascii"),
                        },
                    )
                self.assertGreater(len(write_calls), 5)
                saved_path = Path(tmpdir) / "partial.bin"
                self.assertTrue(saved_path.is_file())
                self.assertEqual(saved_path.read_bytes(), payload)
                ack = json.loads(mock_send.call_args.args[1].decode("utf-8"))
                self.assertTrue(ack["ok"])
        finally:
            bridge.shutdown()

    def test_07_cli_estimate_request_wait_s_includes_upload_byte_budget(self) -> None:
        from fmu import cli

        with tempfile.TemporaryDirectory() as tmpdir:
            big_path = Path(tmpdir) / "clip_320mb.mp4"
            size_320mb = 320 * 1024 * 1024
            with big_path.open("wb") as fp:
                fp.seek(size_320mb - 1)
                fp.write(b"\0")

            est_steps = cli._estimate_request_wait_s(
                {"steps": [{"op": "upload", "target": "@u1", "files": [str(big_path)]}]}
            )
            self.assertGreaterEqual(est_steps, 46.0)
            self.assertGreater(25.0 + est_steps, 70.0)

            est_code = cli._estimate_request_wait_s(
                {"code": f'await tab.upload("@u1", "{big_path}");'}
            )
            self.assertGreaterEqual(est_code, 46.0)

    def test_08_redirect_upload_parity_max_slices_host_fallback_and_ensure_runtime(self) -> None:
        from fmu import browser_engine as be

        # 8a + 8b: background.js maxSlices >= Math.max(6, origSteps.length + 4) AND
        # non-skipSnapshot upload escalation >25MB without allowFileSchemeAccess leaves esc.handled=false
        # with needsHostUpload=true so Python _ExtensionPageAdapter falls back cleanly.
        preamble = r"""
let batchCalls = 0;
global.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 1; } close() {} };
global.chrome = {
  storage: {
    session: { async get() { return {}; }, async set() {} },
    local: { async get() { return {}; }, async set() {} }
  },
  extension: { async isAllowedFileSchemeAccess() { return false; } },
  tabs: {
    async get(id) { return { id, windowId: 1, groupId: -1, status: "complete", url: "https://upload.example.com/" }; },
    onRemoved: { addListener() {} },
    onCreated: { addListener() {} },
    onUpdated: { addListener() {} }
  },
  debugger: {
    attach: async () => {},
    sendCommand: async (_t, method, params) => {
      if (method === "Runtime.evaluate") {
        const expr = String(params.expression || "");
        if (expr.includes("executeBatch")) {
          batchCalls += 1;
          if (batchCalls <= 5) {
            return { result: { value: { url: "https://upload.example.com/hop" + batchCalls, navigated: true, nextStepIndex: 0, errors: [], evalOutputs: [], escalations: [] } } };
          }
          return {
            result: {
              value: {
                url: "https://upload.example.com/final",
                title: "Upload",
                errors: [],
                evalOutputs: [],
                escalations: [{ step: 1, reason: "file_input", uid: "@u5" }],
                lines: ["@u5 input:file"],
                timings: { execMs: 1 }
              }
            }
          };
        }
      }
      return { result: { value: true } };
    },
    onDetach: { addListener() {} },
    onEvent: { addListener() {} }
  },
  alarms: { create() {}, onAlarm: { addListener() {} } },
  runtime: { onStartup: { addListener() {} }, onInstalled: { addListener() {} } }
};
"""
        body = r"""
attachedDebuggers.add(55);
initializedRuntimeTabs.set(55, "v1");
const reply = await handleRpc({
  id: 1,
  method: "executeBatch",
  params: {
    tabId: 55,
    runtimeVersion: "v1",
    skipSnapshot: false,
    skipPreview: true,
    steps: [{ op: "upload", target: "@u5", files: ["/tmp/huge_300mb.mp4"], inlineSkipped: "exceeds 25 MB" }]
  }
});
return {
  batchCalls,
  errors: reply.result.errors,
  escalations: reply.result.escalations
};
"""
        res = _run_bg_node_script(preamble, body)
        self.assertEqual(res["batchCalls"], 6)
        self.assertEqual(res["errors"], [])
        self.assertEqual(len(res["escalations"]), 1)
        self.assertFalse(bool(res["escalations"][0].get("handled")))
        self.assertTrue(bool(res["escalations"][0].get("needsHostUpload")))

        # Verify Python _ExtensionPageAdapter.evaluate completes the host upload fallback
        with tempfile.TemporaryDirectory() as tmpdir:
            big_file = Path(tmpdir) / "big_30mb.bin"
            with big_file.open("wb") as fp:
                fp.seek(30 * 1024 * 1024 - 1)
                fp.write(b"\0")
            fake_bridge = mock.Mock()
            fake_bridge.allow_file_scheme_access = False
            fake_bridge._sent_runtime_version = be._FMU_RUNTIME_VERSION
            fake_bridge.call_rpc.side_effect = [
                {
                    "url": "https://upload.example.com/final",
                    "title": "Upload",
                    "errors": [],
                    "escalations": [{"step": 1, "reason": "file_input", "uid": "@u5", "needsHostUpload": True}],
                    "lines": ["@u5 input:file"],
                },
                {"crc": "1234abcd", "seq": 2, "count": 1, "lines": ["@u5 input:file val=big_30mb.bin"]},
            ]
            adapter = be._ExtensionPageAdapter(fake_bridge, 55, initial_url="https://upload.example.com/final")
            with mock.patch.object(adapter, "set_input_files", return_value={"ok": True}) as mock_set_files:
                out = adapter.evaluate(
                    "arg => window.__fmu.executeBatch(arg)",
                    {"steps": [{"op": "upload", "target": "@u5", "files": [str(big_file)]}], "skipSnapshot": False},
                )
            mock_set_files.assert_called_once_with(
                '[data-fmu-upload-uid="@u5"]', [os.path.abspath(str(big_file))]
            )
            self.assertEqual(out["errors"], [])
            self.assertTrue(out["escalations"][0]["handled"])
            self.assertEqual(out["crc"], "1234abcd")

        # 8c: extension ensure_runtime retries >6 times (up to 12) with >0.5s total backoff
        fake_page = mock.Mock()
        fake_page.is_closed.return_value = False
        fake_page.chrome_tab_id = 55
        fake_page._bridge = mock.Mock()
        fake_page._bridge.call_rpc.return_value = {"found": True, "status": "complete", "url": "https://sso.example.com/final"}
        eval_calls = {"n": 0}

        def flaky_ext_eval(_expr: str) -> Any:
            eval_calls["n"] += 1
            if eval_calls["n"] <= 8:
                raise RuntimeError("Execution context was destroyed")
            return True

        fake_page.evaluate.side_effect = flaky_ext_eval
        sleeps: list[float] = []
        sess = be.BrowserTabSession(
            engine=mock.Mock(),
            tab_id="t_sso",
            page=fake_page,
            cdp_session=mock.Mock(),
            is_extension=True,
        )
        with mock.patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            sess.ensure_runtime(force=True)
        self.assertTrue(sess._runtime_ensured)
        self.assertEqual(eval_calls["n"], 9)
        self.assertGreater(sum(sleeps), 0.5)

    def test_09_cross_repo_skill_uses_canonical_agent_autofill(self) -> None:
        from fmu import setup_cmd

        with tempfile.TemporaryDirectory() as tmpdir:
            written = setup_cmd.install_autofill_skill_if_missing(Path(tmpdir))
            self.assertIsNotNone(written)
            expected = Path(tmpdir) / "agent-autofill" / "SKILL.md"
            self.assertEqual(Path(str(written)), expected)
            self.assertTrue(expected.is_file())
            self.assertIn("name: agent-autofill\n", expected.read_text(encoding="utf-8"))
            self.assertFalse((Path(tmpdir) / "agent-autofill-form-memory").exists())
        readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("agent-autofill-form-memory", readme_text)

    def test_10_autofill_bridge_split_otp_adyen_shadow_submit_and_checkbox(self) -> None:
        from urllib.parse import quote
        from fmu import autofill_bridge
        from fmu.cua_runtime import FasterMacUseRuntime

        # 10a: split-digit OTP filling when rows_or_plan is a list
        split_rows = [
            {"uid": f"@u{i}", "status": "transient", "locator_hints": {"maxlength": 1, "type": "text"}}
            for i in range(1, 7)
        ]
        otp_steps = autofill_bridge.build_autofill_steps(split_rows, {}, otp_code="482910")
        self.assertEqual(
            otp_steps,
            [{"op": "fill", "uid": f"@u{i}", "value": ch} for i, ch in enumerate("482910", start=1)],
        )

        # 10b: 'adyen' host without leading space
        self.assertIn("adyen", autofill_bridge._PAYMENT_IFRAME_HOSTS)
        self.assertNotIn(" adyen", autofill_bridge._PAYMENT_IFRAME_HOSTS)
        self.assertTrue(autofill_bridge._is_payment_iframe({"origin": "https://pay.adyen.internal/frame"}))

        # 10d: untargeted button/submit row skipped; targeted button/submit raises
        rows_with_btn = [
            {"uid": "@u1", "field_id": "email", "locator_hints": {"type": "email"}},
            {"uid": "@u9", "field_id": "submit_btn", "role": "button", "type": "submit"},
        ]
        steps_no_btn = autofill_bridge.build_autofill_steps(rows_with_btn, {"email": "ada@example.com"})
        self.assertEqual(steps_no_btn, [{"op": "fill", "uid": "@u1", "value": "ada@example.com"}])
        with self.assertRaises(ValueError):
            autofill_bridge.build_autofill_steps(rows_with_btn, {"@u9": "click"})

        # 10e: non-consent checkboxes/radios emit click or skip (never fill)
        rows_checks = [
            {"uid": "@u2", "field_id": "remember_me", "type": "checkbox"},
            {"uid": "@u3", "field_id": "gift_wrap", "type": "checkbox"},
            {"uid": "@u4", "field_id": "shipping_fast", "type": "radio"},
        ]
        steps_checks = autofill_bridge.build_autofill_steps(
            rows_checks,
            {"remember_me": "true", "gift_wrap": "false", "shipping_fast": "express"},
        )
        self.assertEqual(
            steps_checks,
            [{"op": "click", "uid": "@u2"}, {"op": "click", "uid": "@u4"}],
        )

        # 10c: Shadow DOM <label for> and aria-labelledby resolution inside el.getRootNode()
        shadow_html = """<!doctype html><html><body>
          <div id="host"></div>
          <script>
            const sr = document.getElementById('host').attachShadow({ mode: 'open' });
            sr.innerHTML = `
              <label for="s_email">Shadow Email</label>
              <input id="s_email" type="email" name="s_email">
              <span id="s_lbl">Shadow Phone</span>
              <input aria-labelledby="s_lbl" type="tel" name="s_phone">
            `;
          </script>
        </body></html>"""
        rt = FasterMacUseRuntime()
        rt._is_mcp_stdio = False
        try:
            data_url = "data:text/html;charset=utf-8," + quote(shadow_html)
            raw = rt.execute(
                {
                    "code": (
                        f'const tab = await cua.createBrowserTab("headless", {json.dumps(data_url)});\n'
                        'return JSON.stringify(await tab.prepareAutofill("profile"));'
                    )
                }
            )
            plan = json.loads(raw)
            labels_by_name = {f["name"]: f["label"] for f in plan["fields"]}
            self.assertEqual(labels_by_name.get("s_email"), "Shadow Email")
            self.assertEqual(labels_by_name.get("s_phone"), "Shadow Phone")
        finally:
            rt.shutdown()

    def test_11_self_update_git_guard_safe_float_and_resolved_daemon_restart(self) -> None:
        from fmu import update

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            # Mirrored agent/scripts/fmu/update.py under a non-fmu .git repo must NOT be detected as git
            agent_repo = tmp / "agent"
            (agent_repo / ".git").mkdir(parents=True)
            mirrored = agent_repo / "scripts" / "fmu" / "update.py"
            mirrored.parent.mkdir(parents=True)
            mirrored.write_text("", encoding="utf-8")
            self.assertIsNone(update.find_git_repo_root(mirrored))
            self.assertEqual(
                update.detect_install_kind(package_file=mirrored, executable="/usr/bin/python3", sys_prefix="/usr"),
                "pip",
            )
            # Even with another repo's pyproject.toml, must NOT be detected as faster-mac-use git repo
            (agent_repo / "pyproject.toml").write_text('[project]\nname = "agent"\n', encoding="utf-8")
            self.assertIsNone(update.find_git_repo_root(mirrored))
            self.assertEqual(
                update.detect_install_kind(package_file=mirrored, executable="/usr/bin/python3", sys_prefix="/usr"),
                "pip",
            )

            # Corrupted cache timestamps must be guarded cleanly by _safe_float
            cache_file = tmp / "update-check.json"
            cache_file.write_text(
                json.dumps(
                    {
                        "latest_version": "9.9.9",
                        "checked_ts": "corrupt-ts",
                        "failed_ts": "NaN",
                        "last_notified_ts": {"bad": 1},
                    }
                ),
                encoding="utf-8",
            )
            st = update.get_update_status(
                cached_only=True,
                allow_in_tests=True,
                cache_path=cache_file,
                install_kind="pip",
            )
            self.assertTrue(st.update_available)
            self.assertEqual(st.latest_version, "9.9.9")

            # _restart_warm_daemon uses resolved `fmu` executable or `-m fmu.cli`, never stale Cellar Path(__file__)
            sock_path = str(tmp / "fmu.sock")
            fake_sock = mock.MagicMock()
            fake_sock.recv.return_value = b"# fmu daemon stopped\n"
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            states_bin = iter([True, False, True])
            with (
                mock.patch.object(update, "find_git_repo_root", return_value=None),
                mock.patch.object(update.shutil, "which", return_value="/opt/homebrew/bin/fmu"),
                mock.patch.object(update, "_can_connect_socket", side_effect=lambda _s: next(states_bin)),
                mock.patch.object(update.socket, "socket", return_value=fake_sock),
                mock.patch.object(update.subprocess, "Popen", return_value=fake_proc) as mock_popen,
            ):
                step = update._restart_warm_daemon(sock_path)
            self.assertTrue(step["ok"])
            self.assertEqual(mock_popen.call_args.args[0], ["/opt/homebrew/bin/fmu", "--daemon", sock_path])

            states_mod = iter([True, False, True])
            fake_py = str(tmp / "no-fmu-bin" / "python3")
            with (
                mock.patch.object(update, "find_git_repo_root", return_value=None),
                mock.patch.object(update.shutil, "which", return_value=None),
                mock.patch.object(update.sys, "executable", fake_py),
                mock.patch.object(update, "_can_connect_socket", side_effect=lambda _s: next(states_mod)),
                mock.patch.object(update.socket, "socket", return_value=fake_sock),
                mock.patch.object(update.subprocess, "Popen", return_value=fake_proc) as mock_popen2,
            ):
                step2 = update._restart_warm_daemon(sock_path)
            self.assertTrue(step2["ok"])
            cmd2 = mock_popen2.call_args.args[0]
            self.assertEqual(cmd2, [fake_py, "-m", "fmu.cli", "--daemon", sock_path])
            self.assertFalse(any(str(part).endswith("cli.py") for part in cmd2))

    def test_sanitize_error_redaction_ordering_invariants(self) -> None:
        from fmu.telemetry import sanitize_error

        q_path = sanitize_error("GET /search?key=/tmp/file&page=2")
        self.assertIn("?key=<path>&page=2", q_path)
        self.assertNotIn("/tmp/file", q_path)

        q_secret_path = sanitize_error("GET /search?token=/tmp/secret.key&page=2")
        self.assertIn("?token=<redacted>&page=2", q_secret_path)
        self.assertNotIn("/tmp/secret.key", q_secret_path)

        bearer_short = sanitize_error("auth failed token=Bearer shortSecret123&next=1")
        self.assertNotIn("shortSecret123", bearer_short)
        self.assertIn("&next=1", bearer_short)

        card_in_pw = sanitize_error("failed password=4111 1111 1111 1111 on checkout")
        self.assertNotIn("4111", card_in_pw)
        self.assertNotIn("1111", card_in_pw)
        self.assertIn("on checkout", card_in_pw)


if __name__ == "__main__":
    unittest.main()
