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

os.environ.setdefault("FMU_RUNTIME_SOCK", "/tmp/fmu-test-tab-lifecycle.sock")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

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
                bg_js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
                bg_js_patched = bg_js.replace("ws://127.0.0.1:19222/ext", f"ws://127.0.0.1:{bridge.port}/ext")

                harness = f"""
const state = {{
  nextId: 710,
  nextGroupId: 40,
  createCalls: 0,
  updateCalls: 0,
  discardedIds: [],
  removedIds: [],
  collapsedGroups: [],
  dirtyTabIds: [],
  tabs: [
    {{ id: 701, windowId: 90, groupId: -1, active: true, pinned: false, audible: false, discarded: false, title: "User Mail", url: "https://mail.example.com/inbox", status: "complete" }}
  ],
  groups: [],
  storage: {{}},
  onCreated: [],
  onRemoved: [],
  onActivated: [],
  onUpdated: []
}};
globalThis.chrome = {{
  storage: {{
    session: {{
      get: async (k) => ({{ [k]: state.storage[k] }}),
      set: async (obj) => {{ Object.assign(state.storage, obj); }}
    }},
    local: {{
      get: async (k) => ({{ [k]: state.storage[k] }}),
      set: async (obj) => {{ Object.assign(state.storage, obj); }}
    }}
  }},
  tabs: {{
    query: async (q) => state.tabs.filter(t => (!q || q.groupId === undefined || t.groupId === q.groupId)),
    get: async (id) => {{
      const f = state.tabs.find(t => t.id === id);
      if (!f) throw new Error("No tab: " + id);
      return f;
    }},
    create: async (opts) => {{
      state.createCalls += 1;
      const id = state.nextId++;
      const nt = {{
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
      }};
      state.tabs.push(nt);
      for (const fn of state.onCreated) fn(nt);
      return nt;
    }},
    update: async (id, opts) => {{
      state.updateCalls += 1;
      const f = state.tabs.find(t => t.id === id);
      if (f && opts && opts.url) {{
        f.url = opts.url;
        f.title = opts.url;
      }}
      return f || {{ id, windowId: 90, url: (opts && opts.url) || "", status: "complete" }};
    }},
    discard: async (id) => {{
      const f = state.tabs.find(t => t.id === id);
      if (!f) throw new Error("No tab: " + id);
      f.discarded = true;
      state.discardedIds.push(id);
      return f;
    }},
    group: async (opts) => {{
      let gid = (opts && opts.groupId !== undefined) ? opts.groupId : state.nextGroupId++;
      if (!state.groups.some(g => g.id === gid)) {{
        state.groups.push({{ id: gid, windowId: 90, title: "", collapsed: false }});
      }}
      const ids = Array.isArray(opts && opts.tabIds) ? opts.tabIds : [opts.tabIds];
      for (const tid of ids) {{
        const f = state.tabs.find(t => t.id === tid);
        if (f) {{
          f.groupId = gid;
          for (const fn of state.onUpdated) fn(tid, {{ groupId: gid }}, f);
        }}
      }}
      return gid;
    }},
    ungroup: async (tabIds) => {{
      const ids = Array.isArray(tabIds) ? tabIds : [tabIds];
      for (const tid of ids) {{
        const f = state.tabs.find(t => t.id === tid);
        if (f) {{
          f.groupId = -1;
          for (const fn of state.onUpdated) fn(tid, {{ groupId: -1 }}, f);
        }}
      }}
    }},
    remove: async (id) => {{
      if (!state.tabs.some(t => t.id === id)) throw new Error("No tab: " + id);
      state.removedIds.push(id);
      state.tabs = state.tabs.filter(t => t.id !== id);
      for (const fn of state.onRemoved) fn(id);
    }},
    onCreated: {{ addListener: (fn) => state.onCreated.push(fn) }},
    onUpdated: {{ addListener: (fn) => state.onUpdated.push(fn) }},
    onActivated: {{ addListener: (fn) => state.onActivated.push(fn) }},
    onRemoved: {{ addListener: (fn) => state.onRemoved.push(fn) }}
  }},
  tabGroups: {{
    get: async (gid) => state.groups.find(g => g.id === gid) || {{ id: gid, windowId: 90, title: "" }},
    query: async (q) => state.groups.filter(g => (!q || q.title === undefined || g.title === q.title) && (!q || q.windowId === undefined || g.windowId === q.windowId)),
    update: async (gid, opts) => {{
      const g = state.groups.find(x => x.id === gid);
      if (g && opts) {{
        Object.assign(g, opts);
        if (opts.collapsed) state.collapsedGroups.push(gid);
      }}
      return g || {{ id: gid, windowId: 90 }};
    }}
  }},
  windows: {{ getAll: async () => [{{ id: 90, focused: false }}] }},
  scripting: {{
    executeScript: async (opts) => {{
      const tid = opts && opts.target ? opts.target.tabId : null;
      if (state.dirtyTabIds.includes(tid)) {{
        return [{{ result: {{ safe: false, reason: "dirty-textarea" }} }}];
      }}
      return [{{ result: {{ safe: true, reason: "clean" }} }}];
    }}
  }},
  debugger: {{
    attach: async () => ({{}}),
    detach: async () => ({{}}),
    sendCommand: async (_target, method, params) => {{
      if (method === "Runtime.evaluate") {{
        const expr = String((params && params.expression) || "");
        if (expr.includes("FMU_RUNTIME_VERSION")) return {{ result: {{ value: true }} }};
        if (expr.startsWith("window.__fmu.executeBatch(")) {{
          if (expr.includes("__SIMULATE_USER_EVENTS__")) {{
            const m = expr.match(/__SIMULATE_USER_EVENTS__:([^"']+)/);
            if (m) {{
              const parts = m[1].split(",");
              const touchedId = Number(parts[0]);
              const ungroupedId = Number(parts[1]);
              const dirtyId = Number(parts[2]);
              const removedId = Number(parts[3]);
              if (touchedId) {{
                for (const fn of state.onActivated) fn({{ tabId: touchedId, windowId: 90 }});
              }}
              if (ungroupedId) {{
                const uf = state.tabs.find(t => t.id === ungroupedId);
                if (uf) {{
                  fmuGroupingUntil.delete(ungroupedId);
                  uf.groupId = -1;
                  for (const fn of state.onUpdated) fn(ungroupedId, {{ groupId: -1 }}, uf);
                }}
              }}
              if (dirtyId) {{
                state.dirtyTabIds.push(dirtyId);
              }}
              if (removedId) {{
                state.tabs = state.tabs.filter(t => t.id !== removedId);
                for (const fn of state.onRemoved) fn(removedId);
              }}
            }}
          }}
          return {{
            result: {{
              value: {{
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
                evalOutputs: [JSON.stringify({{ createCalls: state.createCalls, updateCalls: state.updateCalls, discardedIds: state.discardedIds, removedIds: state.removedIds, tabUrls: state.tabs.map(t => ({{ id: t.id, url: t.url, discarded: t.discarded, groupId: t.groupId }})), groups: state.groups }})],
                rawEvalValues: [JSON.stringify({{ createCalls: state.createCalls, updateCalls: state.updateCalls, discardedIds: state.discardedIds, removedIds: state.removedIds, tabUrls: state.tabs.map(t => ({{ id: t.id, url: t.url, discarded: t.discarded, groupId: t.groupId }})), groups: state.groups }})],
                escalations: [],
                lines: ['@u1 link "Ok"']
              }}
            }}
          }};
        }}
        return {{ result: {{ value: false }} }};
      }}
      return {{}};
    }},
    onDetach: {{ addListener: () => {{}} }}
  }},
  alarms: {{ create: () => {{}}, onAlarm: {{ addListener: () => {{}} }} }},
  runtime: {{ onInstalled: {{ addListener: () => {{}} }}, onStartup: {{ addListener: () => {{}} }} }}
}};
{bg_js_patched}
setInterval(() => {{}}, 1000);
"""
                node_proc = subprocess.Popen(["node", "-e", harness], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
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
                if node_proc is not None:
                    node_proc.terminate()
                    try:
                        node_proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        node_proc.kill()
                    if node_proc.stdout:
                        node_proc.stdout.close()
                    if node_proc.stderr:
                        node_proc.stderr.close()
                rt.shutdown()
                if prev_log is None:
                    os.environ.pop("FMU_CLOSED_TABS_LOG", None)
                else:
                    os.environ["FMU_CLOSED_TABS_LOG"] = prev_log


if __name__ == "__main__":
    unittest.main()
