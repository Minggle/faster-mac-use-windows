#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Ownership ledger, orphan/idle reapers, MCP exit reap, openerTabId inheritance, and `fmu tabs` (offline only)."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any
import unittest
from unittest import mock

os.environ.setdefault("FMU_RUNTIME_SOCK", "/tmp/fmu-test-tab-ledger.sock")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import run_bg_node  # noqa: E402

from fmu import cli  # noqa: E402
from fmu.cua_runtime import FasterMacUseRuntime, format_agent_tabs_report  # noqa: E402
from fmu.prefs import get_tab_cleanup_policy  # noqa: E402
from fmu.sessions import CallerIdentity, proc_info  # noqa: E402
from fmu.tab_ledger import MISSING_DROP_SEC, TabLedger, owner_alive, parse_owner, sanitize_url, url_origin  # noqa: E402


def _dead_pid() -> int:
    proc = subprocess.Popen(["/usr/bin/true"])
    proc.wait()
    return proc.pid


def _tab(tab_id: int, url: str, *, opened: bool = False, claimed: bool | None = None, owner: str = "", **extra: Any) -> dict[str, Any]:
    row = {
        "tabId": tab_id,
        "windowId": 90,
        "groupId": -1,
        "groupTitle": "",
        "url": url,
        "opened": opened,
        "claimed": opened if claimed is None else claimed,
        "owner": owner,
        "agent": "",
        "createdAt": 0,
        "lastUsedAt": 0,
        "parentTabId": 0,
        "keep": False,
        "userTouched": False,
        "bucket": "B" if opened else "user",
        "reason": "idle-agent-tab" if opened else "user-opened",
    }
    row.update(extra)
    return row


class _FakeBridge:
    def __init__(self, tabs: list[dict[str, Any]]) -> None:
        self.tabs = tabs
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.on_event = None

    def ensure_preferred_port(self) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def is_connected(self) -> bool:
        return True

    def wait_connected(self, timeout: float = 0.0) -> bool:
        return True

    def call_rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 0.0, **_kw: Any) -> Any:
        p = dict(params or {})
        self.calls.append((method, p))
        if method == "sweepTabs":
            return {"mode": "safe-reap", "dryRun": True, "policy": {}, "counts": {}, "tabs": self.tabs, "reapedTabs": []}
        if method == "reapAgentTabs":
            live = {t["tabId"]: t for t in self.tabs}
            reaped = [
                {"tabId": r["tabId"], "url": live[r["tabId"]]["url"], "title": "", "reason": p["reason"], "closedAt": 1}
                for r in p["tabs"]
                if r["tabId"] in live
            ]
            if not p.get("dryRun"):
                self.tabs = [t for t in self.tabs if t["tabId"] not in {r["tabId"] for r in reaped}]
            return {"dryRun": bool(p.get("dryRun")), "reapedTabs": reaped, "skipped": []}
        if method == "restoreTabClaims":
            return {"restored": [c["tabId"] for c in p["claims"]], "skipped": []}
        return {}


class LedgerUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "state" / "agent-tabs.json"
        self.ledger = TabLedger(self.path)
        self.me = proc_info(os.getpid())
        assert self.me is not None
        self.live_owner = f"devin:{os.getpid()}:{self.me.start}:proj"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _classify(self, now: float, **kw: Any) -> dict[int, dict[str, Any]]:
        args = {"idle_sec": 1800.0, "orphan_grace_sec": 120.0, "session_end_grace_sec": 30.0, **kw}
        return {int(r["tab_id"]): r for r in self.ledger.classify(now, **args)}

    def test_url_helpers_strip_secrets_and_parse_owner(self) -> None:
        self.assertEqual(sanitize_url("https://mail.example.com/u/0/?token=abc#inbox/secret"), "https://mail.example.com/u/0/")
        self.assertEqual(url_origin("https://Colab.Example.com:8443/x?y=1"), "https://colab.example.com:8443")
        self.assertEqual(url_origin("about:blank"), "about:")
        self.assertEqual(parse_owner("antigravity:123:456:/repo:x"), (123, 456))
        self.assertEqual(parse_owner(""), (0, 0))

    def test_record_is_atomic_private_and_survives_daemon_restart(self) -> None:
        self.ledger.record(501, owner=self.live_owner, window_id=90, session_id="devin1", url="https://a.example.com/p?q=1", now=1000.0)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.name.startswith(".agent-tabs.")], [])
        reloaded = TabLedger(self.path).entries()[501]
        self.assertEqual(reloaded["owner_pid"], os.getpid())
        self.assertEqual(reloaded["owner_pid_start_time"], self.me.start)
        self.assertEqual(reloaded["url_origin"], "https://a.example.com")
        self.assertEqual(reloaded["window_id"], 90)
        required = {"tab_id", "window_id", "group_id", "owner_pid", "owner_pid_start_time", "session_id", "parent_tab_id",
                    "opened_at", "last_used_at", "url_origin", "keep_open"}
        self.assertTrue(required <= set(reloaded), required - set(reloaded))
        self.assertNotIn("q=1", self.path.read_text())

    def test_sync_records_only_fmu_opened_tabs_and_drops_closed_ones(self) -> None:
        tabs = [
            _tab(1, "https://mail.example.com/inbox"),
            _tab(2, "https://work.example.com/x", claimed=True, userTouched=True, keep=True),
            _tab(3, "https://agent.example.com/a", opened=True, owner=self.live_owner, parentTabId=9, lastUsedAt=5_000_000),
        ]
        self.assertEqual(self.ledger.sync(tabs, now=6000.0), [])
        entries = self.ledger.entries()
        self.assertEqual(sorted(entries), [3], "human tabs (unclaimed or opened=false) must never enter the ledger")
        self.assertEqual(entries[3]["parent_tab_id"], 9)
        self.assertEqual(entries[3]["last_used_at"], 5000.0)
        self.ledger.sync(tabs[:2], now=6100.0)
        self.assertIn(3, self.ledger.entries(), "a briefly missing tab (profile reconnect) is kept")
        self.ledger.sync(tabs[:2], now=6100.0 + MISSING_DROP_SEC)
        self.assertEqual(self.ledger.entries(), {})

    def test_sync_offers_restore_only_for_same_window_same_origin_unclaimed_tabs(self) -> None:
        self.ledger.record(7, owner=self.live_owner, window_id=90, url="https://agent.example.com/a", now=10.0)
        self.ledger.record(8, owner=self.live_owner, window_id=90, url="https://agent.example.com/b", now=10.0)
        self.ledger.record(9, owner=self.live_owner, window_id=90, url="https://agent.example.com/c", now=10.0)
        live = [
            _tab(7, "https://agent.example.com/a2"),
            _tab(8, "https://human.example.com/reused-id"),
            _tab(9, "https://agent.example.com/c", claimed=True, userTouched=True),
        ]
        restore = self.ledger.sync(live, now=20.0)
        self.assertEqual([r["tab_id"] for r in restore], [7])

    def test_dead_owner_orphan_grace_and_pid_reuse_guard(self) -> None:
        dead = _dead_pid()
        self.ledger.record(11, owner=f"codex:{dead}:777:proj", url="https://a.example.com", now=100.0)
        self.ledger.record(12, owner=f"codex:{os.getpid()}:{self.me.start + 1}:proj", url="https://b.example.com", now=100.0)
        self.ledger.record(13, owner=self.live_owner, url="https://c.example.com", now=100.0)
        self.assertFalse(owner_alive(os.getpid(), self.me.start + 1), "same PID with a different start time is a reused PID")
        first = self._classify(200.0)
        self.assertEqual(first[11]["status"], "orphan-dead-owner")
        self.assertEqual(first[12]["status"], "orphan-dead-owner")
        self.assertEqual(first[13]["status"], "active")
        self.assertFalse(first[11]["orphan_due"], "dead owners get a grace period before reaping")
        later = self._classify(200.0 + 121.0)
        self.assertTrue(later[11]["orphan_due"] and later[12]["orphan_due"])
        self.assertFalse(later[13]["orphan_due"])

    def test_session_end_and_idle_ttl(self) -> None:
        self.ledger.record(21, owner=self.live_owner, url="https://a.example.com", now=1000.0)
        self.ledger.record(22, owner="", url="https://b.example.com", now=1000.0)
        self.ledger.end_host(os.getpid(), self.me.start, now=1010.0)
        rows = self._classify(1020.0)
        self.assertEqual(rows[21]["status"], "orphan-session-ended")
        self.assertFalse(rows[21]["orphan_due"])
        self.assertEqual(rows[22]["status"], "active")
        self.assertTrue(self._classify(1041.0)[21]["orphan_due"])
        self.assertTrue(self.ledger.clear_host(os.getpid(), self.me.start))
        self.assertEqual(self._classify(1041.0)[21]["status"], "active", "new activity from the host cancels the exit reap")
        rows = self._classify(1000.0 + 1800.0)
        self.assertEqual(rows[21]["status"], "idle")
        self.assertFalse(rows[21]["orphan_due"], "idle tabs of a live owner are left to the extension TTL sweep")
        self.assertEqual(rows[22]["status"], "orphan-unowned")
        self.assertTrue(rows[22]["orphan_due"])

    def test_policy_defaults_and_env_ttl(self) -> None:
        with mock.patch.dict(os.environ, {"FMU_PREFS": str(Path(self._tmp.name) / "none.json")}, clear=False):
            os.environ.pop("FMU_TAB_IDLE_TTL_MIN", None)
            pol = get_tab_cleanup_policy()
            self.assertEqual((pol["reapIdleSec"], pol["orphanGraceSec"], pol["sessionEndGraceSec"]), (1800, 120, 30))
            os.environ["FMU_TAB_IDLE_TTL_MIN"] = "45"
            try:
                self.assertEqual(get_tab_cleanup_policy()["reapIdleSec"], 2700)
            finally:
                os.environ.pop("FMU_TAB_IDLE_TTL_MIN", None)


class RuntimeCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(
            os.environ,
            {
                "FMU_TAB_LEDGER": str(Path(self._tmp.name) / "agent-tabs.json"),
                "FMU_CLOSED_TABS_LOG": str(Path(self._tmp.name) / "closed_tabs.jsonl"),
                "FMU_PREFS": str(Path(self._tmp.name) / "prefs.json"),
            },
        )
        self._env.start()
        self.rt = FasterMacUseRuntime()
        self.me = proc_info(os.getpid())
        assert self.me is not None

    def tearDown(self) -> None:
        self.rt.shutdown()
        self._env.stop()
        self._tmp.cleanup()

    def _install_bridge(self, tabs: list[dict[str, Any]]) -> _FakeBridge:
        bridge = _FakeBridge(tabs)
        self.rt.browser._ext_bridge_inst = bridge  # type: ignore[assignment]
        return bridge

    def test_maintenance_reaps_dead_owner_tabs_but_spares_keep_touched_and_human(self) -> None:
        dead_owner = f"codex:{_dead_pid()}:99:proj"
        tabs = [
            _tab(31, "https://mail.example.com/inbox"),
            _tab(32, "https://agent.example.com/a", opened=True, owner=dead_owner),
            _tab(33, "https://agent.example.com/keep", opened=True, owner=dead_owner, keep=True, bucket="C", reason="keep"),
            _tab(34, "https://agent.example.com/touched", opened=True, owner=dead_owner, userTouched=True, bucket="C"),
        ]
        bridge = self._install_bridge(tabs)
        t0 = time.time()
        self.rt.run_maintenance_sweep(now_ms=int(t0 * 1000))
        self.assertNotIn("reapAgentTabs", [m for m, _ in bridge.calls], "first sighting of a dead owner only starts the grace timer")
        res = self.rt.run_maintenance_sweep(now_ms=int((t0 + 130) * 1000))
        reap_calls = [p for m, p in bridge.calls if m == "reapAgentTabs"]
        self.assertEqual([[t["tabId"] for t in p["tabs"]] for p in reap_calls], [[32]])
        self.assertEqual(reap_calls[0]["tabs"][0]["owner"], dead_owner)
        self.assertEqual([r["tabId"] for r in res["orphanReap"]["reapedTabs"]], [32])
        self.assertEqual(sorted(TabLedger().entries()), [33, 34])
        self.assertEqual(sorted(t["tabId"] for t in bridge.tabs), [31, 33, 34])

    def test_session_end_request_marks_host_and_next_request_cancels(self) -> None:
        ident = CallerIdentity("Devin", os.getpid(), self.me.start, "proj")
        owner = ident.owner
        TabLedger().record(41, owner=owner, url="https://agent.example.com/x", now=time.time() - 5)
        out = self.rt.execute_for_client({"sessionEnd": True}, ident)
        self.assertIn("session end recorded", out)
        self.assertEqual(self.rt.browser.clients.live(), [], "sessionEnd must not register a client")
        rows = TabLedger().classify(time.time() + 31, idle_sec=1800, orphan_grace_sec=120, session_end_grace_sec=30)
        self.assertEqual((rows[0]["status"], rows[0]["orphan_due"]), ("orphan-session-ended", True))
        self.rt.execute_for_client({"agentSessions": {"format": "json"}}, ident)
        self.assertEqual(TabLedger().snapshot()["endedHosts"], {})

    def test_agent_tabs_status_and_cleanup_dry_run_never_touch_human_tabs(self) -> None:
        live_owner = f"devin:{os.getpid()}:{self.me.start}:proj"
        now = time.time()
        tabs = [
            _tab(51, "https://mail.example.com/u/0/?token=secret"),
            _tab(52, "https://agent.example.com/active", opened=True, owner=live_owner, lastUsedAt=int(now * 1000)),
            _tab(53, "https://agent.example.com/stale?x=1", opened=True, owner=live_owner, lastUsedAt=int((now - 7200) * 1000)),
            _tab(54, "https://colab.research.google.com/drive/abc", opened=True, owner=f"codex:{_dead_pid()}:1:p",
                 lastUsedAt=int((now - 7200) * 1000), bucket="C", reason="stateful-workspace"),
        ]
        bridge = self._install_bridge(tabs)
        status = self.rt.execute({"agentTabs": {"op": "status", "format": "json"}})
        rep = json.loads(status)
        c = rep["counts"]
        self.assertEqual((c["total"], c["human"], c["agent"], c["active"], c["idle"], c["orphaned"]), (4, 1, 3, 1, 1, 1))
        self.assertEqual(rep["idleOrOrphanedPct"], 66.7)
        by_id = {t["tabId"]: t for t in rep["tabs"]}
        self.assertNotIn(51, by_id)
        self.assertEqual(by_id[53]["url"], "https://agent.example.com/stale")
        self.assertTrue(by_id[53]["reapable"])
        self.assertFalse(by_id[54]["reapable"], "protected (Colab) tabs need owner review")
        self.assertNotIn("secret", status)
        self.assertNotIn("reapAgentTabs", [m for m, _ in bridge.calls])

        dry = json.loads(self.rt.execute({"agentTabs": {"op": "cleanup", "dryRun": True, "format": "json"}}))
        reap = [p for m, p in bridge.calls if m == "reapAgentTabs"]
        self.assertEqual([[t["tabId"] for t in p["tabs"]] for p in reap], [[53]])
        self.assertTrue(reap[0]["dryRun"])
        self.assertEqual([r["tabId"] for r in dry["reaped"]], [53])
        self.assertEqual(len(bridge.tabs), 4, "dry run closes nothing")

        orphans = json.loads(self.rt.execute({"agentTabs": {"op": "cleanup", "orphansOnly": True, "dryRun": True, "format": "json"}}))
        self.assertEqual(orphans["reaped"], [], "orphans-only skips idle tabs of a live owner and protected orphans")
        text = format_agent_tabs_report(rep)
        self.assertIn("idle_or_orphaned=66.7%", text)

    def test_restart_restores_lost_extension_claims_from_ledger(self) -> None:
        live_owner = f"devin:{os.getpid()}:{self.me.start}:proj"
        TabLedger().record(61, owner=live_owner, window_id=90, url="https://agent.example.com/a", now=time.time())
        bridge = self._install_bridge([_tab(61, "https://agent.example.com/a"), _tab(62, "https://human.example.com/")])
        self.rt.run_maintenance_sweep()
        restore = [p for m, p in bridge.calls if m == "restoreTabClaims"]
        self.assertEqual([[c["tabId"] for c in p["claims"]] for p in restore], [[61]])
        self.assertEqual(restore[0]["claims"][0]["owner"], live_owner)


