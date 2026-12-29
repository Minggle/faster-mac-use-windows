#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for tab safety classification, Park/Recycle/Safe-Reap lifecycle, headless reaper, and idle session pruning."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
import unittest
from unittest import mock

os.environ.setdefault("FMU_RUNTIME_SOCK", "/tmp/fmu-test-tab-lifecycle.sock")
os.environ.setdefault("FMU_TAB_LEDGER", str(Path(tempfile.mkdtemp(prefix="fmu-test-ledger-")) / "agent-tabs.json"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import run_bg_node, spawn_bg_node, stop_bg_node  # noqa: E402

from fmu.browser_session import BrowserTabSession  # noqa: E402
from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402
from fmu.prefs import get_tab_cleanup_policy  # noqa: E402
from fmu.sessions import CallerIdentity, SessionRegistry, proc_info  # noqa: E402


class _FakePlaywrightPage:
    def __init__(self, url: str = "https://example.com") -> None:
        self.url = url
        self._closed = False

    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True


class _FakePlaywrightBrowser:
    def __init__(self) -> None:
        self.connected = True
        self.closed = False

    def is_connected(self) -> bool:
        return self.connected and not self.closed

    def close(self) -> None:
        self.closed = True
        self.connected = False


class _FakePlaywright:
    def __init__(self) -> None:
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class TabLifecycleTests(unittest.TestCase):
    def test_prefs_tab_cleanup_policy_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prefs_file = Path(tmp) / "prefs.json"
            prefs_file.write_text(
                json.dumps(
                    {
                        "tabCleanupMode": "park",
                        "tabCleanup": {
                            "parkIdleSec": 600,
                            "reapIdleSec": 1800,
                            "maxHeadlessTabs": 4,
                        },
                    }
                ),
                encoding="utf-8",
            )
            prev_prefs = os.environ.get("FMU_PREFS")
            prev_mode = os.environ.get("FMU_TAB_CLEANUP_MODE")
            try:
                os.environ["FMU_PREFS"] = str(prefs_file)
                os.environ.pop("FMU_TAB_CLEANUP_MODE", None)
                pol = get_tab_cleanup_policy()
                self.assertEqual(pol["mode"], "park")
                self.assertEqual(pol["parkIdleSec"], 600)
                self.assertEqual(pol["reapIdleSec"], 1800)
                self.assertEqual(pol["maxHeadlessTabs"], 4)

                os.environ["FMU_TAB_CLEANUP_MODE"] = "off"
                self.assertEqual(get_tab_cleanup_policy()["mode"], "off")
                self.assertEqual(get_tab_cleanup_policy({"mode": "safe-reap"})["mode"], "safe-reap")
            finally:
                if prev_prefs is None:
                    os.environ.pop("FMU_PREFS", None)
                else:
                    os.environ["FMU_PREFS"] = prev_prefs
                if prev_mode is None:
                    os.environ.pop("FMU_TAB_CLEANUP_MODE", None)
                else:
                    os.environ["FMU_TAB_CLEANUP_MODE"] = prev_mode

    def test_idle_session_retirement_keeps_busy_and_reclaims_colors(self) -> None:
        reg = SessionRegistry()
        start = proc_info(os.getpid()).start
        c1 = reg.client_for(CallerIdentity("Antigravity", os.getpid(), start, "task-a"))
        c2 = reg.client_for(CallerIdentity("Antigravity", os.getpid(), start, "task-b"))
        now = time.time()
        c1.last_active = now - 3600
        c2.last_active = now - 3600

        retired = reg.take_idle(1800, busy_short_ids={c1.short_id}, min_interval_s=0.0, now=now)
        self.assertEqual([c.short_id for c in retired], [c2.short_id])
        self.assertIsNotNone(reg.by_short(c1.short_id))
        self.assertIsNone(reg.by_short(c2.short_id))

    def test_new_session_label_avoids_groups_other_owners_hold_in_the_ledger(self) -> None:
        reg = SessionRegistry()
        start = proc_info(os.getpid()).start
        stale = CallerIdentity("Antigravity", os.getpid(), start, "v18-prod")
        mine = CallerIdentity("Antigravity", os.getpid(), start, "v18-polish")
        ledger_groups = {"Antigravity · v18-prod": "antigravity:1:1:v18-prod", "Antigravity · v18-polish": mine.owner}
        asked: list[str] = []

        def reserved_for(owner: str):
            def _fn() -> set[str]:
                asked.append(owner)
                return {title for title, o in ledger_groups.items() if o != owner}
            return _fn

        fresh = reg.client_for(stale, reserved=reserved_for(stale.owner))
        self.assertEqual(fresh.label, "Antigravity · v18-prod 2", "a fresh session must not merge into a stale agent group")
        own = reg.client_for(mine, reserved=reserved_for(mine.owner))
        self.assertEqual(own.label, "Antigravity · v18-polish", "an owner may reuse the group it still holds")
        reg.client_for(mine, reserved=reserved_for(mine.owner))
        self.assertEqual(asked, [stale.owner, mine.owner], "the ledger is only read when a client is created")

    def test_headless_reaper_ttl_keep_lru_and_browser_shutdown(self) -> None:
        rt = FasterMacUseRuntime()
        try:
            eng = rt.browser
            fake_browser = _FakePlaywrightBrowser()
            fake_pw = _FakePlaywright()
            eng._raw_browser = fake_browser
            eng._pw = fake_pw
            eng._is_cdp_chrome = False

            now = time.time()
            # 1. Stale normal headless tab (idle 1000s >= 900s) -> reaped
            p1 = _FakePlaywrightPage("https://stale.example.com")
            s1 = BrowserTabSession(eng, "t1", p1, object(), last_url=p1.url, is_extension=False)
            s1.last_used_at = now - 1000

            # 2. Pinned/kept headless tab (idle 2000s) -> NEVER reaped
            p2 = _FakePlaywrightPage("https://keep.example.com")
            s2 = BrowserTabSession(eng, "t2", p2, object(), last_url=p2.url, is_extension=False)
            s2.last_used_at = now - 2000
            s2.keep = True
            s2.keep_reason = "qa-hold"

            # 3. Ephemeral tab (idle 200s >= blankIdleSec=180s) -> reaped
            p3 = _FakePlaywrightPage("https://ephemeral.example.com")
            s3 = BrowserTabSession(eng, "t3", p3, object(), last_url=p3.url, is_extension=False)
            s3.last_used_at = now - 200
            s3.ephemeral = True

            # 4 & 5 & 6. Fresh tabs (idle 10s, 20s, 30s) with maxHeadlessTabs=2 -> oldest (30s) LRU-evicted
            p4 = _FakePlaywrightPage("https://fresh1.example.com")
            s4 = BrowserTabSession(eng, "t4", p4, object(), last_url=p4.url, is_extension=False)
            s4.last_used_at = now - 10
            p5 = _FakePlaywrightPage("https://fresh2.example.com")
            s5 = BrowserTabSession(eng, "t5", p5, object(), last_url=p5.url, is_extension=False)
            s5.last_used_at = now - 20
            p6 = _FakePlaywrightPage("https://fresh3.example.com")
            s6 = BrowserTabSession(eng, "t6", p6, object(), last_url=p6.url, is_extension=False)
            s6.last_used_at = now - 30

            eng._tabs = {"t1": s1, "t2": s2, "t3": s3, "t4": s4, "t5": s5, "t6": s6}
            policy = {"headlessIdleSec": 900, "blankIdleSec": 180, "maxHeadlessTabs": 2}

            dry = eng.reap_headless_tabs(policy=policy, now=now, dry_run=True)
            self.assertEqual(dry["reapedCount"], 3)
            self.assertEqual({r["tabId"] for r in dry["reapedTabs"]}, {"t1", "t3", "t6"})
            self.assertFalse(p1.is_closed())

            live = eng.reap_headless_tabs(policy=policy, now=now, dry_run=False)
            self.assertEqual(live["reapedCount"], 3)
            self.assertTrue(p1.is_closed())
            self.assertFalse(p2.is_closed())
            self.assertTrue(p3.is_closed())
            self.assertFalse(p4.is_closed())
            self.assertFalse(p5.is_closed())
            self.assertTrue(p6.is_closed())
            self.assertFalse(live["browserClosed"])

            # Unkeep t2 and advance time -> all remaining headless tabs close and browser shuts down
            s2.keep = False
            final = eng.reap_headless_tabs(policy=policy, now=now + 2000, dry_run=False)
            self.assertEqual(final["reapedCount"], 3)
            self.assertTrue(final["browserClosed"])
            self.assertTrue(fake_browser.closed)
            self.assertTrue(fake_pw.stopped)
        finally:
            rt.shutdown()

    def test_mv3_safety_classifier_park_recycle_reap_sync_and_reopen(self) -> None:
        """Full MV3 background.js harness validating all Bucket A/B/C rules, userTouched, DOM dirty check, recycle, sync & reopen."""
        with tempfile.TemporaryDirectory() as tmp:
            closed_log = Path(tmp) / "closed_tabs.jsonl"
            prev_log = os.environ.get("FMU_CLOSED_TABS_LOG")
            os.environ["FMU_CLOSED_TABS_LOG"] = str(closed_log)
            rt = FasterMacUseRuntime()
            node_proc: subprocess.Popen[str] | None = None
            try:
                bridge = rt.browser.ensure_bridge()

                harness = """
const state = {
  nextId: 710,
  nextGroupId: 40,
  createCalls: 0,
  updateCalls: 0,
  discardedIds: [],
  removedIds: [],
  collapsedGroups: [],
  dirtyTabIds: [],
  tabs: [
    { id: 701, windowId: 90, groupId: -1, active: true, pinned: false, audible: false, discarded: false, title: "User Mail", url: "https://mail.example.com/inbox", status: "complete" }
  ],
  groups: [],
  storage: {},
  onCreated: [],
  onRemoved: [],
  onActivated: [],
  onUpdated: []
};
globalThis.chrome = {
  storage: {
    session: {
      get: async (k) => ({ [k]: state.storage[k] }),
      set: async (obj) => { Object.assign(state.storage, obj); }
    },
    local: {
      get: async (k) => ({ [k]: state.storage[k] }),
      set: async (obj) => { Object.assign(state.storage, obj); }
    }
  },
  tabs: {
    query: async (q) => state.tabs.filter(t => (!q || q.groupId === undefined || t.groupId === q.groupId)),
    get: async (id) => {
      const f = state.tabs.find(t => t.id === id);
      if (!f) throw new Error("No tab: " + id);
      return f;
    },
    create: async (opts) => {
      state.createCalls += 1;
      const id = state.nextId++;
      const nt = {
        id,
        windowId: opts.windowId || 90,
        groupId: -1,
        active: Boolean(opts.active),
        pinned: false,
        audible: false,
        discarded: false,
        title: opts.url === "https://login.example.com/signin" ? "Sign in to Account" : String(opts.url || ""),
        url: String(opts.url || "about:blank"),
        status: "complete"
      };
      state.tabs.push(nt);
      for (const fn of state.onCreated) fn(nt);
      return nt;
    },
    update: async (id, opts) => {
      state.updateCalls += 1;
      const f = state.tabs.find(t => t.id === id);
      if (f && opts && opts.url) {
        f.url = opts.url;
        f.title = opts.url;
      }
      return f || { id, windowId: 90, url: (opts && opts.url) || "", status: "complete" };
    },
    discard: async (id) => {
      const f = state.tabs.find(t => t.id === id);
      if (!f) throw new Error("No tab: " + id);
      f.discarded = true;
      state.discardedIds.push(id);
      return f;
    },
    group: async (opts) => {
      let gid = (opts && opts.groupId !== undefined) ? opts.groupId : state.nextGroupId++;
      if (!state.groups.some(g => g.id === gid)) {
        state.groups.push({ id: gid, windowId: 90, title: "", collapsed: false });
      }
      const ids = Array.isArray(opts && opts.tabIds) ? opts.tabIds : [opts.tabIds];
      for (const tid of ids) {
        const f = state.tabs.find(t => t.id === tid);
        if (f) {
          f.groupId = gid;
          for (const fn of state.onUpdated) fn(tid, { groupId: gid }, f);
        }
      }
      return gid;
    },
    ungroup: async (tabIds) => {
      const ids = Array.isArray(tabIds) ? tabIds : [tabIds];
      for (const tid of ids) {
        const f = state.tabs.find(t => t.id === tid);
        if (f) {
          f.groupId = -1;
          for (const fn of state.onUpdated) fn(tid, { groupId: -1 }, f);
        }
      }
    },
    remove: async (id) => {
      if (!state.tabs.some(t => t.id === id)) throw new Error("No tab: " + id);
      state.removedIds.push(id);
      state.tabs = state.tabs.filter(t => t.id !== id);
      for (const fn of state.onRemoved) fn(id);
    },
    onCreated: { addListener: (fn) => state.onCreated.push(fn) },
    onUpdated: { addListener: (fn) => state.onUpdated.push(fn) },
    onActivated: { addListener: (fn) => state.onActivated.push(fn) },
    onRemoved: { addListener: (fn) => state.onRemoved.push(fn) }
  },
  tabGroups: {
    get: async (gid) => state.groups.find(g => g.id === gid) || { id: gid, windowId: 90, title: "" },
    query: async (q) => state.groups.filter(g => (!q || q.title === undefined || g.title === q.title) && (!q || q.windowId === undefined || g.windowId === q.windowId)),
    update: async (gid, opts) => {
      const g = state.groups.find(x => x.id === gid);
      if (g && opts) {
        Object.assign(g, opts);
        if (opts.collapsed) state.collapsedGroups.push(gid);
      }
      return g || { id: gid, windowId: 90 };
    }
  },
  windows: { getAll: async () => [{ id: 90, focused: false }] },
  scripting: {
    executeScript: async (opts) => {
      const tid = opts && opts.target ? opts.target.tabId : null;
      if (state.dirtyTabIds.includes(tid)) {
        return [{ result: { safe: false, reason: "dirty-textarea" } }];
      }
      return [{ result: { safe: true, reason: "clean" } }];
    }
  },
  debugger: {
    attach: async () => ({}),
    detach: async () => ({}),
    sendCommand: async (_target, method, params) => {
      if (method === "Runtime.evaluate") {
        const expr = String((params && params.expression) || "");
        if (expr.includes("FMU_RUNTIME_VERSION")) return { result: { value: true } };
        if (expr.startsWith("window.__fmu.executeBatch(")) {
          if (expr.includes("__SIMULATE_USER_EVENTS__")) {
            const m = expr.match(/__SIMULATE_USER_EVENTS__:([^"']+)/);
            if (m) {
              const parts = m[1].split(",");
              const touchedId = Number(parts[0]);
              const ungroupedId = Number(parts[1]);
              const dirtyId = Number(parts[2]);
              const removedId = Number(parts[3]);
              if (touchedId) {
                for (const fn of state.onActivated) fn({ tabId: touchedId, windowId: 90 });
              }
              if (ungroupedId) {
                const uf = state.tabs.find(t => t.id === ungroupedId);
                if (uf) {
                  fmuGroupingUntil.delete(ungroupedId);
                  uf.groupId = -1;
                  for (const fn of state.onUpdated) fn(ungroupedId, { groupId: -1 }, uf);
                }
              }
              if (dirtyId) {
                state.dirtyTabIds.push(dirtyId);
              }
              if (removedId) {
                state.tabs = state.tabs.filter(t => t.id !== removedId);
                for (const fn of state.onRemoved) fn(removedId);
              }
            }
          }
          return {
            result: {
              value: {
                url: "https://example.com",
                title: "Page",
                vw: 1280,
                vh: 800,
                crc: "22222222",
                seq: 1,
                count: 1,
                useDiff: false,
                unchanged: false,
                webMcpTools: [],
                canvases: [],
                errors: [],
                evalOutputs: [JSON.stringify({ createCalls: state.createCalls, updateCalls: state.updateCalls, discardedIds: state.discardedIds, removedIds: state.removedIds, tabUrls: state.tabs.map(t => ({ id: t.id, url: t.url, discarded: t.discarded, groupId: t.groupId })), groups: state.groups })],
                rawEvalValues: [JSON.stringify({ createCalls: state.createCalls, updateCalls: state.updateCalls, discardedIds: state.discardedIds, removedIds: state.removedIds, tabUrls: state.tabs.map(t => ({ id: t.id, url: t.url, discarded: t.discarded, groupId: t.groupId })), groups: state.groups })],
                escalations: [],
                lines: ['@u1 link "Ok"']
              }
            }
          };
        }
        return { result: { value: false } };
      }
      return {};
    },
    onDetach: { addListener: () => {} }
  },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} } }
};
"""
                node_proc = spawn_bg_node(harness, relay_port=bridge.port)
                self.assertTrue(bridge.wait_connected(timeout=3.0))

                start = proc_info(os.getpid()).start
                agy_a = CallerIdentity("Antigravity", os.getpid(), start, "lifecycle-a")
                agy_b = CallerIdentity("Antigravity", os.getpid(), start, "lifecycle-b")

                # 1. Blank-slot recycling: open an about:blank tab then open a real URL -> recycles the blank tab!
                recycled_out = rt.execute_for_client(
                    {
                        "code": (
                            'const b0 = await cua.createBrowserTab("chrome", "about:blank");\n'
                            'const r1 = await cua.createBrowserTab("chrome", "https://recycled.example.com/page");\n'
                            "return JSON.stringify([b0.id, r1.id]);"
                        )
                    },
                    agy_a,
                )
                blank_id, recycled_id = json.loads(recycled_out)
                self.assertEqual(blank_id, recycled_id, "Idle same-session about:blank tab should be recycled")

                # 2. Open test matrix of tabs under agy_b:
                # - staleClean (Bucket B -> parked then reaped)
                # - ephemeralTab (Bucket A -> reaped after blankIdleSec)
                # - loginTab (Bucket C auth URL -> NEVER closed)
                # - colabTab (Bucket C workspace host -> NEVER closed)
                # - keptTab (Bucket C explicit tab.keep -> NEVER closed)
                # - touchedTab (Bucket C user clicked onActivated -> NEVER closed)
                # - ungroupedTab (user dragged out of Agent group -> NEVER closed)
                # - dirtyTab (Bucket C dirty-textarea DOM probe -> NEVER discarded or closed)
                # - extClosedTab (closed externally in Chrome -> synced via tabRemoved)
                ids_json = rt.execute_for_client(
                    {
                        "code": (
                            'const tClean = await cua.createBrowserTab("chrome", "https://article.example.com/read");\n'
                            'const tEph = await cua.createBrowserTab("chrome", "https://lookup.example.com/q", {ephemeral: true});\n'
                            'const tLogin = await cua.createBrowserTab("chrome", "https://login.example.com/signin");\n'
                            'const tColab = await cua.createBrowserTab("chrome", "https://colab.research.google.com/drive/abc");\n'
                            'const tKept = await cua.createBrowserTab("chrome", "https://draft.example.com/review");\n'
                            'tKept.keep("waiting for user review");\n'
                            'const tTouched = await cua.createBrowserTab("chrome", "https://news.example.com/story");\n'
                            'const tUngrouped = await cua.createBrowserTab("chrome", "https://docs.example.com/guide");\n'
                            'const tDirty = await cua.createBrowserTab("chrome", "https://form.example.com/compose");\n'
                            'const tExtClosed = await cua.createBrowserTab("chrome", "https://gone.example.com/tmp");\n'
                            "return JSON.stringify([tClean.id, tEph.id, tLogin.id, tColab.id, tKept.id, tTouched.id, tUngrouped.id, tDirty.id, tExtClosed.id]);"
                        )
                    },
                    agy_b,
                )
                (
                    clean_id,
                    eph_id,
                    login_id,
                    colab_id,
                    kept_id,
                    touched_id,
                    ungrouped_id,
                    dirty_id,
                    ext_closed_id,
                ) = json.loads(ids_json)

                # Simulate Chrome user events: activate touched_id, ungroup ungrouped_id, dirty dirty_id, externally close ext_closed_id
                rt.execute(
                    {
                        "code": f'const u = await cua.getTab(701); return await u.eval("__SIMULATE_USER_EVENTS__:{touched_id},{ungrouped_id},{dirty_id},{ext_closed_id}");'
                    }
                )
                time.sleep(0.15)

                # Verify tabRemoved event synced into Python BrowserEngine._tabs immediately
                live_chrome_ids_in_py = {
                    getattr(s._raw_page, "chrome_tab_id", None)
                    for s in rt.browser._tabs.values()
                    if s.is_extension
                }
                self.assertNotIn(ext_closed_id, live_chrome_ids_in_py)

                # Verify listTabs({stale: true}) dry-run shows buckets cleanly without closing anything
                stale_view = rt.execute({"listTabs": {"stale": True}})
                self.assertIn("# tabs-lifecycle", stale_view)
                self.assertIn(f"@tab id={login_id}", stale_view)
                self.assertIn("bucket=C", stale_view)

                # 3. Park sweep at +25 min (1500s):
                # - tEph (Bucket A, idle >= 180s) reaps in safe-reap, or stays in park mode
                # - tClean (Bucket B, idle 1500s >= 1200s < 3600s) is DISCARDED (parked), NOT closed
                # - tDirty (dirty DOM probe) is upgraded to Bucket C -> NOT discarded!
                now_ms = int(time.time() * 1000)
                park_res = rt.run_maintenance_sweep(
                    mode="park",
                    now_ms=now_ms + 1500 * 1000,
                )
                chrome_park = park_res["chrome"]
                self.assertIn(clean_id, chrome_park["parkedTabIds"])
                self.assertNotIn(dirty_id, chrome_park["parkedTabIds"])
                self.assertNotIn(touched_id, chrome_park["parkedTabIds"])
                self.assertEqual(len(chrome_park["reapedTabs"]), 0)

                # 4. Active-owner guard: even at +70 min (4200s), if agy_b owner was active 60s ago, tClean is NOT reaped!
                # Meanwhile agy_a IS idle 70 min -> recycled_id reaps and agy_a retires automatically!
                b_client = rt.browser.clients.client_for(agy_b)
                a_client = rt.browser.clients.client_for(agy_a)
                a_client.last_active = now_ms / 1000.0
                b_client.last_active = (now_ms + 4200 * 1000) / 1000.0 - 60.0
                guarded_res = rt.run_maintenance_sweep(
                    mode="safe-reap",
                    now_ms=now_ms + 4200 * 1000,
                )
                reaped_ids_guarded = {r["tabId"] for r in guarded_res["chrome"]["reapedTabs"]}
                # Ephemeral Bucket A + idle agy_a's Bucket B reap, while active agy_b's Bucket B waits!
                self.assertIn(eph_id, reaped_ids_guarded)
                self.assertIn(recycled_id, reaped_ids_guarded)
                self.assertNotIn(clean_id, reaped_ids_guarded)
                # agy_a had only recycled_id (now reaped -> 0 tabs) and was idle > 1800s -> retired!
                self.assertIn(a_client.short_id, guarded_res["retiredIdleSessions"])
                self.assertIsNone(rt.browser.clients.by_short(a_client.short_id))

                # 5. Full safe-reap once agy_b owner is also idle (+70 min, owner idle 70 min):
                b_client.last_active = now_ms / 1000.0
                reap_res = rt.run_maintenance_sweep(
                    mode="safe-reap",
                    now_ms=now_ms + 4200 * 1000,
                )
                reaped_ids = {r["tabId"] for r in reap_res["chrome"]["reapedTabs"]}
                self.assertIn(clean_id, reaped_ids)
                # EVERY protected tab MUST survive!
                all_reaped = reaped_ids_guarded | reaped_ids
                for protected_id in (701, login_id, colab_id, kept_id, touched_id, ungrouped_id, dirty_id):
                    self.assertNotIn(protected_id, all_reaped, f"Protected tab {protected_id} must NEVER be reaped")
                # agy_b still has protected tabs -> stays registered!
                self.assertIsNotNone(rt.browser.clients.by_short(b_client.short_id))

                # 6. Soft-cap LRU overflow: open 3 clean tabs under agy_c, advance past parkIdleSec (1500s < reapIdleSec 3600s),
                # with maxIdleAgentTabs=1 -> oldest 2 reaped via idle-cap-lru!
                agy_c = CallerIdentity("Antigravity", os.getpid(), start, "lifecycle-c")
                cap_ids = json.loads(
                    rt.execute_for_client(
                        {
                            "code": (
                                'const c1 = await cua.createBrowserTab("chrome", "https://cap1.example.com");\n'
                                'const c2 = await cua.createBrowserTab("chrome", "https://cap2.example.com");\n'
                                'const c3 = await cua.createBrowserTab("chrome", "https://cap3.example.com");\n'
                                "return JSON.stringify([c1.id, c2.id, c3.id]);"
                            )
                        },
                        agy_c,
                    )
                )
                cap_now_ms = int(time.time() * 1000) + 1500 * 1000
                cap_res = rt.run_maintenance_sweep(
                    mode="safe-reap",
                    now_ms=cap_now_ms,
                    policy_override={"maxIdleAgentTabs": 1, "parkIdleSec": 1200, "reapIdleSec": 3600},
                )
                cap_reaped = [r for r in cap_res["chrome"]["reapedTabs"] if r["tabId"] in cap_ids]
                self.assertEqual(len(cap_reaped), 2)
                self.assertTrue(all(r["reason"] == "idle-cap-lru" for r in cap_reaped))

                # 7. Closed-tab audit log + reopenClosedTab undo
                closed_items = rt.browser.list_closed_tabs()
                closed_urls = [c["url"] for c in closed_items]
                self.assertIn("https://article.example.com/read", closed_urls)
                reopen_out = rt.execute({"reopenClosedTab": {"format": "json"}})
                reopened = json.loads(reopen_out)
                self.assertTrue(reopened["ok"])
                self.assertTrue(str(reopened["url"]).startswith("https://"))
            finally:
                stop_bg_node(node_proc, timeout=3.0)
                rt.shutdown()
                if prev_log is None:
                    os.environ.pop("FMU_CLOSED_TABS_LOG", None)
                else:
                    os.environ["FMU_CLOSED_TABS_LOG"] = prev_log

    def test_mv3_close_agent_tabs_and_oncreated_protect_user_watching_tabs(self) -> None:
        """closeAgentTabs/closeTab protect active/audible/pinned/userTouched/keep/playing-media tabs and onCreated avoids claiming user child tabs."""
        preamble = """
const state = {
  tabs: [
    { id: 901, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Clean Agent Tab", url: "https://work.example.com/1", status: "complete" },
    { id: 902, windowId: 90, groupId: 9, active: true, pinned: false, audible: false, discarded: false, title: "Active Video", url: "https://video.example.com/active", status: "complete" },
    { id: 903, windowId: 90, groupId: 9, active: false, pinned: false, audible: true, discarded: false, title: "Audible Video", url: "https://video.example.com/audible", status: "complete" },
    { id: 904, windowId: 90, groupId: 9, active: false, pinned: true, audible: false, discarded: false, title: "Pinned Tab", url: "https://video.example.com/pinned", status: "complete" },
    { id: 905, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "User Touched Video", url: "https://video.example.com/touched", status: "complete" },
    { id: 906, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Kept Handoff", url: "https://video.example.com/kept", status: "complete" },
    { id: 907, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Muted Playing Video", url: "https://video.example.com/muted-playing", status: "complete" },
    { id: 908, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Reopened Tab", url: "https://video.example.com/reopened", status: "complete" },
    { id: 909, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Untouched Opener", url: "https://work.example.com/opener", status: "complete" }
  ],
  groups: [{ id: 9, windowId: 90, title: "Antigravity · test-sess", collapsed: false }],
  storage: {},
  playingMediaTabIds: [907],
  removedIds: [],
  ungroupedIds: [],
  bridgeEvents: [],
  listeners: { onCreated: [], onUpdated: [], onActivated: [], onRemoved: [] }
};
globalThis.WebSocket = class {
  constructor() { this.readyState = 1; }
  send(msg) { state.bridgeEvents.push(JSON.parse(msg)); }
  close() {}
};
globalThis.WebSocket.OPEN = 1;
globalThis.WebSocket.CONNECTING = 0;
globalThis.chrome = {
  runtime: { id: "fmu-test-ext", onStartup: { addListener: () => {} }, onInstalled: { addListener: () => {} } },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  storage: { session: { async get(k) { return { [k]: state.storage[k] }; }, async set(o) { Object.assign(state.storage, o); } } },
  tabs: {
    query: async () => state.tabs.slice(),
    get: async (id) => {
      const found = state.tabs.find(t => t.id === id);
      if (!found) throw new Error("No tab with id: " + id);
      return found;
    },
    ungroup: async (tabIds) => {
      const ids = Array.isArray(tabIds) ? tabIds : [tabIds];
      for (const tid of ids) {
        state.ungroupedIds.push(tid);
        const f = state.tabs.find(t => t.id === tid);
        if (f) f.groupId = -1;
      }
    },
    remove: async (id) => {
      state.removedIds.push(id);
      state.tabs = state.tabs.filter(t => t.id !== id);
      for (const fn of state.listeners.onRemoved) fn(id);
    },
    onCreated: { addListener: (fn) => state.listeners.onCreated.push(fn) },
    onUpdated: { addListener: (fn) => state.listeners.onUpdated.push(fn) },
    onActivated: { addListener: (fn) => state.listeners.onActivated.push(fn) },
    onRemoved: { addListener: (fn) => state.listeners.onRemoved.push(fn) }
  },
  tabGroups: {
    get: async (gid) => state.groups.find(g => g.id === gid),
    query: async () => state.groups,
    update: async (gid, opts) => Object.assign(state.groups[0], opts)
  },
  windows: { getAll: async () => [{ id: 90, focused: false }] },
  scripting: {
    executeScript: async (opts) => {
      const tid = opts && opts.target ? opts.target.tabId : null;
      return [{ result: state.playingMediaTabIds.includes(tid) }];
    }
  },
  debugger: {
    attach: async () => ({}),
    detach: async () => ({}),
    sendCommand: async (target, method) => {
      if (method === "Page.close") {
        state.removedIds.push(target.tabId);
        state.tabs = state.tabs.filter(t => t.id !== target.tabId);
        for (const fn of state.listeners.onRemoved) fn(target.tabId);
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} }
  }
};
"""
        body = """
async function run() {
  const owner = "antigravity:123:456:test-sess";
  await claimTab(901, owner, true, "antigravity1");
  await claimTab(902, owner, true, "antigravity1");
  await claimTab(903, owner, true, "antigravity1");
  await claimTab(904, owner, true, "antigravity1");
  await claimTab(905, owner, true, "antigravity1", { userTouched: true });
  await claimTab(906, owner, true, "antigravity1", { keep: true, keepReason: "handoff" });
  await claimTab(907, owner, true, "antigravity1");
  await claimTab(908, "", false, "", { userTouched: true, keep: true, keepReason: "reopened" });
  await claimTab(909, owner, true, "antigravity1");

  // Child A (910): foreground user click from untouched agent tab 909 (not in-flight) -> keeps FMU lineage but stays userTouched-protected
  const childFg = { id: 910, windowId: 90, groupId: -1, openerTabId: 909, active: true, pinned: false, audible: false, discarded: false, title: "User Clicked Video", url: "https://video.example.com/child-fg", status: "complete" };
  state.tabs.push(childFg);
  for (const fn of state.listeners.onCreated) fn(childFg);
  for (const fn of state.listeners.onActivated) fn({ tabId: 910, windowId: 90 });

  // Child B (911): Cmd+click background tab from userTouched tab 905 -> must NOT become opened:true
  const childFromTouched = { id: 911, windowId: 90, groupId: -1, openerTabId: 905, active: false, pinned: false, audible: false, discarded: false, title: "Cmd+Click Video", url: "https://video.example.com/child-bg-touched", status: "complete" };
  state.tabs.push(childFromTouched);
  for (const fn of state.listeners.onCreated) fn(childFromTouched);

  // Child C (912): race where tab created active:false, then immediately activated before onCreated async finishes
  const childRace = { id: 912, windowId: 90, groupId: 9, openerTabId: 909, active: false, pinned: false, audible: false, discarded: false, title: "Race Activated Video", url: "https://video.example.com/child-race", status: "complete" };
  state.tabs.push(childRace);
  for (const fn of state.listeners.onCreated) fn(childRace);
  for (const fn of state.listeners.onActivated) fn({ tabId: 912, windowId: 90 });

  // Child D (913): true background popup from untouched agent tab 909 -> SHOULD be claimed & closed
  const childPopup = { id: 913, windowId: 90, groupId: 9, openerTabId: 909, active: false, pinned: false, audible: false, discarded: false, title: "Ad Popup", url: "https://ads.example.com/pop", status: "complete" };
  state.tabs.push(childPopup);
  for (const fn of state.listeners.onCreated) fn(childPopup);

  // Let async onCreated/onActivated listeners settle, then simulate user switching away from 910 & 912
  await new Promise(r => setTimeout(r, 40));
  childFg.active = false;
  childRace.active = false;

  // 1. closeTab without force must protect audible (903), userTouched (905), and playing-media (907)
  const ctAudible = await handleRpc({ id: 1, method: "closeTab", params: { tabId: 903 } });
  const ctTouched = await handleRpc({ id: 2, method: "closeTab", params: { tabId: 905 } });
  const ctMedia = await handleRpc({ id: 3, method: "closeTab", params: { tabId: 907 } });

  // 2. closeAgentTabs for owner closes ONLY clean background agent tabs (901, 909, 913)
  const closeScoped = await handleRpc({ id: 4, method: "closeAgentTabs", params: { owner, groupTitle: "Antigravity · test-sess" } });

  // 3. closeAgentTabs(all: true) still protects 902..908, 910, 911, 912!
  const closeAll = await handleRpc({ id: 5, method: "closeAgentTabs", params: {} });

  // 4. closeTab with force: true still closes explicitly forced tab 907
  const ctForce = await handleRpc({ id: 6, method: "closeTab", params: { tabId: 907, force: true } });

  console.log("RESULT:" + JSON.stringify({
    ctAudible: ctAudible.result,
    ctTouched: ctTouched.result,
    ctMedia: ctMedia.result,
    closeScoped: closeScoped.result,
    closeAll: closeAll.result,
    ctForce: ctForce.result,
    removedIds: state.removedIds,
    remainingTabIds: state.tabs.map(t => t.id),
    reapedEvents: state.bridgeEvents.filter(e => e.type === "tabsReaped")
  }));
  process.exit(0);
}
run().catch(e => { console.error(e); process.exit(1); });
"""
        proc = run_bg_node(preamble, body, timeout=15.0)
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stderr}\n{proc.stdout}")
        res_line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT:")][-1]
        res = json.loads(res_line.split("RESULT:", 1)[1])

        self.assertFalse(res["ctAudible"]["closed"])
        self.assertEqual(res["ctAudible"]["protectedReason"], "audible")
        self.assertFalse(res["ctTouched"]["closed"])
        self.assertEqual(res["ctTouched"]["protectedReason"], "user-touched")
        self.assertFalse(res["ctMedia"]["closed"])
        self.assertEqual(res["ctMedia"]["protectedReason"], "playing-media")

        self.assertEqual(sorted(res["closeScoped"]["tabIds"]), [901, 909, 913])
        self.assertEqual(res["closeScoped"]["closedCount"], 3)
        self.assertEqual(len(res["closeScoped"]["closedTabs"]), 3)
        self.assertTrue(all(c["reason"] == "close-agent-tabs" for c in res["closeScoped"]["closedTabs"]))
        self.assertTrue(res["reapedEvents"], "closeAgentTabs should emit tabsReaped audit event")

        self.assertEqual(res["closeAll"]["closedCount"], 0)
        self.assertTrue(res["ctForce"]["closed"])
        self.assertEqual(sorted(res["remainingTabIds"]), [902, 903, 904, 905, 906, 908, 910, 911, 912])

    def test_mv3_custom_group_persistence_forced_menubar_close_and_focus_guards(self) -> None:
        """Persisted custom group titles survive claim loss; force:true closes protected agent tabs while keeping user tabs; a claimless group tab needs ledger proof; in-flight popups & file choosers do not steal focus."""
        preamble = """
const localStore = {};
const state = {
  tabs: [
    { id: 1001, windowId: 100, groupId: -1, active: true, pinned: false, audible: false, discarded: false, title: "User Tab", url: "https://user.example.com/", status: "complete" },
    { id: 1002, windowId: 100, groupId: 20, active: false, pinned: false, audible: false, discarded: true, title: "Custom Group Orphan", url: "https://book.cathaypacific.com/", status: "complete" },
    { id: 1003, windowId: 100, groupId: 21, active: false, pinned: false, audible: false, discarded: false, title: "Kept Custom Tab", url: "https://www.1point3acres.com/next/daily-question", status: "complete" },
    { id: 1004, windowId: 100, groupId: 21, active: false, pinned: false, audible: false, discarded: false, title: "User Reopened Tab", url: "https://user.example.com/reopened", status: "complete" },
    { id: 1005, windowId: 100, groupId: 21, active: false, pinned: false, audible: false, discarded: false, title: "Agent Opener Tab", url: "https://app.example.com/oauth", status: "complete" }
  ],
  groups: [
    { id: 20, windowId: 100, title: "rf-cx-1796539545614", collapsed: false },
    { id: 21, windowId: 100, title: "1point3acres", collapsed: false }
  ],
  removedIds: [],
  movedCalls: [],
  updatedCalls: [],
  groupedCalls: [],
  cdpCommands: [],
  listeners: { onCreated: [], onUpdated: [], onActivated: [], onRemoved: [] }
};
globalThis.WebSocket = class {
  constructor() { this.readyState = 1; }
  send() {}
  close() {}
};
globalThis.WebSocket.OPEN = 1;
globalThis.WebSocket.CONNECTING = 0;
globalThis.chrome = {
  runtime: { id: "fmu-test-ext", onStartup: { addListener: () => {} }, onInstalled: { addListener: () => {} } },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  storage: {
    local: {
      async get(k) { return { [k]: localStore[k] }; },
      async set(o) { Object.assign(localStore, o); }
    },
    session: {
      async get() { return {}; },
      async set() {}
    }
  },
  tabs: {
    query: async (q = {}) => state.tabs.filter(t => (q.windowId === undefined || t.windowId === q.windowId) && (q.active === undefined || t.active === q.active)),
    get: async (id) => {
      const found = state.tabs.find(t => t.id === id);
      if (!found) throw new Error("No tab with id: " + id);
      return found;
    },
    update: async (id, opts) => {
      state.updatedCalls.push({ id, opts });
      const found = state.tabs.find(t => t.id === id);
      if (found && opts.active) {
        for (const t of state.tabs) if (t.windowId === found.windowId) t.active = (t.id === id);
        for (const fn of state.listeners.onActivated) fn({ tabId: id, windowId: found.windowId });
      }
      return found;
    },
    move: async (id, opts) => {
      state.movedCalls.push({ id, opts });
      const found = state.tabs.find(t => t.id === id);
      if (found && opts.windowId !== undefined) found.windowId = opts.windowId;
      return found;
    },
    group: async (opts) => {
      state.groupedCalls.push(opts);
      const gid = opts.groupId !== undefined ? opts.groupId : 21;
      for (const tid of opts.tabIds || []) {
        const f = state.tabs.find(t => t.id === tid);
        if (f) f.groupId = gid;
      }
      return gid;
    },
    ungroup: async (tabIds) => {
      for (const tid of Array.isArray(tabIds) ? tabIds : [tabIds]) {
        const f = state.tabs.find(t => t.id === tid);
        if (f) f.groupId = -1;
      }
    },
    remove: async (id) => {
      state.removedIds.push(id);
      state.tabs = state.tabs.filter(t => t.id !== id);
      for (const fn of state.listeners.onRemoved) fn(id);
    },
    onCreated: { addListener: (fn) => state.listeners.onCreated.push(fn) },
    onUpdated: { addListener: (fn) => state.listeners.onUpdated.push(fn) },
    onActivated: { addListener: (fn) => state.listeners.onActivated.push(fn) },
    onRemoved: { addListener: (fn) => state.listeners.onRemoved.push(fn) }
  },
  tabGroups: {
    get: async (gid) => state.groups.find(g => g.id === gid),
    query: async () => state.groups,
    update: async (gid, opts) => {
      const g = state.groups.find(x => x.id === gid);
      if (g) Object.assign(g, opts);
      return g;
    }
  },
  windows: {
    getAll: async () => [{ id: 100, focused: true }],
    update: async () => ({})
  },
  scripting: { executeScript: async () => [{ result: false }] },
  debugger: {
    attach: async () => ({}),
    detach: async () => ({}),
    sendCommand: async (target, method, params) => {
      state.cdpCommands.push({ tabId: target.tabId, method, params });
      if (method === "Page.close") {
        state.removedIds.push(target.tabId);
        state.tabs = state.tabs.filter(t => t.id !== target.tabId);
        for (const fn of state.listeners.onRemoved) fn(target.tabId);
      }
      return {};
    },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} }
  }
};
"""
        body = """
async function run() {
  // 1. Remember custom group titles in persistent chrome.storage.local (even if tab 1002 has no claim)
  await rememberAgentGroupTitle("rf-cx-1796539545614");
  await rememberAgentGroupTitle("1point3acres");
  await claimTab(1003, "antigravity:1:2:1point3acres", true, "antigravity18", { keep: true, keepReason: "Daily question follow-up" });
  await claimTab(1004, "", false, "", { userTouched: true, keep: true, keepReason: "reopened" });
  await claimTab(1005, "antigravity:1:2:1point3acres", true, "antigravity18");

  // 2. Simulate in-flight agent action on 1005 spawning a foreground same-window tab (1006) and a separate popup window tab (1007)
  agentActionRestoreTab.set(100, 1001);
  inFlightRpcCounts.set(1005, 1);
  const tabSameWin = { id: 1006, windowId: 100, groupId: -1, openerTabId: 1005, active: true, pinned: false, audible: false, discarded: false, title: "Target Blank", url: "https://target.example.com/blank", status: "complete" };
  state.tabs.push(tabSameWin);
  for (const fn of state.listeners.onCreated) fn(tabSameWin);
  for (const fn of state.listeners.onActivated) fn({ tabId: 1006, windowId: 100 });

  const tabPopupWin = { id: 1007, windowId: 200, groupId: -1, openerTabId: 1005, active: true, pinned: false, audible: false, discarded: false, title: "OAuth Popup", url: "https://accounts.google.com/o/oauth2", status: "complete" };
  state.tabs.push(tabPopupWin);
  for (const fn of state.listeners.onCreated) fn(tabPopupWin);
  await new Promise(r => setTimeout(r, 40));
  inFlightRpcCounts.delete(1005);

  const activeAfterPopups = state.tabs.find(t => t.windowId === 100 && t.active)?.id;
  const claim1006 = agentTabClaims.get(1006);
  const claim1007 = agentTabClaims.get(1007);
  const customGroupRecognized = await isAgentGroupId(20);

  // 3. Forced menu-bar closeAgentTabs closes kept agent tab (1003), opener (1005), and agent popups (1006, 1007), while keeping user tab (1001), reopened user tab (1004), and the claimless custom-group tab (1002)
  const forcedClose = await handleRpc({ id: 10, method: "closeAgentTabs", params: { force: true } });
  const remainingAfterForced = state.tabs.map(t => t.id);

  // 4. Durable-ledger proof (same window + origin) restores the lost claim, so 1002 closes too
  const ledgerClose = await handleRpc({ id: 11, method: "closeAgentTabs", params: { force: true, ledgerClaims: [
    { tabId: 1002, windowId: 100, urlOrigin: "https://book.cathaypacific.com", owner: "antigravity:1:2:rf", agent: "antigravity18" },
    { tabId: 1001, windowId: 100, urlOrigin: "https://other.example.com", owner: "antigravity:1:2:rf" }
  ] } });

  console.log("RESULT:" + JSON.stringify({
    storedGroupTitles: localStore[AGENT_GROUP_TITLES_KEY],
    customGroupRecognized,
    activeAfterPopups,
    claim1006Touched: Boolean(claim1006 && claim1006.userTouched),
    claim1007Touched: Boolean(claim1007 && claim1007.userTouched),
    movedIds: state.movedCalls.map(m => m.id),
    forcedClosedIds: forcedClose.result.tabIds,
    remainingAfterForced,
    ledgerClosedIds: ledgerClose.result.tabIds,
    remainingTabIds: state.tabs.map(t => t.id)
  }));
  process.exit(0);
}
run().catch(e => { console.error(e); process.exit(1); });
"""
        proc = run_bg_node(preamble, body, timeout=15.0)
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stderr}\n{proc.stdout}")
        res_line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT:")][-1]
        res = json.loads(res_line.split("RESULT:", 1)[1])

        self.assertIn("rf-cx-1796539545614", res["storedGroupTitles"])
        self.assertTrue(res["customGroupRecognized"])
        self.assertEqual(res["activeAfterPopups"], 1001)
        self.assertFalse(res["claim1006Touched"])
        self.assertFalse(res["claim1007Touched"])
        self.assertIn(1007, res["movedIds"])
        self.assertEqual(sorted(res["forcedClosedIds"]), [1003, 1005, 1006, 1007])
        self.assertEqual(sorted(res["remainingAfterForced"]), [1001, 1002, 1004], "group title alone is not ownership proof")
        self.assertEqual(res["ledgerClosedIds"], [1002], "ledger proof with a mismatched origin (1001) is refused")
        self.assertEqual(sorted(res["remainingTabIds"]), [1001, 1004])

    def test_close_agent_tabs_forwards_force_flag(self) -> None:
        """Runtime closeAgentTabs forwards force=True to the MV3 extension RPC."""
        calls: list[tuple[str, dict[str, Any]]] = []
        with tempfile.TemporaryDirectory(prefix="fmu-close-force-") as tmp, mock.patch.dict(
            os.environ, {"FMU_TAB_LEDGER": str(Path(tmp) / "agent-tabs.json")}
        ):
            rt = FasterMacUseRuntime()
            try:
                class _StubBridge:
                    def ensure_preferred_port(self) -> None:
                        pass
                    def is_connected(self) -> bool:
                        return True
                    def wait_connected(self, timeout: float = 2.0) -> bool:
                        return True
                    def call_rpc(self, method: str, params: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
                        calls.append((method, dict(params)))
                        return {"tabIds": [501], "closedCount": 1, "closedTabs": []}
                    def shutdown(self) -> None:
                        pass

                rt.browser._ext_bridge_inst = _StubBridge()  # type: ignore[assignment]
                out = rt.execute({"closeAgentTabs": True, "all": True, "force": True})
                self.assertIn("chrome=1", out)
                self.assertEqual(calls, [("closeAgentTabs", {"force": True})])
            finally:
                rt.shutdown()

    def test_mv3_auto_mute_audio_policy(self) -> None:
        """MV3 auto-mutes audible background agent tabs by default, respects audio opt-out, user tabs, active/touched tabs, manual unmute, and setTabMuted."""
        preamble = """
const state = {
  nextId: 1110,
  nextGroupId: 50,
  tabs: [
    { id: 1103, windowId: 90, groupId: -1, active: false, pinned: false, audible: false, mutedInfo: { muted: false }, discarded: false, title: "User Music", url: "https://music.example.com/", status: "complete" },
    { id: 1104, windowId: 90, groupId: 50, active: true, pinned: false, audible: false, mutedInfo: { muted: false }, discarded: false, title: "Active Agent Tab", url: "https://video.example.com/active", status: "complete" },
    { id: 1105, windowId: 90, groupId: 50, active: false, pinned: false, audible: false, mutedInfo: { muted: false }, discarded: false, title: "Touched Agent Tab", url: "https://video.example.com/touched", status: "complete" },
    { id: 1106, windowId: 90, groupId: 50, active: false, pinned: false, audible: false, mutedInfo: { muted: false }, discarded: false, title: "Unclaimed Agent Group Tab", url: "https://video.example.com/orphan", status: "complete" }
  ],
  groups: [{ id: 50, windowId: 90, title: "Agent", collapsed: false }],
  storage: {},
  muteUpdates: [],
  bridgeEvents: [],
  listeners: { onCreated: [], onUpdated: [], onActivated: [], onRemoved: [] }
};
globalThis.WebSocket = class {
  constructor() { this.readyState = 1; }
  send(msg) { state.bridgeEvents.push(JSON.parse(msg)); }
  close() {}
};
globalThis.WebSocket.OPEN = 1;
globalThis.WebSocket.CONNECTING = 0;
globalThis.chrome = {
  runtime: { id: "fmu-test-ext", onStartup: { addListener: () => {} }, onInstalled: { addListener: () => {} } },
  alarms: { create: () => {}, onAlarm: { addListener: () => {} } },
  storage: {
    session: { async get(k) { return { [k]: state.storage[k] }; }, async set(o) { Object.assign(state.storage, o); } },
    local: { async get(k) { return { [k]: state.storage[k] }; }, async set(o) { Object.assign(state.storage, o); } }
  },
  tabs: {
    query: async (q) => state.tabs.filter(t => (!q || q.groupId === undefined || t.groupId === q.groupId)),
    get: async (id) => {
      const f = state.tabs.find(t => t.id === id);
      if (!f) throw new Error("No tab: " + id);
      return f;
    },
    create: async (opts) => {
      const id = state.nextId++;
      const nt = {
        id,
        windowId: opts.windowId || 90,
        groupId: -1,
        active: Boolean(opts.active),
        pinned: false,
        audible: false,
        mutedInfo: { muted: false },
        discarded: false,
        title: String(opts.url || ""),
        url: String(opts.url || "about:blank"),
        status: "complete"
      };
      state.tabs.push(nt);
      for (const fn of state.listeners.onCreated) fn(nt);
      return nt;
    },
    update: async (id, opts) => {
      const f = state.tabs.find(t => t.id === id);
      if (!f) throw new Error("No tab: " + id);
      if (opts && opts.url !== undefined) f.url = opts.url;
      if (opts && opts.muted !== undefined) {
        state.muteUpdates.push({ id, muted: Boolean(opts.muted) });
        f.mutedInfo = { muted: Boolean(opts.muted), reason: "extension", extensionId: "fmu-test-ext" };
        for (const fn of state.listeners.onUpdated) fn(id, { mutedInfo: f.mutedInfo }, f);
      }
      return f;
    },
    group: async (opts) => {
      const gid = (opts && opts.groupId !== undefined) ? opts.groupId : 50;
      const ids = Array.isArray(opts && opts.tabIds) ? opts.tabIds : [opts.tabIds];
      for (const tid of ids) {
        const f = state.tabs.find(t => t.id === tid);
        if (f) f.groupId = gid;
      }
      return gid;
    },
    onCreated: { addListener: (fn) => state.listeners.onCreated.push(fn) },
    onUpdated: { addListener: (fn) => state.listeners.onUpdated.push(fn) },
    onActivated: { addListener: (fn) => state.listeners.onActivated.push(fn) },
    onRemoved: { addListener: (fn) => state.listeners.onRemoved.push(fn) }
  },
  tabGroups: {
    get: async (gid) => state.groups.find(g => g.id === gid),
    query: async (q) => state.groups.filter(g => (!q || q.title === undefined || g.title === q.title)),
    update: async (gid, opts) => Object.assign(state.groups[0], opts)
  },
  windows: { getAll: async () => [{ id: 90, focused: false }] },
  debugger: {
    attach: async () => ({}),
    detach: async () => ({}),
    sendCommand: async () => ({}),
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} }
  }
};
"""
        body = """
async function run() {
  await claimTab(1104, "owner1", true, "agent1");
  await claimTab(1105, "owner1", true, "agent1", { userTouched: true });

  // 1. Default agent-opened silent tab is NOT pre-muted
  const c1 = await handleRpc({
    id: 1,
    method: "createBrowserTab",
    params: { url: "https://video.example.com/auto", sessionName: "Agent", owner: "owner1", focusEmulation: false, skipPreview: true }
  });
  const tAutoId = c1.result.tabId;
  const mutedBeforeAudio = state.muteUpdates.length;

  // 2. When it starts playing audio, FMU auto-mutes it
  const tAuto = state.tabs.find(t => t.id === tAutoId);
  tAuto.audible = true;
  for (const fn of state.listeners.onUpdated) fn(tAutoId, { audible: true }, tAuto);
  await new Promise(r => setTimeout(r, 30));
  const autoMutedNow = Boolean(tAuto.mutedInfo && tAuto.mutedInfo.muted);
  const autoClaimAfterMute = Object.assign({}, agentTabClaims.get(tAutoId));

  // 3. User manually unmutes -> FMU marks allowAudio=true and does NOT re-mute on subsequent audible events
  tAuto.mutedInfo = { muted: false, reason: "user" };
  for (const fn of state.listeners.onUpdated) fn(tAutoId, { mutedInfo: tAuto.mutedInfo }, tAuto);
  await new Promise(r => setTimeout(r, 30));
  for (const fn of state.listeners.onUpdated) fn(tAutoId, { audible: true }, tAuto);
  await new Promise(r => setTimeout(r, 30));
  const stayedUnmutedAfterUser = Boolean(tAuto.mutedInfo && !tAuto.mutedInfo.muted);

  // 4. Tab opened with allowAudio: true is NOT auto-muted when audible
  const c2 = await handleRpc({
    id: 2,
    method: "createBrowserTab",
    params: { url: "https://video.example.com/needed", sessionName: "Agent", owner: "owner1", allowAudio: true, focusEmulation: false, skipPreview: true }
  });
  const tAllowId = c2.result.tabId;
  const tAllow = state.tabs.find(t => t.id === tAllowId);
  tAllow.audible = true;
  for (const fn of state.listeners.onUpdated) fn(tAllowId, { audible: true }, tAllow);
  await new Promise(r => setTimeout(r, 30));
  const allowTabMuted = Boolean(tAllow.mutedInfo && tAllow.mutedInfo.muted);

  // 5. User tab (1103), active agent tab (1104), and userTouched tab (1105) must NOT be auto-muted;
  //    unclaimed background tab in Agent group (1106) SHOULD be auto-muted
  for (const tid of [1103, 1104, 1105, 1106]) {
    const tab = state.tabs.find(t => t.id === tid);
    tab.audible = true;
    for (const fn of state.listeners.onUpdated) fn(tid, { audible: true }, tab);
  }
  await new Promise(r => setTimeout(r, 30));

  // 6. Explicit setTabMuted toggles mute/unmute and updates allowAudio
  const mOn = await handleRpc({ id: 3, method: "setTabMuted", params: { tabId: tAllowId, muted: true } });
  const mOff = await handleRpc({ id: 4, method: "setTabMuted", params: { tabId: tAllowId, muted: false } });
  for (const fn of state.listeners.onUpdated) fn(tAllowId, { audible: true }, tAllow);
  await new Promise(r => setTimeout(r, 30));

  const listed = await handleRpc({ id: 5, method: "listTabs", params: {} });
  const info1106 = await handleRpc({ id: 6, method: "getTabInfo", params: { tabId: 1106 } });

  console.log("RESULT:" + JSON.stringify({
    mutedBeforeAudio,
    autoMutedNow,
    autoClaimAfterMute,
    stayedUnmutedAfterUser,
    allowTabMuted,
    muted1103: Boolean(state.tabs.find(t => t.id === 1103).mutedInfo.muted),
    muted1104: Boolean(state.tabs.find(t => t.id === 1104).mutedInfo.muted),
    muted1105: Boolean(state.tabs.find(t => t.id === 1105).mutedInfo.muted),
    muted1106: Boolean(state.tabs.find(t => t.id === 1106).mutedInfo.muted),
    mOn: mOn.result,
    mOff: mOff.result,
    allowFinalMuted: Boolean(tAllow.mutedInfo.muted),
    listed1106: listed.result.tabs.find(t => t.tabId === 1106),
    info1106: info1106.result,
    autoMuteEvents: state.bridgeEvents.filter(e => e.type === "tabAutoMuted").map(e => e.tabId),
    userUnmuteEvents: state.bridgeEvents.filter(e => e.type === "tabUserUnmuted").map(e => e.tabId)
  }));
  process.exit(0);
}
run().catch(e => { console.error(e); process.exit(1); });
"""
        proc = run_bg_node(preamble, body, timeout=15.0)
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stderr}\n{proc.stdout}")
        res_line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT:")][-1]
        res = json.loads(res_line.split("RESULT:", 1)[1])

        self.assertEqual(res["mutedBeforeAudio"], 0)
        self.assertTrue(res["autoMutedNow"])
        self.assertTrue(res["autoClaimAfterMute"]["autoMuted"])
        self.assertFalse(res["autoClaimAfterMute"]["allowAudio"])
        self.assertTrue(res["stayedUnmutedAfterUser"])
        self.assertFalse(res["allowTabMuted"])
        self.assertFalse(res["muted1103"])
        self.assertFalse(res["muted1104"])
        self.assertFalse(res["muted1105"])
        self.assertTrue(res["muted1106"])
        self.assertTrue(res["mOn"]["muted"])
        self.assertFalse(res["mOn"]["allowAudio"])
        self.assertFalse(res["mOff"]["muted"])
        self.assertTrue(res["mOff"]["allowAudio"])
        self.assertFalse(res["allowFinalMuted"])
        self.assertTrue(res["listed1106"]["audible"])
        self.assertTrue(res["listed1106"]["muted"])
        self.assertTrue(res["info1106"]["audible"])
        self.assertTrue(res["info1106"]["muted"])
        self.assertIn(1106, res["autoMuteEvents"])
        self.assertEqual(len(res["userUnmuteEvents"]), 1)

    def test_runtime_audio_option_and_mute_unmute_controls(self) -> None:
        """createBrowserTab audio option, tab.mute()/unmute(), and listTabs audio tags wire cleanly to MV3 RPCs."""
        rt = FasterMacUseRuntime()
        calls: list[tuple[str, dict[str, Any]]] = []
        try:
            class _StubBridge:
                port = 19222
                preferred_port = 19222
                port_fallback_reason = None

                def ensure_preferred_port(self) -> None:
                    pass

                def is_connected(self) -> bool:
                    return True

                def wait_connected(self, timeout: float = 2.0) -> bool:
                    return True

                def needs_runtime_js(self, **kwargs: Any) -> bool:
                    return False

                def call_rpc(
                    self,
                    method: str,
                    params: dict[str, Any],
                    timeout: float = 10.0,
                    check_stopped: bool = True,
                ) -> dict[str, Any]:
                    calls.append((method, dict(params)))
                    if method == "createBrowserTab":
                        return {
                            "tabId": 777,
                            "windowId": 90,
                            "groupId": 1,
                            "url": params.get("url") or "https://example.com/",
                            "title": "Video Page",
                            "batchResult": {
                                "url": params.get("url") or "https://example.com/",
                                "title": "Video Page",
                                "lines": [],
                                "warnings": [],
                            },
                        }
                    if method == "setTabMuted":
                        return {
                            "ok": True,
                            "tabId": params["tabId"],
                            "muted": bool(params["muted"]),
                            "allowAudio": not bool(params["muted"]),
                        }
                    if method == "listTabs":
                        return {
                            "tabs": [
                                {"tabId": 777, "windowId": 90, "groupTitle": "Agent", "active": False, "audible": True, "muted": True, "title": "Muted Tab", "url": "https://video.example.com/1"},
                                {"tabId": 778, "windowId": 90, "groupTitle": "Agent", "active": False, "audible": True, "muted": False, "title": "Audible Tab", "url": "https://video.example.com/2"},
                            ]
                        }
                    return {"ok": True}

                def shutdown(self) -> None:
                    pass

            rt.browser._ext_bridge_inst = _StubBridge()  # type: ignore[assignment]
            rt.execute({
                "code": (
                    'const tab = cua.createBrowserTab("chrome", "https://video.example.com/1", { audio: true });\n'
                    "tab.mute();\n"
                    "tab.unmute();\n"
                )
            })
            create_calls = [p for m, p in calls if m == "createBrowserTab"]
            self.assertEqual(len(create_calls), 1)
            self.assertTrue(create_calls[0].get("allowAudio"))
            mute_calls = [p for m, p in calls if m == "setTabMuted"]
            self.assertEqual(mute_calls, [{"tabId": 777, "muted": True}, {"tabId": 777, "muted": False}])

            tab_list = rt.browser.list_tabs()
            self.assertIn("[muted]", tab_list)
            self.assertIn("[audible]", tab_list)
        finally:
            rt.shutdown()

    def test_empty_idle_headless_browser_reaped_after_manual_close(self) -> None:
        rt = FasterMacUseRuntime()
        try:
            eng = rt.browser
            fake_browser = _FakePlaywrightBrowser()
            fake_pw = _FakePlaywright()
            eng._raw_browser = fake_browser
            eng._pw = fake_pw
            eng._is_cdp_chrome = False

            page = _FakePlaywrightPage("https://example.com")
            sess = BrowserTabSession(eng, "t1", page, object(), last_url=page.url, is_extension=False)
            eng._tabs = {"t1": sess}

            eng.close_tab("t1")
            self.assertTrue(page.is_closed())
            self.assertIsNotNone(eng._headless_empty_since)

            t0 = eng._headless_empty_since
            assert t0 is not None
            # Still warm before blankIdleSec elapses.
            warm = eng.sweep_tabs(
                now_ms=int((t0 + 30) * 1000),
                policy_override={"mode": "safe-reap", "blankIdleSec": 180},
            )
            self.assertFalse(warm["headless"]["browserClosed"])
            self.assertFalse(fake_browser.closed)

            # Reaped once blankIdleSec elapses, even with 0 open headless tabs.
            cold = eng.sweep_tabs(
                now_ms=int((t0 + 200) * 1000),
                policy_override={"mode": "safe-reap", "blankIdleSec": 180},
            )
            self.assertTrue(cold["headless"]["browserClosed"])
            self.assertTrue(fake_browser.closed)
            self.assertTrue(fake_pw.stopped)

            # External CDP Chrome must never be closed by idle headless sweeps.
            cdp_browser = _FakePlaywrightBrowser()
            cdp_pw = _FakePlaywright()
            eng._raw_browser = cdp_browser
            eng._pw = cdp_pw
            eng._is_cdp_chrome = True
            cdp_res = eng.sweep_tabs(now_ms=int((t0 + 500) * 1000), force_safe_reap=True)
            self.assertFalse(cdp_res["headless"]["browserClosed"])
            self.assertFalse(cdp_browser.closed)
            eng._raw_browser = None
            eng._pw = None
            eng._is_cdp_chrome = False
        finally:
            rt.shutdown()

    def test_evict_dead_browser_reaps_surviving_headless_tree_and_launch_failure(self) -> None:
        from fmu.browser_engine import _live_matching_pids, _snapshot_pid_tree

        def _spawn_tree() -> tuple[subprocess.Popen[str], int]:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import subprocess, sys, time; "
                    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    "print(c.pid, flush=True); time.sleep(60)",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            assert proc.stdout is not None
            child_pid = int(proc.stdout.readline().strip())
            return proc, child_pid

        class _FailingStopPw:
            def __init__(self, proc: subprocess.Popen[str]) -> None:
                self._connection = type("Conn", (), {"_transport": type("Tr", (), {"_proc": proc})()})()

            def stop(self) -> None:
                raise RuntimeError("simulated driver stop hang")

        rt = FasterMacUseRuntime()
        procs: list[subprocess.Popen[str]] = []
        child_pids: list[int] = []
        try:
            eng = rt.browser
            # 1. Headless mode: evicting a wedged driver kills both driver and descendant.
            driver, child_pid = _spawn_tree()
            procs.append(driver)
            child_pids.append(child_pid)
            snap = _snapshot_pid_tree(driver.pid, include_descendants=True)
            self.assertIn(driver.pid, snap)
            self.assertIn(child_pid, snap)

            eng._raw_browser = _FakePlaywrightBrowser()
            eng._pw = _FailingStopPw(driver)
            eng._pw_driver_pid = driver.pid
            eng._pw_driver_start = snap[driver.pid]
            eng._is_cdp_chrome = False
            eng._evict_dead_browser()
            driver.wait(timeout=3.0)
            self.assertEqual(_live_matching_pids(snap), [])

            # 2. External CDP mode: only driver is terminated; external child is untouched.
            cdp_driver, ext_child_pid = _spawn_tree()
            procs.append(cdp_driver)
            child_pids.append(ext_child_pid)
            ext_snap = _snapshot_pid_tree(ext_child_pid, include_descendants=False)
            eng._raw_browser = _FakePlaywrightBrowser()
            eng._pw = _FailingStopPw(cdp_driver)
            eng._pw_driver_pid = cdp_driver.pid
            eng._pw_driver_start = _snapshot_pid_tree(cdp_driver.pid, include_descendants=False)[cdp_driver.pid]
            eng._is_cdp_chrome = True
            eng._evict_dead_browser()
            cdp_driver.wait(timeout=3.0)
            self.assertEqual(_live_matching_pids(_snapshot_pid_tree(cdp_driver.pid, include_descendants=False)), [])
            self.assertEqual(_live_matching_pids(ext_snap), [ext_child_pid])

            # 3. Launch failure cleans up started Playwright driver instead of leaking it.
            leak_driver, leak_child_pid = _spawn_tree()
            procs.append(leak_driver)
            child_pids.append(leak_child_pid)
            leak_snap = _snapshot_pid_tree(leak_driver.pid, include_descendants=True)

            class _FailingLaunchPw(_FailingStopPw):
                def __init__(self, proc: subprocess.Popen[str]) -> None:
                    super().__init__(proc)
                    self.chromium = type(
                        "Chr",
                        (),
                        {"launch": staticmethod(lambda **kw: (_ for _ in ()).throw(RuntimeError("launch boom")))},
                    )()

            fake_ctx = type("Ctx", (), {"start": staticmethod(lambda: _FailingLaunchPw(leak_driver))})
            with mock.patch("playwright.sync_api.sync_playwright", return_value=fake_ctx()):
                with self.assertRaisesRegex(RuntimeError, "launch boom"):
                    eng._ensure_browser("headless")
            leak_driver.wait(timeout=3.0)
            self.assertEqual(_live_matching_pids(leak_snap), [])
            self.assertIsNone(eng._pw)
            self.assertIsNone(eng._pw_driver_pid)
        finally:
            import signal as _sig

            for cpid in child_pids:
                try:
                    os.kill(cpid, _sig.SIGKILL)
                except OSError:
                    pass
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=2.0)
            rt.shutdown()

    def test_shutdown_force_kills_tracked_tree_when_worker_wedged(self) -> None:
        import threading
        from fmu.browser_engine import BrowserEngine, _live_matching_pids, _snapshot_pid_tree

        eng = BrowserEngine()
        started = threading.Event()
        release = threading.Event()
        bridge_closed = False

        class _StubBridge:
            def shutdown(self) -> None:
                nonlocal bridge_closed
                bridge_closed = True

        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import subprocess, sys, time; "
                "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                "print(c.pid, flush=True); time.sleep(60)",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        child_pid: int | None = None
        try:
            assert proc.stdout is not None
            child_pid = int(proc.stdout.readline().strip())
            snap = _snapshot_pid_tree(proc.pid, include_descendants=True)
            self.assertIn(child_pid, snap)

            eng._pw_driver_pid = proc.pid
            eng._pw_driver_start = snap[proc.pid]
            eng._is_cdp_chrome = False
            eng._ext_bridge_inst = _StubBridge()  # type: ignore[assignment]

            def _wedge() -> None:
                started.set()
                release.wait(timeout=10.0)

            eng._cmd_q.put((_wedge, None, None))
            self.assertTrue(started.wait(timeout=2.0))

            t0 = time.monotonic()
            eng.shutdown(timeout_s=0.3)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 4.0)
            proc.wait(timeout=3.0)
            self.assertEqual(_live_matching_pids(snap), [])
            self.assertTrue(bridge_closed)
            # Second shutdown call must be an idempotent no-op.
            eng.shutdown(timeout_s=0.1)
        finally:
            import signal as _sig

            release.set()
            eng._worker.join(timeout=2.0)
            if child_pid is not None:
                try:
                    os.kill(child_pid, _sig.SIGKILL)
                except OSError:
                    pass
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    def test_daemon_shutdown_and_sigterm_reap_real_headless_playwright_tree(self) -> None:
        import signal as _sig
        import socket as _sock
        from fmu.browser_engine import _live_matching_pids, _snapshot_pid_tree

        def _send_sock(sock_path: str, payload: dict[str, Any], timeout: float = 20.0) -> str:
            with _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(sock_path)
                s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
                chunks: list[bytes] = []
                while True:
                    buf = s.recv(16384)
                    if not buf:
                        break
                    chunks.append(buf)
                    if buf.endswith(b"\n"):
                        break
            return b"".join(chunks).decode("utf-8", errors="replace").strip()

        def _run_case(mode: str) -> None:
            with tempfile.TemporaryDirectory(prefix="fmu-dsh-") as tmp:
                sock_path = str(Path(tmp) / "d.sock")
                env = {
                    **os.environ,
                    "PYTHONPATH": str(ROOT / "src"),
                    "FMU_USE_EXTENSION": "0",
                    "FMU_BRIDGE_PORT": "0",
                    "FMU_TAB_LEDGER": str(Path(tmp) / "ledger.json"),
                }
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        f"from fmu.cua_runtime import serve_runtime_daemon; serve_runtime_daemon({sock_path!r})",
                    ],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                descendants: dict[int, int] = {}
                try:
                    for _ in range(100):
                        if Path(sock_path).exists():
                            break
                        self.assertIsNone(proc.poll(), "daemon exited before binding socket")
                        time.sleep(0.05)
                    self.assertTrue(Path(sock_path).exists())

                    out = _send_sock(
                        sock_path,
                        {"code": 'const t = cua.createBrowserTab("headless", "about:blank"); return t.url();'},
                    )
                    self.assertIn("about:blank", out)

                    tree = _snapshot_pid_tree(proc.pid, include_descendants=True)
                    descendants = {pid: st for pid, st in tree.items() if pid != proc.pid}
                    self.assertGreater(len(descendants), 0, "expected Playwright/Chromium child processes")

                    if mode == "rpc":
                        reply = _send_sock(sock_path, {"shutdown_daemon": True, "force": True})
                        self.assertEqual(reply, "# fmu daemon stopped")
                        # Playwright/Chromium children must already be dead when shutdown_daemon replies.
                        self.assertEqual(_live_matching_pids(descendants), [])
                    else:
                        proc.send_signal(_sig.SIGTERM)

                    self.assertEqual(proc.wait(timeout=10.0), 0)
                    self.assertEqual(_live_matching_pids(descendants), [])
                    self.assertFalse(Path(sock_path).exists())
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=3.0)
                    for pid in _live_matching_pids(descendants):
                        try:
                            os.kill(pid, _sig.SIGKILL)
                        except OSError:
                            pass

        _run_case("rpc")
        _run_case("sigterm")

    def test_snapshot_pid_tree_rejects_reused_driver_pid(self) -> None:
        from unittest.mock import patch
        from fmu.browser_engine import _snapshot_pid_tree
        from fmu.sessions import ProcInfo

        fake_proc = ProcInfo(pid=99999, ppid=1, name="other", start=2000)
        with patch("fmu.browser_engine.proc_info", return_value=fake_proc):
            self.assertEqual(
                _snapshot_pid_tree(99999, include_descendants=True, expected_start=1000),
                {},
            )
            self.assertEqual(
                _snapshot_pid_tree(99999, include_descendants=False, expected_start=2000),
                {99999: 2000},
            )

    def test_snapshot_pid_tree_rejects_reparented_descendant(self) -> None:
        from unittest.mock import patch
        from fmu.browser_engine import _snapshot_pid_tree
        from fmu.sessions import ProcInfo

        records = {
            100: ProcInfo(pid=100, ppid=1, name="driver", start=10),
            200: ProcInfo(pid=200, ppid=1, name="replacement", start=20),
        }
        with patch("fmu.browser_engine.proc_info", side_effect=lambda pid: records.get(pid)):
            with patch("fmu.browser_engine.subprocess.check_output", return_value="200 100\n"):
                self.assertEqual(
                    _snapshot_pid_tree(100, include_descendants=True, expected_start=10),
                    {100: 10},
                )

    def test_cleanup_skips_driver_when_original_identity_missing(self) -> None:
        from unittest.mock import patch
        from fmu.browser_engine import BrowserEngine

        eng = BrowserEngine()
        eng._pw_driver_pid = 123
        eng._pw_driver_start = None
        try:
            with patch("fmu.browser_engine._snapshot_pid_tree") as snap:
                eng._force_kill_pw_tree(grace_s=0.01)
                snap.assert_not_called()
        finally:
            eng.shutdown(timeout_s=1.0)

    def test_run_sync_rejects_work_after_shutdown_started(self) -> None:
        from fmu.browser_engine import BrowserEngine

        eng = BrowserEngine()
        try:
            eng.shutdown(timeout_s=1.0)
            with self.assertRaisesRegex(RuntimeError, "shutting down"):
                eng._run_sync(lambda: "should not run")
        finally:
            eng.shutdown(timeout_s=1.0)

    def test_close_warm_site_tabs_timeout_allows_browser_shutdown(self) -> None:
        import threading
        from fmu.cua_runtime import FasterMacUseRuntime

        rt = FasterMacUseRuntime()
        block_ev = threading.Event()

        class _WedgedHandle:
            tab_id = "warm-1"

            def close(self) -> None:
                block_ev.wait(timeout=5.0)

        rt.browser._tabs["warm-1"] = object()
        rt.browser._is_session_alive = lambda sess: sess is not None  # type: ignore[method-assign]
        rt._site_warm_tabs["example.com"] = (_WedgedHandle(), 0.0)
        try:
            t0 = time.monotonic()
            rt._close_warm_site_tabs(max_age=None, timeout_s=0.1)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0)
            self.assertEqual(rt._site_warm_tabs, {})
        finally:
            block_ev.set()
            rt.browser.shutdown(timeout_s=1.0)
            rt._pool.shutdown(wait=False, cancel_futures=True)

    def test_daemon_shutdown_rpc_reports_error_on_timeout(self) -> None:
        import json
        import socket
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import patch
        from fmu.cua_runtime import serve_runtime_daemon

        with tempfile.TemporaryDirectory() as tmp:
            sock_path = str(Path(tmp) / "fmu-timeout.sock")
            real_wait = threading.Event.wait

            def _fast_timeout_wait(self_ev: threading.Event, timeout: float | None = None) -> bool:
                if timeout == 8.0:
                    return False
                return real_wait(self_ev, timeout)

            with patch.object(threading.Event, "wait", _fast_timeout_wait):
                srv_thread = threading.Thread(
                    target=serve_runtime_daemon,
                    args=(sock_path,),
                    daemon=True,
                )
                srv_thread.start()
                for _ in range(100):
                    if Path(sock_path).exists():
                        break
                    time.sleep(0.05)
                self.assertTrue(Path(sock_path).exists())
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(5.0)
                    s.connect(sock_path)
                    s.sendall((json.dumps({"shutdown_daemon": True, "force": True}) + "\n").encode())
                    chunks = []
                    while True:
                        b = s.recv(4096)
                        if not b:
                            break
                        chunks.append(b)
                    reply = b"".join(chunks).decode("utf-8", errors="replace").strip()
                self.assertTrue(reply.startswith("Error:"), f"expected Error reply, got {reply!r}")
                srv_thread.join(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
