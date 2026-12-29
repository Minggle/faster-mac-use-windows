#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for Orca card-close tab reaping, metadata tracking, and `fmu tabs close` CLI."""

from __future__ import annotations

import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

os.environ.setdefault("FMU_RUNTIME_SOCK", "/tmp/fmu-test-orca-tab-cleanup.sock")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import run_bg_json  # noqa: E402
from fmu import cli  # noqa: E402
from fmu.browser_engine import BrowserEngine  # noqa: E402
from fmu.cua_runtime import FasterMacUseRuntime, format_agent_tabs_report  # noqa: E402
from fmu.orca_context import (  # noqa: E402
    collect_orca_env,
    lookup_orca_card_states,
    resolve_item_match_keys,
    resolve_orca_context,
)
from fmu.sessions import CallerIdentity, proc_info  # noqa: E402
from fmu.tab_ledger import TabLedger  # noqa: E402


def _init_orca_dbs(data_dir: Path) -> tuple[Path, Path]:
    data_dir.mkdir(parents=True, exist_ok=True)
    items_db = data_dir / "bot-items.sqlite"
    orch_db = data_dir / "orchestration.db"
    con = sqlite3.connect(items_db)
    con.executescript(
        """
        CREATE TABLE items (
            uid TEXT PRIMARY KEY,
            number INTEGER NOT NULL UNIQUE,
            chat_id TEXT NOT NULL,
            status TEXT NOT NULL,
            updated_at INTEGER NOT NULL,
            closed_at INTEGER
        );
        CREATE TABLE item_links (
            item_uid TEXT NOT NULL,
            kind TEXT NOT NULL,
            ref TEXT NOT NULL,
            PRIMARY KEY (item_uid, kind, ref)
        );
        """
    )
    con.commit()
    con.close()

    con_o = sqlite3.connect(orch_db)
    con_o.executescript(
        """
        CREATE TABLE worker_dispatches (
            dispatch_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            agent_terminal_handle TEXT
        );
        CREATE TABLE worker_terminal_resources (
            id TEXT PRIMARY KEY,
            owner_dispatch_id TEXT NOT NULL,
            terminal_handle TEXT NOT NULL,
            process_incarnation TEXT
        );
        CREATE TABLE dispatch_contexts (
            id TEXT PRIMARY KEY,
            assignee_handle TEXT,
            assignee_orca_session_id TEXT,
            process_incarnation TEXT,
            retry_of_dispatch_id TEXT,
            follow_up_of_dispatch_id TEXT,
            creator_dispatch_id TEXT
        );
        """
    )
    con_o.commit()
    con_o.close()
    return items_db, orch_db