class CliTests(unittest.TestCase):
    def test_tabs_cli_builds_agent_tabs_request(self) -> None:
        captured: list[dict[str, Any]] = []
        with mock.patch.object(sys, "argv", ["fmu", "tabs", "cleanup", "--dry-run", "--idle-minutes", "5", "--orphans-only", "--json"]), \
                mock.patch.object(cli, "execute_via_daemon", side_effect=lambda r, _e: captured.append(r) or "{}"), \
                mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(cli._dispatch_cli(None, help_requested=False), 0)
        self.assertEqual(
            captured,
            [{"agentTabs": {"op": "cleanup", "dryRun": True, "orphansOnly": True, "format": "json", "idleMinutes": 5.0}}],
        )

    def test_mcp_eof_and_sigterm_notify_daemon_session_end(self) -> None:
        with mock.patch.object(cli, "notify_session_end") as notify, mock.patch("sys.stdin", new=io.StringIO("")):
            cli.serve_mcp(None)
        notify.assert_called_once_with()

        script = (
            "import sys, os, signal, threading; sys.path.insert(0, %r)\n"
            "from fmu import cli\n"
            "cli.notify_session_end = lambda *a, **k: print('NOTIFIED', flush=True)\n"
            "threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()\n"
            "cli.serve_mcp(None)\n"
        ) % str(ROOT / "src")
        proc = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            out = proc.stdout.read() if proc.stdout else ""
            self.assertEqual(proc.wait(timeout=20), 128 + 15)
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()
        self.assertIn("NOTIFIED", out)

    def test_notify_session_end_never_spawns_a_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sock = str(Path(tmp) / "missing.sock")
            cli.notify_session_end(sock)
            self.assertFalse(Path(sock).exists())


_EXT_PREAMBLE = """
const state = {
  tabs: [
    { id: 1, windowId: 90, groupId: -1, active: true, pinned: false, audible: false, discarded: false, title: "Human Mail", url: "https://mail.example.com/inbox", status: "complete" },
    { id: 2, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Agent", url: "https://agent.example.com/a", status: "complete" },
    { id: 3, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Agent keep", url: "https://agent.example.com/k", status: "complete" },
    { id: 4, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Colab", url: "https://colab.research.google.com/drive/x", status: "complete" },
    { id: 5, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Human dragged into agent group", url: "https://bank.example.com/", status: "complete" },
    { id: 6, windowId: 90, groupId: -1, active: false, pinned: false, audible: false, discarded: false, title: "Lost claim", url: "https://agent.example.com/lost", status: "complete" }
  ],
  groups: [{ id: 9, windowId: 90, title: "Codex · proj", collapsed: false }],
  storage: {},
  removedIds: [],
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
const removeTab = (id) => {
  state.removedIds.push(id);
  state.tabs = state.tabs.filter(t => t.id !== id);
  for (const fn of state.listeners.onRemoved) fn(id);
};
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
    group: async () => 9,
    move: async () => ({}),
    update: async (id) => state.tabs.find(t => t.id === id),
    remove: async (id) => removeTab(id),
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
  windows: { getAll: async () => [{ id: 90, focused: true }] },
  scripting: { executeScript: async () => [{ result: { safe: true, reason: "clean" } }] },
  debugger: {
    attach: async () => ({}),
    detach: async () => ({}),
    sendCommand: async (target, method) => { if (method === "Page.close") removeTab(target.tabId); return {}; },
    onDetach: { addListener: () => {} },
    onEvent: { addListener: () => {} }
  }
};
"""