def _tab(
    tab_id: int,
    url: str,
    *,
    opened: bool = True,
    owner: str = "",
    bucket: str = "B",
    reason: str = "idle-agent-tab",
    **extra: Any,
) -> dict[str, Any]:
    row = {
        "profileId": "prof-1",
        "tabId": tab_id,
        "windowId": 100,
        "groupId": 10 if opened else -1,
        "groupTitle": "Antigravity · test" if opened else "",
        "url": url,
        "opened": opened,
        "claimed": opened,
        "owner": owner,
        "agent": "",
        "createdAt": 1_000_000,
        "lastUsedAt": 1_000_000,
        "parentTabId": 0,
        "keep": False,
        "userTouched": False,
        "bucket": bucket if opened else "user",
        "reason": reason if opened else "user-opened",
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
            return {
                "mode": "safe-reap",
                "dryRun": p["dryRun"],
                "policy": {},
                "counts": {},
                "tabs": self.tabs,
                "sweptProfiles": sorted({t.get("profileId", "") for t in self.tabs}),
                "reapedTabs": [],
            }
        if method == "reapAgentTabs":
            live = {(t.get("profileId", ""), t["tabId"]): t for t in self.tabs}
            reaped, skipped = [], []
            for r in p["tabs"]:
                key = (r.get("profileId", ""), r["tabId"])
                t = live.get(key)
                if not t or not t.get("opened"):
                    skipped.append({"profileId": key[0], "tabId": key[1], "reason": "not-fmu-opened"})
                    continue
                if t.get("userTouched"):
                    skipped.append({"profileId": key[0], "tabId": key[1], "reason": "user-touched"})
                    continue
                if t.get("keep"):
                    skipped.append({"profileId": key[0], "tabId": key[1], "reason": "keep"})
                    continue
                if not p.get("allowProtectedPages") and t.get("bucket") == "C":
                    skipped.append({"profileId": key[0], "tabId": key[1], "reason": t.get("reason", "protected")})
                    continue
                reaped.append({"profileId": key[0], "tabId": key[1], "url": t["url"], "title": "", "reason": p["reason"], "closedAt": 1})
            if not p.get("dryRun"):
                closed = {(r["profileId"], r["tabId"]) for r in reaped}
                self.tabs = [t for t in self.tabs if (t.get("profileId", ""), t["tabId"]) not in closed]
            return {"dryRun": bool(p.get("dryRun")), "reapedTabs": reaped, "skipped": skipped}
        if method == "closeAgentTabs":
            only = set(p.get("tabIds") or [])
            closed_tabs, skipped = [], []
            for t in list(self.tabs):
                if only and t["tabId"] not in only:
                    continue
                if not t.get("opened"):
                    skipped.append({"profileId": t.get("profileId", ""), "tabId": t["tabId"], "reason": "unowned"})
                    continue
                closed_tabs.append({"profileId": t.get("profileId", ""), "tabId": t["tabId"], "url": t["url"], "reason": "close-agent-tabs"})
            closed_ids = {c["tabId"] for c in closed_tabs}
            self.tabs = [t for t in self.tabs if t["tabId"] not in closed_ids]
            return {"closedCount": len(closed_tabs), "closedTabs": closed_tabs, "skipped": skipped}
        return {}


class OrcaCardTabCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.orca_dir = self.tmp_path / "orca"
        self.items_db, self.orch_db = _init_orca_dbs(self.orca_dir)
        self.ledger_path = self.tmp_path / "state" / "agent-tabs.json"
        self.ledger = TabLedger(self.ledger_path)
        self.me = proc_info(os.getpid())
        assert self.me is not None
        self.live_owner = f"antigravity:{os.getpid()}:{self.me.start}:fmu"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _add_item(self, number: int, status: str, *, chat_id: str = "home-chat", closed_at_s: float | None = None, dispatch_id: str = "") -> None:
        uid = f"item-uid-{number}"
        con = sqlite3.connect(self.items_db)
        con.execute(
            "INSERT OR REPLACE INTO items(uid, number, chat_id, status, updated_at, closed_at) VALUES (?, ?, ?, ?, ?, ?)",
            (uid, number, chat_id, status, int((closed_at_s or 1000.0) * 1000), int(closed_at_s * 1000) if closed_at_s is not None else None),
        )
        if dispatch_id:
            con.execute("INSERT OR REPLACE INTO item_links(item_uid, kind, ref) VALUES (?, 'dispatch', ?)", (uid, dispatch_id))
        con.commit()
        con.close()

    def _add_dispatch(self, dispatch_id: str, handle: str, session_id: str, state: str = "ready") -> None:
        con = sqlite3.connect(self.orch_db)
        con.execute(
            "INSERT OR REPLACE INTO worker_dispatches(dispatch_id, state, agent_terminal_handle) VALUES (?, ?, ?)",
            (dispatch_id, state, handle),
        )
        con.execute(
            "INSERT OR REPLACE INTO worker_terminal_resources(id, owner_dispatch_id, terminal_handle, process_incarnation) VALUES (?, ?, ?, ?)",
            (f"wtr_{dispatch_id}", dispatch_id, handle, f"structured:{session_id}"),
        )
        con.commit()
        con.close()

    def test_collect_and_resolve_orca_context(self) -> None:
        self._add_dispatch("ctx_abc", "structworker_1", "sess-1")
        self._add_item(607, "working", chat_id="home-chat", dispatch_id="ctx_abc")
        self._add_item(608, "working", chat_id="home-chat")
        self._add_item(609, "working", chat_id="dedicated-chat")

        self.assertEqual(collect_orca_env({}), {})
        env = {
            "ORCA_AGENT_SESSION_ID": "sess-1",
            "ORCA_TERMINAL_HANDLE": "structworker_1",
            "ORCA_USER_DATA_PATH": str(self.orca_dir),
        }
        raw_env = collect_orca_env(env)
        resolved = resolve_orca_context({"_orca": raw_env})
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved["itemNumber"], 607)
        self.assertEqual(resolved["dispatchId"], "ctx_abc")
        self.assertEqual(resolved["sessionId"], "sess-1")
        self.assertEqual(resolved["terminalHandle"], "structworker_1")

        # Dedicated single-item chat resolves item number automatically.
        ded = resolve_orca_context({"_orca": {"sessionId": "dedicated-chat", "dataDir": str(self.orca_dir)}})
        self.assertEqual(ded["itemNumber"], 609)

        # Shared multi-item Home chat must NOT guess an item number.
        home = resolve_orca_context({"_orca": {"sessionId": "home-chat", "dataDir": str(self.orca_dir)}})
        self.assertNotIn("itemNumber", home)
        self.assertEqual(home["sessionId"], "home-chat")

    def test_ledger_records_inherits_and_classifies_closed_orca_card(self) -> None:
        self._add_dispatch("ctx_late", "structworker_late", "sess-late")
        self._add_item(701, "working", dispatch_id="ctx_701")
        self._add_item(702, "done", closed_at_s=2000.0, dispatch_id="ctx_late")

        orca_open = {"itemNumber": 701, "sessionId": "sess-701", "dispatchId": "ctx_701", "dataDir": str(self.orca_dir)}
        # Tab 11 opened before item 702 was linked — only terminal handle + dataDir recorded!
        orca_late = {"sessionId": "sess-late", "terminalHandle": "structworker_late", "dataDir": str(self.orca_dir)}

        self.ledger.record(10, profile_id="prof-1", owner=self.live_owner, url="https://open.example.com", orca=orca_open, now=1900.0)
        self.ledger.record(11, profile_id="prof-1", owner=self.live_owner, url="https://closed.example.com", orca=orca_late, now=1900.0)
        # Child popup opened from tab 11 inherits Orca metadata during sync.
        self.ledger.sync(
            [_tab(11, "https://closed.example.com", owner=self.live_owner), _tab(12, "https://popup.example.com", owner=self.live_owner, parentTabId=11)],
            now=1910.0,
        )
        self.assertEqual(self.ledger.entries()["prof-1:12"]["orca_session_id"], "sess-late")

        # Within 15s grace after closed_at=2000 -> classified as orphan-orca-card-closed, not yet due.
        early = {
            r["tab_id"]: r
            for r in self.ledger.classify(2010.0, idle_sec=1800, orphan_grace_sec=120, session_end_grace_sec=30, card_close_grace_sec=15)
        }
        self.assertEqual(early[10]["status"], "active")
        self.assertEqual(early[11]["status"], "orphan-orca-card-closed")
        self.assertEqual(early[11]["orca_item"], 702)
        self.assertFalse(early[11]["orphan_due"])
        self.assertEqual(early[12]["status"], "orphan-orca-card-closed")

        # After 15s grace -> due for reaping even while owner PID is still alive (reclaimable worker).
        due = {
            r["tab_id"]: r
            for r in self.ledger.classify(2016.0, idle_sec=1800, orphan_grace_sec=120, session_end_grace_sec=30, card_close_grace_sec=15)
        }
        self.assertTrue(due[11]["orphan_due"])
        self.assertTrue(due[12]["orphan_due"])
        self.assertFalse(due[10]["orphan_due"])

        # Backfilled item number persists on disk.
        self.assertEqual(TabLedger(self.ledger_path).entries()["prof-1:11"]["orca_item"], 702)

        # Card states lookup & match keys helper.
        states = lookup_orca_card_states(TabLedger(self.ledger_path).entries().values())
        self.assertTrue(states["prof-1:11"].is_closed)
        dispatches, _ = resolve_item_match_keys(702, data_dirs=[self.orca_dir])
        self.assertEqual(dispatches, {"ctx_late"})

    def test_reap_ledger_orphans_closes_closed_card_tabs_and_protects_user_and_keep(self) -> None:
        self._add_item(801, "canceled", closed_at_s=3000.0, dispatch_id="ctx_801")
        self._add_item(802, "working", dispatch_id="ctx_802")

        orca_closed = {"itemNumber": 801, "dispatchId": "ctx_801", "dataDir": str(self.orca_dir)}
        orca_open = {"itemNumber": 802, "dispatchId": "ctx_802", "dataDir": str(self.orca_dir)}

        with mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": str(self.ledger_path)}, clear=False):
            self.ledger.record(101, profile_id="prof-1", owner=self.live_owner, url="http://127.0.0.1:8787/account", orca=orca_closed, now=2900.0)
            self.ledger.record(102, profile_id="prof-1", owner=self.live_owner, url="https://keep.example.com", keep_open=True, orca=orca_closed, now=2900.0)
            self.ledger.record(103, profile_id="prof-1", owner=self.live_owner, url="https://touched.example.com", orca=orca_closed, now=2900.0)
            self.ledger.user_touch("prof-1:103", "human", 2950000, 0)
            self.ledger.record(104, profile_id="prof-1", owner=self.live_owner, url="https://open-card.example.com", orca=orca_open, now=2900.0)

            tabs = [
                # Soft page guard (auth-or-payment-title on local dev login page) should still reap when card closes!
                _tab(101, "http://127.0.0.1:8787/account", owner=self.live_owner, bucket="C", reason="auth-or-payment-title"),
                _tab(102, "https://keep.example.com", owner=self.live_owner, keep=True, bucket="C", reason="keep"),
                _tab(103, "https://touched.example.com", owner=self.live_owner, userTouched=True, bucket="C", reason="user-touched"),
                _tab(104, "https://open-card.example.com", owner=self.live_owner),
                _tab(105, "https://personal.example.com", opened=False),
            ]
            bridge = _FakeBridge(tabs)
            engine = BrowserEngine()
            engine._ext_bridge_inst = bridge  # type: ignore[assignment]
            try:
                res = engine.reap_ledger_orphans(live_tabs=tabs, now=3020.0)
                self.assertEqual([r["tabId"] for r in res["reapedTabs"]], [101])
                remaining = {t["tabId"] for t in bridge.tabs}
                self.assertEqual(remaining, {102, 103, 104, 105})
                reap_calls = [p for m, p in bridge.calls if m == "reapAgentTabs"]
                self.assertTrue(any(p.get("reason") == "orca-card-closed" and p.get("allowProtectedPages") for p in reap_calls))
            finally:
                engine.shutdown()

    def test_tabs_close_by_item_session_stale_and_force(self) -> None:
        self._add_item(901, "working", dispatch_id="ctx_901")
        self._add_item(902, "working", dispatch_id="ctx_902")
        orca_901 = {"itemNumber": 901, "sessionId": "sess-901", "dispatchId": "ctx_901", "dataDir": str(self.orca_dir)}
        orca_902 = {"itemNumber": 902, "sessionId": "sess-902", "dispatchId": "ctx_902", "dataDir": str(self.orca_dir)}

        with mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": str(self.ledger_path)}, clear=False):
            self.ledger.record(201, profile_id="prof-1", owner=self.live_owner, url="https://a.example.com", orca=orca_901, now=4000.0)
            self.ledger.record(202, profile_id="prof-1", owner=self.live_owner, url="https://b.example.com", orca=orca_901, now=4000.0)
            self.ledger.user_touch("prof-1:202", "human", 4001000, 0)
            self.ledger.record(203, profile_id="prof-1", owner=self.live_owner, url="https://c.example.com", orca=orca_902, now=4000.0)

            tabs = [
                _tab(201, "https://a.example.com", owner=self.live_owner),
                _tab(202, "https://b.example.com", owner=self.live_owner, userTouched=True, bucket="C", reason="user-touched"),
                _tab(203, "https://c.example.com", owner=self.live_owner),
                _tab(204, "https://human.example.com", opened=False),
            ]
            bridge = _FakeBridge(tabs)
            engine = BrowserEngine()
            engine._ext_bridge_inst = bridge  # type: ignore[assignment]
            try:
                # Status shows orcaItem metadata in JSON and text.
                status = engine.agent_tabs_report(now=4005.0)
                by_id = {t["tabId"]: t for t in status["tabs"]}
                self.assertEqual(by_id[201]["orcaItem"], 901)
                self.assertIn("item=901", format_agent_tabs_report(status))

                # Non-force close --item 901 closes 201, skips user-touched 202, ignores 203 & human 204.
                rep = engine.agent_tabs_report(close=True, item=901, now=4005.0)
                self.assertEqual([r["tabId"] for r in rep["reaped"]], [201])
                self.assertEqual({s["tabId"] for s in rep["skipped"]}, {202})
                self.assertEqual({t["tabId"] for t in bridge.tabs}, {202, 203, 204})

                # Force close --item 901 closes user-touched FMU tab 202, still leaves 203 & human 204 untouched.
                rep_force = engine.agent_tabs_report(close=True, item=901, force=True, now=4006.0)
                self.assertEqual([r["tabId"] for r in rep_force["reaped"]], [202])
                self.assertEqual({t["tabId"] for t in bridge.tabs}, {203, 204})

                # Close --session sess-902 closes 203, human 204 untouched.
                rep_sess = engine.agent_tabs_report(close=True, session="sess-902", now=4007.0)
                self.assertEqual([r["tabId"] for r in rep_sess["reaped"]], [203])
                self.assertEqual({t["tabId"] for t in bridge.tabs}, {204})
            finally:
                engine.shutdown()

    def test_tabs_close_cli_dispatch_and_validation(self) -> None:
        captured: list[dict[str, Any]] = []
        with mock.patch.object(sys, "argv", ["fmu", "tabs", "close", "--item", "607", "--dry-run", "--json"]), \
                mock.patch.object(cli, "execute_via_daemon", side_effect=lambda r, _e: captured.append(r) or "{}"), \
                mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(cli._dispatch_cli(None, help_requested=False), 0)
        self.assertEqual(
            captured,
            [{"agentTabs": {"op": "close", "dryRun": True, "orphansOnly": False, "format": "json", "item": 607}}],
        )

        # Missing selector on `fmu tabs close` must fail fast with exit code 2.
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["fmu", "tabs", "close"]), mock.patch("sys.stderr", new=err):
            self.assertEqual(cli._dispatch_cli(None, help_requested=False), 2)
        self.assertIn("--item", err.getvalue())

    def test_execute_for_client_propagates_orca_context(self) -> None:
        self._add_dispatch("ctx_prop", "structworker_prop", "sess-prop")
        self._add_item(950, "working", dispatch_id="ctx_prop")
        rt = FasterMacUseRuntime()
        rt._is_mcp_stdio = False
        ident = CallerIdentity("Antigravity", os.getpid(), self.me.start, "fmu")
        seen: list[dict[str, Any] | None] = []
        from fmu.request import orca_context_var

        def _fake_execute(_req: dict[str, Any]) -> str:
            seen.append(orca_context_var.get())
            return "# ok"

        try:
            with mock.patch.object(rt, "execute", side_effect=_fake_execute):
                out = rt.execute_for_client(
                    {"_orca": {"sessionId": "sess-prop", "terminalHandle": "structworker_prop", "dataDir": str(self.orca_dir)}},
                    ident,
                )
            self.assertEqual(out, "# ok")
            self.assertEqual(seen[0]["itemNumber"], 950)
            self.assertEqual(rt.browser.clients.live()[0].orca_context["itemNumber"], 950)
        finally:
            rt.shutdown()

    def test_extension_reap_allow_protected_pages_preserves_touch_keep_and_human(self) -> None:
        preamble = """
            const tabs = new Map([
              [1, { id: 1, windowId: 10, groupId: 1, active: false, pinned: false, audible: false, url: "http://127.0.0.1:8787/account", title: "登录 · 电视影院" }],
              [2, { id: 2, windowId: 10, groupId: 1, active: false, pinned: false, audible: false, url: "http://127.0.0.1:8787/account", title: "登录 · 电视影院" }],
              [3, { id: 3, windowId: 10, groupId: 1, active: false, pinned: false, audible: false, url: "https://auth.example.com/login", title: "Sign in" }],
              [4, { id: 4, windowId: 10, groupId: -1, active: false, pinned: false, audible: false, url: "https://human.example.com/", title: "Personal" }]
            ]);
            const removed = [];
            const noop = { addListener() {} };
            globalThis.chrome = {
              runtime: { getManifest: () => ({ version: "1.0.0" }), onStartup: noop, onInstalled: noop, onMessage: noop },
              alarms: { create() {}, onAlarm: noop },
              storage: { session: { async get() { return {}; }, async set() {} }, local: { async get() { return {}; }, async set() {} } },
              tabs: {
                onCreated: noop, onRemoved: noop, onActivated: noop, onUpdated: noop, onReplaced: noop,
                async get(id) { return tabs.get(id) || null; },
                async query() { return [...tabs.values()]; },
                async remove(id) { removed.push(id); tabs.delete(id); }
              },
              tabGroups: { onUpdated: noop, onRemoved: noop, async query() { return []; } },
              debugger: { onEvent: noop, onDetach: noop },
              downloads: { onCreated: noop, onChanged: noop, onDeterminingFilename: noop },
              scripting: {
                async executeScript() { return [{ result: { safe: true, reason: "clean" } }]; }
              }
            };
        """
        body = """
            const mod = await import("./extension/lib/tab_claims.js");
            await mod.claimTab(1, "codex:1:1:x", true, "t1");
            await mod.claimTab(2, "codex:1:1:x", true, "t2", { userTouched: true });
            await mod.claimTab(3, "codex:1:1:x", true, "t3", { keep: true, keepReason: "handoff" });
            const reqTabs = [1, 2, 3, 4].map(tabId => ({ tabId, owner: "codex:1:1:x" }));
            const blockedWithoutFlag = await mod.reapAgentTabs({ tabs: reqTabs, dryRun: true, reason: "orphan" });
            const reapedWithFlag = await mod.reapAgentTabs({ tabs: reqTabs, dryRun: false, allowProtectedPages: true, reason: "orca-card-closed" });
            return {
              blockedIds: blockedWithoutFlag.reapedTabs.map(t => t.tabId),
              reapedIds: reapedWithFlag.reapedTabs.map(t => t.tabId),
              skipped: reapedWithFlag.skipped,
              removed
            };
        """
        out = run_bg_json(preamble, body)
        self.assertEqual(out["blockedIds"], [])
        self.assertEqual(out["reapedIds"], [1])
        self.assertEqual(out["removed"], [1])
        skipped_by_id = {s["tabId"]: s["reason"] for s in out["skipped"]}
        self.assertEqual(skipped_by_id[2], "user-touched")
        self.assertEqual(skipped_by_id[3], "keep:handoff")
        self.assertEqual(skipped_by_id[4], "not-fmu-opened")

    def test_cleanup_without_selector_splits_allow_protected_pages_by_card_closed(self) -> None:
        self._add_item(777, "done", closed_at_s=3000.0, dispatch_id="ctx_777")
        orca_closed = {"itemNumber": 777, "dispatchId": "ctx_777", "dataDir": str(self.orca_dir)}
        with mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": str(self.ledger_path)}, clear=False):
            self.ledger.record(101, profile_id="prof-1", owner=self.live_owner, url="https://card-closed.example.com/", orca=orca_closed, now=2900.0)
            self.ledger.record(102, profile_id="prof-1", owner=self.live_owner, url="https://idle-protected.example.com/login", now=100.0)
            tabs = [
                _tab(101, "https://card-closed.example.com/", owner=self.live_owner, lastUsedAt=2_900_000, bucket="C", reason="auth-or-payment-title"),
                _tab(102, "https://idle-protected.example.com/login", owner=self.live_owner, lastUsedAt=100_000, bucket="C", reason="auth-or-payment-title"),
            ]
            bridge = _FakeBridge(tabs)
            engine = BrowserEngine()
            engine._ext_bridge_inst = bridge  # type: ignore[assignment]
            try:
                rep = engine.agent_tabs_report(cleanup=True, dry_run=True, idle_minutes=30, now=5000.0)
                self.assertEqual([r["tabId"] for r in rep["reaped"]], [101])
                reap_calls = [(p["tabs"], bool(p.get("allowProtectedPages"))) for m, p in bridge.calls if m == "reapAgentTabs"]
                self.assertEqual(
                    [([t["tabId"] for t in ts], allow) for ts, allow in reap_calls],
                    [([101], True)],
                )
                # Also verify when tab 102 is bucket B in report (reapable), it still passes allowProtectedPages=False
                tabs[1]["bucket"] = "B"
                tabs[1]["reason"] = "idle-agent-tab"
                bridge.calls.clear()
                engine.agent_tabs_report(cleanup=True, dry_run=True, idle_minutes=30, now=5000.0)
                reap_calls2 = [(p["tabs"], bool(p.get("allowProtectedPages"))) for m, p in bridge.calls if m == "reapAgentTabs"]
                self.assertEqual(
                    [([t["tabId"] for t in ts], allow) for ts, allow in reap_calls2],
                    [([102], False), ([101], True)],
                )
            finally:
                engine.shutdown()

    def test_dispatch_context_retry_and_subworker_chain_resolves_card_close(self) -> None:
        self._add_item(960, "done", closed_at_s=5000.0, dispatch_id="ctx_root")
        con = sqlite3.connect(self.orch_db)
        con.execute(
            "INSERT INTO dispatch_contexts(id, assignee_handle, assignee_orca_session_id, process_incarnation, retry_of_dispatch_id) VALUES (?, ?, ?, ?, ?)",
            ("ctx_retry", "structworker_retry", "sess-retry", "structured:sess-retry", "ctx_root"),
        )
        con.execute(
            "INSERT INTO dispatch_contexts(id, assignee_handle, assignee_orca_session_id, process_incarnation, creator_dispatch_id) VALUES (?, ?, ?, ?, ?)",
            ("ctx_sub", "structworker_sub", "sess-sub", "structured:sess-sub", "ctx_retry"),
        )
        con.commit()
        con.close()

        # Sub-worker resolves item 960 through creator -> retry -> root item_links.
        ctx = resolve_orca_context({"_orca": {"sessionId": "sess-sub", "dataDir": str(self.orca_dir)}})
        self.assertIsNotNone(ctx)
        assert ctx is not None
        self.assertEqual(ctx["dispatchId"], "ctx_sub")
        self.assertEqual(ctx["itemNumber"], 960)

        # Ledger entry recorded with only dispatchId still detects closed card via dispatch_contexts chain.
        self.ledger.record(
            301,
            profile_id="prof-1",
            owner=self.live_owner,
            url="https://subworker.example.com",
            orca={"dispatchId": "ctx_sub", "dataDir": str(self.orca_dir)},
            now=4990.0,
        )
        classified = {
            r["tab_id"]: r
            for r in self.ledger.classify(5020.0, idle_sec=1800, orphan_grace_sec=120, session_end_grace_sec=30, card_close_grace_sec=15)
        }
        self.assertEqual(classified[301]["status"], "orphan-orca-card-closed")
        self.assertEqual(classified[301]["orca_item"], 960)
        self.assertTrue(classified[301]["orphan_due"])

        # resolve_item_match_keys expands downward to include retry + subworker dispatches.
        dispatches, _ = resolve_item_match_keys(960, data_dirs=[self.orca_dir])
        self.assertEqual(dispatches, {"ctx_root", "ctx_retry", "ctx_sub"})

    def test_host_pid_fallback_recovers_stripped_mcp_orca_env(self) -> None:
        self._add_dispatch("ctx_codex", "structworker_codex", "sess-codex")
        self._add_item(965, "working", dispatch_id="ctx_codex")
        fake_env = {
            "sessionId": "sess-codex",
            "terminalHandle": "structworker_codex",
            "dataDir": str(self.orca_dir),
        }
        with mock.patch("fmu.orca_context.collect_orca_env_from_pid", return_value=fake_env) as p_fn:
            resolved = resolve_orca_context({}, host_pid=42424)
        p_fn.assert_called_once_with(42424)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved["dispatchId"], "ctx_codex")
        self.assertEqual(resolved["itemNumber"], 965)

    def test_extension_frozen_background_agent_tab_reaps_without_probe_timeout(self) -> None:
        preamble = """
            const tabs = new Map([
              [1, { id: 1, windowId: 10, groupId: 1, active: false, pinned: false, audible: false, discarded: false, frozen: true, status: "complete", url: "https://closesnow.cv/storms", title: "CloseSnow" }],
              [2, { id: 2, windowId: 10, groupId: 1, active: false, pinned: false, audible: false, discarded: false, frozen: true, status: "complete", url: "https://closesnow.cv/from/sea", title: "CloseSnow" }],
              [3, { id: 3, windowId: 10, groupId: -1, active: false, pinned: false, audible: false, discarded: false, frozen: true, status: "complete", url: "https://human.example.com/", title: "Personal" }]
            ]);
            const removed = [];
            let executeCalls = 0;
            const noop = { addListener() {} };
            globalThis.chrome = {
              runtime: { getManifest: () => ({ version: "1.0.0" }), onStartup: noop, onInstalled: noop, onMessage: noop },
              alarms: { create() {}, onAlarm: noop },
              storage: { session: { async get() { return {}; }, async set() {} }, local: { async get() { return {}; }, async set() {} } },
              tabs: {
                onCreated: noop, onRemoved: noop, onActivated: noop, onUpdated: noop, onReplaced: noop,
                async get(id) { return tabs.get(id) || null; },
                async query() { return [...tabs.values()]; },
                async remove(id) { removed.push(id); tabs.delete(id); }
              },
              tabGroups: { onUpdated: noop, onRemoved: noop, async query() { return []; } },
              debugger: { onEvent: noop, onDetach: noop },
              downloads: { onCreated: noop, onChanged: noop, onDeterminingFilename: noop },
              scripting: {
                async executeScript() {
                  executeCalls += 1;
                  return new Promise(() => {});
                }
              }
            };
        """
        body = """
            const mod = await import("./extension/lib/tab_claims.js");
            await mod.claimTab(1, "codex:1:1:x", true, "t1");
            await mod.claimTab(2, "codex:1:1:x", true, "t2", { userTouched: true });
            const res = await mod.reapAgentTabs({
              tabs: [1, 2, 3].map(tabId => ({ tabId, owner: "codex:1:1:x" })),
              dryRun: false,
              reason: "orphan-owner"
            });
            return {
              reapedIds: res.reapedTabs.map(t => t.tabId),
              skipped: res.skipped,
              removed,
              executeCalls
            };
        """
        out = run_bg_json(preamble, body)
        self.assertEqual(out["reapedIds"], [1])
        self.assertEqual(out["removed"], [1])
        self.assertEqual(out["executeCalls"], 0)
        skipped_by_id = {s["tabId"]: s["reason"] for s in out["skipped"]}
        self.assertEqual(skipped_by_id[2], "user-touched")
        self.assertEqual(skipped_by_id[3], "not-fmu-opened")


if __name__ == "__main__":
    unittest.main()