class ExtensionCleanupTests(unittest.TestCase):
    def _run(self, body: str) -> dict[str, Any]:
        proc = run_bg_node(_EXT_PREAMBLE, body, timeout=20.0)
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stderr}\n{proc.stdout}")
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT:")][-1]
        return json.loads(line.split("RESULT:", 1)[1])

    def test_opener_inheritance_and_no_group_title_adoption(self) -> None:
        res = self._run("""
(async () => {
  const owner = "codex:4242:77:proj";
  await claimTab(2, owner, true, "codex1");
  const spawn = (t) => { state.tabs.push(t); for (const fn of state.listeners.onCreated) fn(t); };
  spawn({ id: 20, windowId: 90, groupId: -1, openerTabId: 2, active: false, pinned: false, audible: false, url: "https://accounts.example.com/oauth", title: "" });
  spawn({ id: 21, windowId: 91, groupId: -1, openerTabId: 2, active: true, pinned: false, audible: false, url: "https://popup.example.com/", title: "" });
  for (const fn of state.listeners.onActivated) fn({ tabId: 21, windowId: 91 });
  spawn({ id: 22, windowId: 90, groupId: -1, openerTabId: 1, active: false, pinned: false, audible: false, url: "https://news.example.com/", title: "" });
  spawn({ id: 23, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, url: "https://other.example.com/", title: "" });
  await new Promise(r => setTimeout(r, 60));
  const sweep = await sweepAgentTabs({ dryRun: true });
  const rows = Object.fromEntries(sweep.tabs.map(t => [t.tabId, t]));
  console.log("RESULT:" + JSON.stringify({
    c20: agentTabClaims.get(20) || null,
    c21: agentTabClaims.get(21) || null,
    c22: agentTabClaims.get(22) || null,
    c23: agentTabClaims.get(23) || null,
    c5: agentTabClaims.get(5) || null,
    row20: rows[20],
    row5: rows[5]
  }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        self.assertTrue(res["c20"]["opened"])
        self.assertEqual(res["c20"]["owner"], "codex:4242:77:proj")
        self.assertEqual(res["c20"]["parentTabId"], 2)
        self.assertFalse(res["c20"]["userTouched"])
        self.assertTrue(res["c21"]["opened"], "foreground popups from an FMU tab keep FMU lineage")
        self.assertEqual(res["c21"]["parentTabId"], 2)
        self.assertTrue(res["c21"]["userTouched"], "but stay protected because the user saw them")
        self.assertIsNone(res["c22"], "children of human tabs are never claimed")
        self.assertIsNone(res["c23"], "unclaimed tabs in agent-titled groups are not provably FMU-opened")
        self.assertIsNone(res["c5"], "sweeps no longer adopt tabs by group title")
        self.assertEqual(res["row20"]["owner"], "codex:4242:77:proj")
        self.assertEqual(res["row20"]["parentTabId"], 2)
        self.assertTrue(res["row20"]["claimed"])
        self.assertEqual(res["row5"]["bucket"], "user")

    def test_reap_agent_tabs_rechecks_ownership_and_safety(self) -> None:
        res = self._run("""
(async () => {
  const owner = "codex:4242:77:proj";
  await claimTab(2, owner, true, "codex1");
  await claimTab(3, owner, true, "codex1", { keep: true, keepReason: "handoff" });
  await claimTab(4, owner, true, "codex1");
  await claimTab(6, "codex:1:1:other", true, "codex9");
  const tabs = [1, 2, 3, 4, 5, 6].map(tabId => ({ tabId, owner, urlOrigin: claimUrlOrigin(state.tabs.find(t => t.id === tabId).url) }));
  const dry = await handleRpc({ id: 1, method: "reapAgentTabs", params: { tabs, reason: "orphan-owner", dryRun: true } });
  const removedAfterDry = state.removedIds.slice();
  const real = await handleRpc({ id: 2, method: "reapAgentTabs", params: { tabs, reason: "orphan-owner" } });
  console.log("RESULT:" + JSON.stringify({ dry: dry.result, removedAfterDry, real: real.result, removed: state.removedIds, events: state.bridgeEvents.filter(e => e.type === "tabsReaped").length }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        self.assertEqual([t["tabId"] for t in res["dry"]["reapedTabs"]], [2])
        self.assertEqual(res["removedAfterDry"], [])
        self.assertEqual(res["removed"], [2])
        skipped = {s["tabId"]: s["reason"] for s in res["real"]["skipped"]}
        self.assertEqual(skipped[1], "not-fmu-opened")
        self.assertEqual(skipped[3], "keep:handoff")
        self.assertEqual(skipped[4], "stateful-workspace")
        self.assertEqual(skipped[5], "not-fmu-opened")
        self.assertEqual(skipped[6], "owner-changed")
        self.assertEqual(res["events"], 1)

    def test_restore_tab_claims_requires_unclaimed_same_origin_tab(self) -> None:
        res = self._run("""
(async () => {
  await claimTab(2, "codex:1:1:p", true, "codex1");
  const r = await restoreTabClaims({ claims: [
    { tabId: 6, windowId: 90, urlOrigin: "https://agent.example.com", owner: "codex:4242:77:proj", agent: "codex1", createdAt: 5, lastUsedAt: 6 },
    { tabId: 5, windowId: 90, urlOrigin: "https://agent.example.com", owner: "codex:4242:77:proj" },
    { tabId: 2, windowId: 90, urlOrigin: "https://agent.example.com", owner: "codex:4242:77:proj" },
    { tabId: 99, windowId: 90, urlOrigin: "https://agent.example.com", owner: "codex:4242:77:proj" }
  ] });
  console.log("RESULT:" + JSON.stringify({ r, c6: agentTabClaims.get(6), c5: agentTabClaims.get(5) || null, c2owner: agentTabClaims.get(2).owner }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        self.assertEqual(res["r"]["restored"], [6])
        self.assertEqual({s["tabId"]: s["reason"] for s in res["r"]["skipped"]}, {5: "origin-changed", 2: "already-claimed", 99: "missing"})
        self.assertTrue(res["c6"]["opened"])
        self.assertEqual(res["c6"]["lastUsedAt"], 6)
        self.assertIsNone(res["c5"])
        self.assertEqual(res["c2owner"], "codex:1:1:p")


if __name__ == "__main__":
    unittest.main()
