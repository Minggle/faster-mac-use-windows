#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Ownership ledger, orphan/idle reapers, MCP exit reap, openerTabId inheritance, and `fmu tabs` (offline only)."""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import random
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest import mock

os.environ.setdefault("FMU_RUNTIME_SOCK", "/tmp/fmu-test-tab-ledger.sock")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import run_bg_json, run_bg_node, spawn_bg_node, stop_bg_node  # noqa: E402

from fmu import cli  # noqa: E402
from fmu.browser_cdp import evaluate_page  # noqa: E402
from fmu.browser_session import BrowserTabSession  # noqa: E402
from fmu.ext_bridge import _ExtensionPageAdapter  # noqa: E402
from fmu.request import listener_deadline  # noqa: E402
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


def _identity(tab: dict[str, Any]) -> tuple[str, int]:
    return tab.get("profileId", ""), tab["tabId"]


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
            return {"mode": "safe-reap", "dryRun": p["dryRun"], "policy": {}, "counts": {}, "tabs": self.tabs,
                    "sweptProfiles": sorted({_identity(t)[0] for t in self.tabs}), "reapedTabs": []}
        if method == "reapAgentTabs":
            live = {_identity(t): t for t in self.tabs}
            reaped = [
                {"profileId": r["profileId"], "tabId": r["tabId"], "url": live[_identity(r)]["url"],
                 "title": "", "reason": p["reason"], "closedAt": 1}
                for r in p["tabs"]
                if _identity(r) in live
            ]
            if not p.get("dryRun"):
                closed = {_identity(r) for r in reaped}
                self.tabs = [t for t in self.tabs if _identity(t) not in closed]
            return {"dryRun": bool(p.get("dryRun")), "reapedTabs": reaped, "skipped": []}
        if method == "restoreTabClaims":
            # The next sweep sees restored claims. The previous RPC snapshot stays unchanged.
            claims = {_identity(c): c for c in p["claims"]}
            self.tabs = [
                dict(t, **claims[_identity(t)], opened=True, claimed=True) if _identity(t) in claims else t
                for t in self.tabs
            ]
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
        reloaded = TabLedger(self.path).entries()[":501"]
        self.assertEqual(reloaded["owner_pid"], os.getpid())
        self.assertEqual(reloaded["owner_pid_start_time"], self.me.start)
        self.assertEqual(reloaded["url_origin"], "https://a.example.com")
        self.assertEqual(reloaded["window_id"], 90)
        required = {"tab_id", "window_id", "group_id", "owner_pid", "owner_pid_start_time", "session_id", "parent_tab_id",
                    "opened_at", "last_used_at", "url_origin", "keep_open"}
        self.assertTrue(required <= set(reloaded), required - set(reloaded))
        self.assertNotIn("q=1", self.path.read_text())

    def test_remove_only_persists_matching_keys_once(self) -> None:
        for profile in ("one", "two"):
            self.ledger.record(7, profile_id=profile)
        self.ledger.record(8, profile_id="one")
        with mock.patch.object(self.ledger, "_write", wraps=self.ledger._write) as write:
            self.ledger.remove({"one:9"})
            write.assert_not_called()
            self.ledger.remove({"one:7", "one:8", "one:9"})
            self.ledger.remove({"one:7"})
            write.assert_called_once()
        self.assertEqual(list(self.ledger.entries()), ["two:7"])

    def test_v1_migration_and_profile_collisions(self) -> None:
        self.path.parent.mkdir()
        self.path.write_text(json.dumps({"version": 1, "tabs": {"7": {
            "owner": self.live_owner, "opened_at": 12, "tab_id": 7, "window_id": 90,
            "url_origin": "https://agent.example.com",
        }}}))
        self.assertEqual(self.ledger.entries()[":7"]["opened_at"], 12)
        url = "https://agent.example.com/path"
        a = _tab(7, url, profileId="work", opened=True, owner=self.live_owner)
        b = _tab(7, url, profileId="other", opened=True, owner="other:999:1:x")
        self.ledger.sync([a, b], now=50)
        self.assertEqual(json.loads(self.path.read_text())["version"], 2)
        self.assertEqual(set(self.ledger.entries()), {"work:7", "other:7"})
        self.assertEqual(self.ledger.entries()["work:7"]["opened_at"], 12)
        restored = self.ledger.sync([a, _tab(7, url, profileId="other")], now=55)
        self.assertEqual([r["profile_id"] for r in restored], ["other"])
        self.ledger.sync([a], now=60)
        self.ledger.sync([a], now=60 + MISSING_DROP_SEC)
        self.ledger.remove({"work:7"})
        self.assertEqual(set(self.ledger.entries()), {"other:7"})

    def test_captcha_touch_needs_both_expiry_and_verified_death_plus_grace(self) -> None:
        self.ledger.sync([_tab(
            1, "https://agent.example.com/", opened=True, owner=self.live_owner,
            userTouched=True, touchKind="captcha-handoff", userTouchedAt=990000,
            keep=True, keepReason="captcha_handoff:test", keepExpiresAt=1060000,
        )], now=1000)
        for alive in (True, None):
            self.assertFalse(self._classify(2000, alive_fn=lambda *_: alive)[1]["release_touch"])
        dead = {"alive_fn": lambda *_: False}
        self.assertFalse(self._classify(1000, **dead)[1]["release_touch"])
        self.assertFalse(self._classify(1179, manual=True, **dead)[1]["release_touch"])
        self.assertTrue(self._classify(1180, **dead)[1]["release_touch"])
        self.assertFalse(self._classify(1200, alive_fn=lambda *_: True)[1]["release_touch"])
        self.assertFalse(self._classify(1201, **dead)[1]["release_touch"])

    def test_sync_records_only_fmu_opened_tabs_and_drops_closed_ones(self) -> None:
        tabs = [
            _tab(1, "https://mail.example.com/inbox"),
            _tab(2, "https://work.example.com/x", claimed=True, userTouched=True, keep=True),
            _tab(3, "https://agent.example.com/a", opened=True, owner=self.live_owner, parentTabId=9, lastUsedAt=5_000_000),
        ]
        self.assertEqual(self.ledger.sync(tabs, now=6000.0), [])
        entries = self.ledger.entries()
        self.assertEqual(sorted(entries), [":3"], "human tabs (unclaimed or opened=false) must never enter the ledger")
        self.assertEqual(entries[":3"]["parent_tab_id"], 9)
        self.assertEqual(entries[":3"]["last_used_at"], 5000.0)
        self.ledger.sync(tabs[:2], now=6100.0)
        self.assertIn(":3", self.ledger.entries(), "a briefly missing tab (profile reconnect) is kept")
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

    def test_late_snapshot_cannot_shorten_a_newer_handoff_or_roll_back_last_use(self) -> None:
        tab = _tab(7, "https://agent.example.com/", opened=True, owner=self.live_owner, lastUsedAt=1000000,
                   userTouched=True, touchKind="captcha-handoff", userTouchedAt=1000000, keepExpiresAt=1060000)
        self.ledger.sync([tab], now=1000)
        dead = {"alive_fn": lambda *_: False}
        self._classify(1000, **dead)
        self.ledger.user_touch(":7", "captcha-handoff", 1110000, 1200000)
        self.ledger.sync([{**tab, "lastUsedAt": 900000}], now=1120)
        row = self._classify(1180, **dead)[7]
        self.assertEqual(row["last_used_at"], 1000)
        self.assertEqual(row["user_touched_at"], 1110000)
        self.assertFalse(row["release_touch"])
        self.assertTrue(self._classify(1320, **dead)[7]["release_touch"])

    def test_missing_ledger_row_cannot_be_revived_by_a_matching_human_tab(self) -> None:
        url = "https://agent.example.com/"
        self.ledger.record(7, profile_id="work", owner=self.live_owner, window_id=90, url=url, now=1000)
        self.ledger.sync([_tab(9, url, profileId="work")], now=1100)
        self.assertIn("missing_since", self.ledger.entries()["work:7"])
        # A ledger written before the bridge tracked complete profile queries can contain this marker.
        restored = self.ledger.sync([_tab(7, url, profileId="work")], now=1120, swept_profiles=["work"])
        self.assertEqual(restored, [])
        self.assertNotIn("work:7", self.ledger.entries())

    def test_fresh_open_resets_the_previous_occupant_but_reattach_preserves_takeover(self) -> None:
        url = "https://news.example/a"
        old = _tab(7, url, profileId="work", opened=True, owner=self.live_owner, userTouched=True,
                   touchKind="human", userTouchedAt=1050000, createdAt=1000000, keep=True, parentTabId=5)
        self.ledger.sync([old], now=1050)
        attach = _tab(7, url, profileId="work", claimed=True, owner=self.live_owner, lastUsedAt=1178000)
        restored, = self.ledger.sync([attach], now=1178)
        self.assertEqual((restored["opened_at"], restored["last_used_at"], restored["touch_kind"]), (1000, 1178, "human"))
        # A real new open can even have the same owner, window and origin.
        fresh = self.ledger.record(7, profile_id="work", owner=self.live_owner, window_id=90, url=url, now=1179)
        self.assertEqual(fresh["opened_at"], 1179)
        self.assertFalse(fresh.get("user_touched") or fresh.get("keep_open") or fresh.get("parent_tab_id"))
        # A popup opened while disconnected can reach the daemon through a sweep alone.
        self.ledger.sync([{**old, "createdAt": 1179000, "userTouchedAt": 1180000}], now=1180)
        popup = _tab(7, url, profileId="work", opened=True, owner=self.live_owner, explicitOpen=True, createdAt=1200000)
        self.ledger.sync([popup], now=1201)
        current = self.ledger.entries()["work:7"]
        self.assertEqual(current["opened_at"], 1200)
        self.assertFalse(current.get("user_touched") or current.get("parent_tab_id"))

    def test_late_recycle_reply_cannot_overwrite_human_evidence(self) -> None:
        self.ledger.record(2, profile_id="p", owner=self.live_owner)
        self.ledger.user_touch("p:2", "human", 1000, 0)
        before = self.ledger.entries()
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.ledger.record(2, profile_id="p", owner=self.live_owner, recycled=True)
        self.assertEqual(self.ledger.entries(), before)
        self.assertFalse(self.ledger.record(2, profile_id="q", owner=self.live_owner, recycled=True).get("user_touched"))
        self.assertFalse(self.ledger.record(2, profile_id="p", owner=self.live_owner).get("user_touched"))

    def test_legacy_activation_waits_for_a_newer_timed_handoff(self) -> None:
        tab = _tab(7, "https://news.example/", opened=True, owner=self.live_owner, userTouched=True,
                   touchKind="captcha-handoff", userTouchedAt=1000000, keepExpiresAt=1060000)
        dead = {"alive_fn": lambda *_: False}
        self.ledger.sync([tab], now=1000)
        self._classify(1000, **dead)
        self.ledger.user_touch(":7", "", 0, 0)
        self.ledger.sync([tab], now=1059)  # an older snapshot cannot authorize release
        self.assertFalse(self._classify(1180, **dead)[7]["release_touch"])
        self.ledger.sync([{**tab, "userTouchedAt": 1059000}], now=1180)
        self.assertTrue(self._classify(1180, **dead)[7]["release_touch"])
        self.ledger.user_touch(":7", "human", 1181000, 0)
        self.ledger.sync([{**tab, "userTouchedAt": 1059000}], now=1182)
        self.assertFalse(self._classify(1200, **dead)[7]["release_touch"])

    def test_anonymous_open_needs_evidence_from_the_current_claim(self) -> None:
        url = "https://news.example/a"
        self.ledger.record(7, owner=self.live_owner, window_id=90, url=url, now=1000)
        claim = _tab(7, url, opened=True, allowAudio=True, createdAt=1179000)
        self.ledger.sync([claim], now=1180)
        self.assertNotIn(":7", self.ledger.entries(), "legacy unmute cannot borrow a prior occupant's proof")
        self.ledger.sync([{**claim, "explicitOpen": True}], now=1181)
        restored, = self.ledger.sync([_tab(7, url)], now=1182)
        self.assertEqual(restored["opened_at"], 1179)
        self.assertTrue(restored["explicit_open"])

    def test_replace_tab_id_is_profile_scoped_and_preserves_metadata(self) -> None:
        for profile in ("home", "work"):
            self.ledger.record(20, profile_id=profile, owner=self.live_owner, window_id=91,
                               group_id=9, session_id="task", keep_open=True, parent_tab_id=6, now=1)
        self.ledger.user_touch("work:20", "human", 2211, 0)
        old = self.ledger.entries()
        with mock.patch.object(self.ledger, "_write", wraps=self.ledger._write) as write:
            self.ledger.replace_tab_id("work", 20, 23)
            self.ledger.replace_tab_id("work", 20, 23)
            self.ledger.replace_tab_id("work", 26, 29)
            write.assert_called_once()
        self.assertEqual(self.ledger.entries(), {"home:20": old["home:20"], "work:23": {**old["work:20"], "tab_id": 23}})

    def test_disconnected_profile_ttl_uses_last_observation(self) -> None:
        row = _tab(2, "https://example.com/", opened=True, profileId="work", owner=self.live_owner, lastUsedAt=1000)
        self.ledger.sync([row], now=1)
        self.ledger.sync([row], now=1000)
        self.ledger.sync([], now=1000 + 86399, swept_profiles=["home"])
        self.assertIn("work:2", self.ledger.entries())
        self.ledger.sync([], now=1000 + 86400, swept_profiles=[])
        self.assertFalse(self.ledger.entries())

    def test_randomized_reconnect_preserves_only_matching_identities(self) -> None:
        rng = random.Random(410)
        url = "https://agent.example.com/"
        opened = [
            _tab(tid, url, profileId=profile, opened=True, owner=self.live_owner)
            for profile in ("work", "home") for tid in range(1, 21)
        ]
        self.ledger.sync(opened, now=1000)
        # One profile disconnects. The other still reports a human tab, so its missing claims age out.
        online = [_tab(99, url, profileId="home")]
        self.ledger.sync(online, now=1001)
        self.ledger.sync(online, now=1001 + MISSING_DROP_SEC)
        expected = set()
        reconnect = []
        for profile, tid in map(_identity, opened):
            event = rng.choice(("lost", "attach", "foreign", "moved", "navigated"))
            row = _tab(tid, url + "next", profileId=profile)
            if event == "moved":
                row["windowId"] += 1
            elif event == "navigated":
                row["url"] = "https://human.example.com/"
            elif event in ("attach", "foreign"):
                row.update(claimed=True, owner=self.live_owner if event == "attach" else "other:2:3:x")
            if profile == "work" and event in ("lost", "attach"):
                expected.add((profile, tid))
            reconnect.append(row)
        rng.shuffle(reconnect)
        restored = self.ledger.sync(reconnect, now=2000)
        self.assertCountEqual([(r["profile_id"], r["tab_id"]) for r in restored], expected)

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

    def test_keep_ttl_expiry_and_dead_owner_indefinite_hold(self) -> None:
        dead_owner = f"codex:{_dead_pid()}:5:proj"
        tabs = [
            _tab(71, "https://agent.example.com/captcha", opened=True, owner=self.live_owner, keep=True,
                 keepExpiresAt=1060 * 1000, groupTitle="Devin · proj"),
            _tab(72, "https://agent.example.com/handoff", opened=True, owner=self.live_owner, keep=True),
            _tab(73, "https://agent.example.com/dead", opened=True, owner=dead_owner, keep=True),
        ]
        self.ledger.sync(tabs, now=1000.0)
        entries = self.ledger.entries()
        self.assertEqual(entries[":71"]["keep_expires_at"], 1060.0)
        self.assertEqual(entries[":71"]["group_title"], "Devin · proj")
        self.assertEqual(entries[":72"]["keep_expires_at"], 0.0)
        first = self._classify(1030.0)
        self.assertEqual([first[t]["keep_state"] for t in (71, 72, 73)], ["held", "held", "held"])
        self.assertTrue(all(first[t]["keep_effective"] for t in (71, 72, 73)), "dead owners keep their keep during grace")
        later = self._classify(1030.0 + 121.0)
        self.assertEqual((later[71]["keep_state"], later[71]["release_keep"], later[71]["keep_effective"]), ("expired", True, False))
        self.assertEqual(later[72]["keep_state"], "held", "keeps without a TTL never expire while the owner lives")
        self.assertEqual((later[73]["keep_state"], later[73]["release_keep"]), ("held", False))
        self.assertTrue(later[73]["orphan_due"])
        tabs[0]["keep"] = False
        tabs[0]["keepExpiresAt"] = 0
        self.ledger.sync(tabs, now=1200.0)
        self.assertEqual((self.ledger.entries()[":71"]["keep_open"], self.ledger.entries()[":71"]["keep_expires_at"]), (False, 0.0))

    def test_reserved_labels_and_read_only_summary(self) -> None:
        dead_owner = f"codex:{_dead_pid()}:5:proj"
        self.ledger.record(81, owner=dead_owner, url="https://a.example.com", group_title="Antigravity 2", keep_open=True, now=1.0)
        self.ledger.record(82, owner=self.live_owner, url="https://b.example.com", group_title="Devin · proj", now=1.0)
        self.ledger.record(83, owner=self.live_owner, url="https://c.example.com", now=1.0)
        self.assertEqual(self.ledger.reserved_labels(self.live_owner), {"Antigravity 2"})
        self.assertEqual(self.ledger.reserved_labels(dead_owner), {"Devin · proj"})
        before = self.path.read_text()
        self.assertEqual(self.ledger.summary(now=2.0), {"tracked": 3, "keep": 1, "deadOwner": 1})
        self.assertEqual(self.path.read_text(), before, "status summaries never start grace timers or rewrite the ledger")

    def test_sync_offers_restore_for_same_owner_attach_claim_only(self) -> None:
        self.ledger.record(91, owner=self.live_owner, window_id=90, url="https://agent.example.com/a", now=10.0)
        self.ledger.record(92, owner=self.live_owner, window_id=90, url="https://agent.example.com/b", now=10.0)
        live = [
            _tab(91, "https://agent.example.com/a", claimed=True, owner=self.live_owner),
            _tab(92, "https://agent.example.com/b", claimed=True, owner="codex:1:1:other"),
        ]
        self.assertEqual([r["tab_id"] for r in self.ledger.sync(live, now=20.0)], [91])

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
            os.environ.pop("FMU_TAB_KEEP_TTL_MIN", None)
            self.assertEqual(get_tab_cleanup_policy()["keepTtlSec"], 2700, "captcha_handoff keeps default to 45 min")
            os.environ["FMU_TAB_KEEP_TTL_MIN"] = "10"
            try:
                self.assertEqual(get_tab_cleanup_policy()["keepTtlSec"], 600)
            finally:
                os.environ.pop("FMU_TAB_KEEP_TTL_MIN", None)


class RuntimeCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(
            os.environ,
            {
                "FMU_TAB_LEDGER": str(Path(self._tmp.name) / "agent-tabs.json"),
                "FMU_CLOSED_TABS_LOG": str(Path(self._tmp.name) / "closed_tabs.jsonl"),
                "FMU_PREFS": str(Path(self._tmp.name) / "prefs.json"),
                "FMU_BRIDGE_PORT": "0",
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

    def test_maintenance_reaps_dead_owner_tabs_but_spares_held_touched_and_human(self) -> None:
        dead_owner = f"codex:{_dead_pid()}:99:proj"
        tabs = [
            _tab(31, "https://mail.example.com/inbox"),
            _tab(32, "https://agent.example.com/a", opened=True, owner=dead_owner),
            _tab(33, "https://agent.example.com/keep", opened=True, owner=dead_owner, keep=True, bucket="C", reason="keep"),
            _tab(34, "https://agent.example.com/touched", opened=True, owner=dead_owner, userTouched=True, bucket="C", reason="user-touched"),
            _tab(35, "https://agent.example.com/probe", opened=True, owner=dead_owner, bucket="C", reason="probe-failed"),
        ]
        bridge = self._install_bridge(tabs)
        t0 = time.time()
        self.rt.run_maintenance_sweep(now_ms=int(t0 * 1000))
        self.assertNotIn("reapAgentTabs", [m for m, _ in bridge.calls], "first sighting of a dead owner only starts the grace timer")
        res = self.rt.run_maintenance_sweep(now_ms=int((t0 + 130) * 1000))
        reap_calls = [p for m, p in bridge.calls if m == "reapAgentTabs"]
        self.assertEqual([[t["tabId"] for t in p["tabs"]] for p in reap_calls], [[32]])
        self.assertEqual(reap_calls[0]["tabs"][0]["owner"], dead_owner)
        self.assertNotIn("releaseKeep", reap_calls[0]["tabs"][0])
        self.assertEqual([r["tabId"] for r in res["orphanReap"]["reapedTabs"]], [32])
        self.assertEqual(res["orphanReap"]["skippedCounts"], {"keep": 1, "user-touched": 1, "probe-failed": 1})
        self.assertEqual(sorted(TabLedger().entries()), [":33", ":34", ":35"])
        self.assertEqual(sorted(t["tabId"] for t in bridge.tabs), [31, 33, 34, 35])

    def test_keep_tab_ids_cover_idle_pass_orphan_pass_and_close_all(self) -> None:
        owner = f"codex:{_dead_pid()}:99:proj"
        bridge = self._install_bridge([_tab(32, "https://agent.example.com/a", opened=True, owner=owner)])
        t0 = int(time.time() * 1000)
        self.rt.run_maintenance_sweep(now_ms=t0)
        res = json.loads(self.rt.execute({"cleanupTabs": {"nowMs": t0 + 130000, "keepTabIds": [32]}, "format": "json"}))
        self.assertEqual(bridge.calls[-1][0], "sweepTabs")
        self.assertEqual(bridge.calls[-1][1]["keepTabIds"], [32])
        self.assertEqual(res["orphanReap"]["skippedCounts"], {"keep": 1})
        self.rt.execute({"closeAgentTabs": {"all": True, "force": True, "keepTabIds": [32]}})
        self.assertEqual(bridge.calls[-1][0], "closeAgentTabs")
        self.assertEqual(bridge.calls[-1][1]["keepTabIds"], [32])

    def test_only_expired_dead_owner_handoff_reaches_extension(self) -> None:
        owner = f"codex:{_dead_pid()}:99:proj"
        t0 = int(time.time())
        tabs = [
            _tab(tid, "https://agent.example.com/", opened=True, owner=owner,
                 userTouched=True, touchKind=kind, userTouchedAt=t0 * 1000,
                 keepExpiresAt=(t0 + 60) * 1000, bucket="C", reason="user-touched")
            for tid, kind in enumerate(("human", "captcha-handoff", ""), start=1)
        ]
        bridge = self._install_bridge(tabs)
        engine = self.rt.browser
        engine.agent_tabs_report(now=t0)
        early = engine.agent_tabs_report(now=t0 + 179, cleanup=True, dry_run=True)
        self.assertFalse(early["reaped"])
        due = engine.agent_tabs_report(now=t0 + 180, cleanup=True, dry_run=True)
        self.assertEqual([r["tabId"] for r in due["reaped"]], [2])
        engine.reap_ledger_orphans(now=t0 + 180)
        reap = [p["tabs"] for method, p in bridge.calls if method == "reapAgentTabs"]
        self.assertEqual([[r["tabId"] for r in batch] for batch in reap], [[2], [2]])
        self.assertEqual(reap[-1][0]["releaseTouchAt"], t0 * 1000)

    @mock.patch("fmu.tab_ledger.proc_info", return_value=None)
    def test_randomized_cleanup_after_reconnect_and_takeover(self, _dead: mock.Mock) -> None:
        engine = self.rt.browser
        url = "https://agent.example.com/handoff"
        start = 10_000
        for seed in range(410, 418):
            os.environ["FMU_TAB_LEDGER"] = str(Path(self._tmp.name) / f"ledger-{seed}.json")
            rng = random.Random(seed)
            # Two profiles reuse every numeric tab ID. The owner is already dead at first sight.
            expires = {
                (profile, tid): start + rng.choice((10, 30, 60))
                for profile in ("work", "home") for tid in range(1, 7)
            }
            bridge = self._install_bridge([
                _tab(tid, url, opened=True, profileId=profile, owner="codex:42:77:p",
                     userTouched=True, touchKind="captcha-handoff", userTouchedAt=start * 1000,
                     keep=True, keepExpiresAt=expiry * 1000, bucket="C", reason="user-touched")
                for (profile, tid), expiry in expires.items()
            ])
            engine.agent_tabs_report(now=start)
            taken = set()
            for elapsed in (5, 60, 129, 130, 149, 150, 179, 180):
                now = start + elapsed
                with self.subTest(seed=seed, elapsed=elapsed):
                    profile = rng.choice(("home", "work"))
                    for i, tab in enumerate(bridge.tabs):
                        if tab["profileId"] == profile:
                            # Chrome lost this profile's session claims on reconnect.
                            bridge.tabs[i] = _tab(tab["tabId"], url, profileId=profile)
                        elif rng.randrange(5) == 0:
                            tab.update(touchKind="human", userTouchedAt=now * 1000)
                            taken.add(_identity(tab))
                    rng.shuffle(bridge.tabs)
                    # Only untouched handoffs become eligible, exactly 120s after expiry.
                    due = {key for key, expiry in expires.items() if now >= expiry + 120} - taken
                    bridge.calls.clear()
                    first = engine.agent_tabs_report(now=now, cleanup=True)
                    again = engine.agent_tabs_report(now=now, cleanup=True)
                    requests = [_identity(t) for m, p in bridge.calls if m == "reapAgentTabs" for t in p["tabs"]]
                    self.assertTrue(taken.isdisjoint(requests))
                    self.assertEqual(again["reaped"], [])
                    self.assertCountEqual(requests, due)
                    self.assertCountEqual(map(_identity, first["reaped"]), due)
                    for key in due:
                        del expires[key]
                    self.assertCountEqual(map(_identity, bridge.tabs), expires.keys())

    @mock.patch("fmu.tab_ledger.proc_info", return_value=None)
    def test_maintenance_uses_live_ownership_after_restore(self, _dead: mock.Mock) -> None:
        # The extension sees a user activation while claims are lost, before the daemon reconnects.
        bridge = self.rt.browser._ext_bridge
        proc = spawn_bg_node(_CHROME_FIXTURE, relay_port=bridge.port, body="""
for (const fn of state.listeners.onActivated) fn({tabId: 3, windowId: 90});
state.tabs.find(t => t.id === 6).windowId = 91;
""")
        self.addCleanup(stop_bg_node, proc)
        self.assertTrue(bridge.wait_connected(3))
        ledger = TabLedger()
        for tid in (2, 3, 6):
            ledger.record(tid, owner="codex:42:77:p", window_id=90, url="https://agent.example.com/", now=1000)
        ledger.classify(1000, idle_sec=1800, orphan_grace_sec=120, session_end_grace_sec=30)
        with mock.patch.object(bridge, "call_rpc", wraps=bridge.call_rpc) as rpc:
            first = self.rt.run_maintenance_sweep(now_ms=1120000)["orphanReap"]
            again = self.rt.run_maintenance_sweep(now_ms=1120000)["orphanReap"]
        requested = [r["tabId"] for call in rpc.call_args_list if call.args[0] == "reapAgentTabs" for r in call.args[1]["tabs"]]
        self.assertEqual(requested, [2])
        self.assertEqual([t["tabId"] for t in first["reapedTabs"]], [2])
        self.assertEqual(again["reapedTabs"], [])
        self.assertTrue(ledger.entries()[":3"]["user_touched"])

    @mock.patch("fmu.tab_ledger.proc_info", return_value=None)
    def test_creation_and_legacy_unmute_retire_proof_in_only_one_profile(self, _dead: mock.Mock) -> None:
        url = "https://news.example/a"
        engine = self.rt.browser
        for path in ("manual", "background"):
            for case in ("created", "legacy-unmute", "legacy-unmute-cold"):
                with self.subTest(path=path, case=case):
                    os.environ["FMU_TAB_LEDGER"] = str(Path(self._tmp.name) / f"{path}-{case}.json")
                    ledger = TabLedger()
                    owner = "codex:41:77:p"
                    work = _tab(7, url, profileId="work", opened=True, owner=owner if case == "created" else "",
                                groupId=55, groupTitle="Agent", allowAudio=True, createdAt=1000000, lastUsedAt=1000000)
                    # Old unmute claims persisted opened=true, but no owner, session or parent.
                    legacy = {"profile_id": "work", "tab_id": 7, "window_id": 90, "opened_at": 1000,
                              "url_origin": "https://news.example", "session_id": "", "owner": work["owner"]}
                    ledger.path.write_text(json.dumps({"version": 2, "tabs": {"work:7": legacy}}))
                    bridge = self._install_bridge([work])
                    if case == "created":
                        engine._on_extension_event({"type": "tabCreated", "profileId": "work", "tabId": 7})
                    elif case == "legacy-unmute":
                        engine.agent_tabs_report(now=1178)
                        self.assertNotIn("work:7", json.loads(ledger.path.read_text())["tabs"])
                    self.assertEqual([r for r in engine._ledger_proof() if r["profileId"] == "work"], [])
                    ledger.record(7, profile_id="home", owner=owner, window_id=90, url=url, now=1000)
                    ledger.classify(1178, idle_sec=1800, orphan_grace_sec=120, session_end_grace_sec=30)
                    bridge.tabs = [_tab(7, url, profileId="work"), _tab(7, url, profileId="home")]
                    for now, expected in ((2801, [("home", 7)]), (2802, [])):
                        if path == "manual":
                            closed = engine.agent_tabs_report(now=now, cleanup=True)["reaped"]
                        else:
                            closed = self.rt.run_maintenance_sweep(now_ms=now * 1000)["orphanReap"]["reapedTabs"]
                        self.assertEqual(list(map(_identity, closed)), expected)
                        self.assertEqual(list(map(_identity, bridge.tabs)), [("work", 7)])
                        self.assertNotIn("work:7", ledger.entries())

    @mock.patch("fmu.tab_ledger.proc_info", return_value=None)
    def test_reconnect_never_reclaims_a_replacement_or_takeover(self, _dead: mock.Mock) -> None:
        url = "https://news.example/a"
        engine = self.rt.browser
        for path in ("manual", "background"):
            def cleanup(now: int) -> list[tuple[str, int]]:
                if path == "manual":
                    return list(map(_identity, engine.agent_tabs_report(now=now, cleanup=True)["reaped"]))
                result = self.rt.run_maintenance_sweep(now_ms=now * 1000)
                return list(map(_identity, result["chrome"]["reapedTabs"] + result["orphanReap"]["reapedTabs"]))

            for case in ("removed", "reaped", "late", "empty", "moved", "navigated", "foreign", "takeover", "partial"):
                with self.subTest(path=path, case=case):
                    os.environ["FMU_TAB_LEDGER"] = str(Path(self._tmp.name) / f"{path}-{case}.json")
                    ledger = TabLedger()
                    work = _tab(7, url, profileId="work", opened=True, owner="codex:41:77:p",
                                userTouched=True, touchKind="captcha-handoff", userTouchedAt=1000000,
                                keepExpiresAt=1060000)
                    home = _tab(7, url, profileId="home", opened=True, owner=work["owner"])
                    bridge = self._install_bridge([work, home])
                    engine.agent_tabs_report(now=1000)
                    replacement = _tab(7, "https://news.example/human", profileId="work")
                    if case == "removed":
                        engine._on_extension_event({"type": "tabRemoved", "profileId": "work", "tabId": 7})
                    elif case in ("reaped", "late"):
                        # The sweep returns a pre-close snapshot even after the removal event.
                        def stale_sweep(method, params, **kwargs):
                            self.assertEqual(method, "sweepTabs")
                            reaped = [work] if case == "reaped" else []
                            if reaped:
                                engine._on_extension_event({"type": "tabsReaped", "tabs": reaped})
                            else:
                                engine._on_extension_event({"type": "tabRemoved", "profileId": "work", "tabId": 7})
                            return {"tabs": [work], "reapedTabs": reaped, "sweptProfiles": ["work"]}

                        with mock.patch.object(bridge, "call_rpc", side_effect=stale_sweep):
                            self.rt.run_maintenance_sweep(now_ms=1100000)
                        self.assertNotIn("work:7", ledger.entries())
                    elif case == "takeover":
                        engine._on_extension_event({"type": "tabUserTouched", "profileId": "work", "tabId": 7,
                                                    "reason": "activated", "touchKind": "human", "userTouchedAt": 1176000})
                        # An older sweep reply must not roll back the newer event.
                        ledger.sync([work], now=1177)
                        self.assertEqual(ledger.entries()["work:7"]["user_touched_at"], 1176000)
                    elif case not in ("empty", "partial"):
                        change = {"moved": {"windowId": 91}, "navigated": {"url": "https://other.example/"},
                                  "foreign": {"claimed": True, "owner": "other:52:77:p"}}[case]
                        bridge.tabs = [{**replacement, **change}]
                        engine.agent_tabs_report(now=1100)
                    if case == "empty":
                        with mock.patch.object(bridge, "call_rpc", return_value={"tabs": [], "sweptProfiles": ["work"]}):
                            engine.agent_tabs_report(now=1100)
                    bridge.tabs = [replacement, home]
                    if case == "partial":
                        # Only work answers the refresh. Home can still perform the final ownership check.
                        rpc = bridge.call_rpc

                        def fail_home_refresh(method, params, **kwargs):
                            if method == "sweepTabs" and params.get("mode") == "off":
                                return {"tabs": bridge.tabs[:1], "sweptProfiles": ["work"]}
                            return rpc(method, params, **kwargs)

                        bridge.call_rpc = fail_home_refresh
                    expected = [("home", 7), ("work", 7)] if case == "partial" else [("home", 7)]
                    self.assertCountEqual(cleanup(1180), expected)
                    self.assertEqual(cleanup(1181), [])
                    self.assertEqual(list(map(_identity, bridge.tabs)), [] if case == "partial" else [("work", 7)])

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
        self.assertEqual(dry["skippedCounts"], {"stateful-workspace": 1})

        orphans = json.loads(self.rt.execute({"agentTabs": {"op": "cleanup", "orphansOnly": True, "dryRun": True, "format": "json"}}))
        self.assertEqual(orphans["reaped"], [], "orphans-only skips idle tabs of a live owner and protected orphans")
        text = format_agent_tabs_report(rep)
        self.assertIn("idle_or_orphaned=66.7%", text)

    def test_expired_keep_on_ended_session_is_reaped_with_release(self) -> None:
        ident = CallerIdentity("Devin", os.getpid(), self.me.start, "proj")
        t0 = time.time()
        tabs = [
            _tab(35, "https://agent.example.com/captcha", opened=True, owner=ident.owner, keep=True, bucket="C",
                 reason="keep:captcha_handoff:turnstile", keepExpiresAt=int((t0 - 1) * 1000), lastUsedAt=int((t0 - 60) * 1000)),
            _tab(36, "https://agent.example.com/handoff", opened=True, owner=ident.owner, keep=True, bucket="C",
                 reason="keep:handoff", lastUsedAt=int((t0 - 60) * 1000)),
        ]
        bridge = self._install_bridge(tabs)
        self.rt.run_maintenance_sweep(now_ms=int(t0 * 1000))
        TabLedger().end_host(os.getpid(), self.me.start, now=t0)
        self.rt.run_maintenance_sweep(now_ms=int((t0 + 31) * 1000))
        reap = [p for m, p in bridge.calls if m == "reapAgentTabs"]
        self.assertEqual([[t["tabId"] for t in p["tabs"]] for p in reap], [[35]], "a live owner's unexpired keep still protects")
        self.assertTrue(reap[0]["tabs"][0]["releaseKeep"])

    def test_concurrent_idle_scans_claim_one_slot(self) -> None:
        started, resume = threading.Event(), threading.Event()

        def scan():
            started.set()
            self.assertTrue(resume.wait(3))
            return set()

        with mock.patch.object(self.rt.browser, "active_session_short_ids", side_effect=scan) as active:
            first = self.rt._pool.submit(self.rt._prune_idle_clients, now=100)
            try:
                self.assertTrue(started.wait(1))
                second = self.rt._pool.submit(self.rt._prune_idle_clients, now=100)
                self.assertEqual(second.result(timeout=0.5), [])
            finally:
                resume.set()
            self.assertEqual(first.result(timeout=1), [])
            active.assert_called_once()

    def test_bridge_moves_discarded_tab_and_records_child_before_sweep(self) -> None:
        engine = self.rt.browser
        bridge = engine.ensure_bridge()
        proc = spawn_bg_node(_CHROME_FIXTURE + """
chrome.runtime.getURL = file => "data:text/plain," + file;
chrome.storage.local = {get: async () => ({fmuProfileId:"work"})};
""", relay_port=bridge.port, body="""
const base = state.tabs[1];
state.tabs.push({...base,id:20});
await claimTab(20,"codex:42:1:t",true);
const query = chrome.tabs.query;
let first = true;
chrome.tabs.query = async () => {
  if (first) {
    first = false;
    const tab = {...base,id:30,openerTabId:20,pinned:true};
    state.tabs.push(tab);
    for (const fn of state.listeners.onCreated) fn(tab);
    await new Promise(setImmediate);
  }
  return query();
};
""")
        self.addCleanup(stop_bg_node, proc)
        self.assertTrue(bridge.wait_connected(4))
        status = json.loads(self.rt.execute({"bridgeStatus": True, "format": "json"}))
        self.assertRegex(status["extensionBuild"], r"^[a-f0-9]{64}$")
        self.assertEqual(status["extensionBuild"], status["client"]["extensionBuild"])
        ledger = TabLedger()
        ledger.record(20, profile_id="work", owner="codex:42:1:t", window_id=90, url="https://agent.example.com")
        page = _ExtensionPageAdapter(bridge, 20, profile_id="work")
        engine._tabs["a"] = BrowserTabSession(engine, "a", page, None, is_extension=True)
        bridge.call_rpc("listTabs", {})
        self.assertEqual(ledger.entries()["work:30"]["parent_tab_id"], 20)
        client = bridge._tab_to_client[20]
        parked = engine.sweep_tabs(mode="park", now_ms=int(time.time()*1000)+4000000)
        self.assertEqual(parked["chrome"]["parkedTabIds"], [23])
        self.assertEqual(page.chrome_tab_id, 23)
        self.assertNotIn(20, bridge._tab_to_client)
        self.assertEqual(bridge._tab_to_client[23], client)
        self.assertEqual(sorted(ledger.entries()), ["work:23", "work:30"])
        result = json.loads(self.rt.execute({"closeAgentTabs": True, "force": True, "all": True, "format": "json"}))
        self.assertEqual(result["closedCount"], 1)
        self.assertEqual(result["skippedCounts"], {"pinned": 1, "unowned": 6})
        self.assertEqual(list(ledger.entries()), ["work:30"])

    def test_controls_finish_while_playwright_worker_is_blocked(self) -> None:
        engine = self.rt.browser
        bridge = self._install_bridge([])
        bridge.get_status = lambda: {"connected": True, "port": 1, "preferredPort": 1, "wsUrl": "ws://test"}
        page = mock.Mock()
        engine._tabs["headless"] = BrowserTabSession(engine, "headless", page, None)
        started, resume = threading.Event(), threading.Event()
        blocked = self.rt._pool.submit(engine._run_sync, lambda: (started.set(), resume.wait(8)))
        self.assertTrue(started.wait(2))
        try:
            with mock.patch.object(self.rt, "_prune_idle_clients", side_effect=AssertionError("control pruned")):
                for key in ("bridgeStatus", "listTabs", "closeAgentTabs", "sweepTabs", "cleanupTabs", "agentTabs"):
                    request = {key: {"format": "json"}, "all": True, "force": True, "format": "json"}
                    start = time.monotonic()
                    result = self.rt._pool.submit(self.rt.execute_for_client, request, None).result(timeout=1)
                    self.assertLess(time.monotonic() - start, 1, key)
                    if key == "bridgeStatus":
                        self.assertTrue(json.loads(result)["connected"])
                    elif key == "listTabs":
                        self.assertIn("session=headless", result)
                    elif key not in ("agentTabs",):
                        self.assertEqual(json.loads(result)["skippedCounts"], {"playwright-busy": 1})
                self.assertIn(("closeAgentTabs", {"force": True}), bridge.calls)
                self.assertEqual({m for m, _ in bridge.calls}, {"listTabs", "closeAgentTabs", "sweepTabs"})
                self.assertEqual(self.rt._pool.submit(engine.active_session_short_ids).result(timeout=1), set())
        finally:
            resume.set()
            blocked.result(timeout=1)
        engine._run_sync(lambda: None)
        page.close.assert_not_called()

    def test_playwright_evaluation_timeout_frees_worker(self) -> None:
        engine = self.rt.browser
        session = engine.create_tab("about:blank", mode="headless")
        token = listener_deadline.set(time.monotonic() + 0.15)
        try:
            started = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, "evaluation timed out"):
                engine._run_sync(lambda: evaluate_page(session._raw_page, "() => new Promise(r => setTimeout(r, 3000))"))
            self.assertLess(time.monotonic() - started, 1)
        finally:
            listener_deadline.reset(token)
        self.assertEqual(engine._run_sync(lambda: evaluate_page(session._raw_page, "() => 6 * 7")), 42)
        self.assertEqual(engine._run_sync(lambda: evaluate_page(session._raw_page, "x => x * 7", 6)), 42)

    def test_evaluate_page_passes_required_impl_arg_and_enforces_deadline(self) -> None:
        from playwright.sync_api import Page as PlaywrightPage

        calls: list[tuple[str, Any]] = []
        cancelled = False

        class _StrictImpl:
            async def evaluate(self, expression: str, arg: Any) -> Any:
                nonlocal cancelled
                calls.append((expression, arg))
                if expression == "hang":
                    try:
                        await asyncio.sleep(5)
                    except asyncio.CancelledError:
                        cancelled = True
                        raise
                return (expression, arg)

        page = object.__new__(PlaywrightPage)
        page._impl_obj = _StrictImpl()  # type: ignore[attr-defined]
        page._sync = asyncio.run  # type: ignore[attr-defined]

        self.assertEqual(evaluate_page(page, "() => 1"), ("() => 1", None))
        self.assertEqual(evaluate_page(page, "x => x", 0), ("x => x", 0))
        self.assertEqual(evaluate_page(page, "x => x", {"k": "v"}), ("x => x", {"k": "v"}))
        self.assertEqual(calls, [("() => 1", None), ("x => x", 0), ("x => x", {"k": "v"})])

        token = listener_deadline.set(time.monotonic() - 1.0)
        try:
            with self.assertRaisesRegex(TimeoutError, "deadline expired"):
                evaluate_page(page, "() => 2")
        finally:
            listener_deadline.reset(token)
        self.assertEqual(len(calls), 3)

        loop = asyncio.new_event_loop()
        try:
            page._sync = loop.run_until_complete  # type: ignore[attr-defined]
            token = listener_deadline.set(time.monotonic() + 0.05)
            try:
                with self.assertRaisesRegex(TimeoutError, "evaluation timed out"):
                    evaluate_page(page, "hang")
            finally:
                listener_deadline.reset(token)
            self.assertFalse(cancelled)
        finally:
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

        fallback_calls: list[tuple[Any, ...]] = []

        class _FallbackPage:
            def evaluate(self, *args: Any) -> tuple[Any, ...]:
                fallback_calls.append(args)
                return args

        self.assertEqual(evaluate_page(_FallbackPage(), "() => 3"), ("() => 3",))
        self.assertEqual(evaluate_page(_FallbackPage(), "x => x", 9), ("x => x", 9))
        self.assertEqual(fallback_calls, [("() => 3",), ("x => x", 9)])

    def test_tab_claimed_and_replaced_during_sweep_survive_stale_snapshot(self) -> None:
        engine = self.rt.browser
        old = _tab(20, "https://example.com/", profileId="work", opened=True, owner="fixture")
        bridge = self._install_bridge([old])
        ledger = TabLedger()
        ledger.sync([old])
        pages = [_ExtensionPageAdapter(bridge, 20, profile_id=name) for name in ("work", "home")]
        for page in pages:
            engine._tabs[page.profile_id] = BrowserTabSession(engine, page.profile_id, page, None, is_extension=True)

        def snapshot(method, *args, **kwargs):
            engine._on_extension_event({"type": "tabReplaced", "profileId": "work", "oldTabId": 20, "newTabId": 23})
            engine._on_extension_event({**old, "type": "tabClaimed", "tabId": 30, "parentTabId": 23})
            return {"tabs": [old], "sweptProfiles": ["work"]}

        with mock.patch.object(bridge, "call_rpc", side_effect=snapshot):
            engine.sweep_tabs()
        self.assertEqual([p.chrome_tab_id for p in pages], [23, 20])
        self.assertEqual(sorted(ledger.entries()), ["work:23", "work:30"])
        self.assertEqual(ledger.entries()["work:30"]["parent_tab_id"], 23)

    def test_idle_scan_only_when_due_and_retries_after_failure(self) -> None:
        prune = self.rt._prune_idle_clients
        with mock.patch.object(self.rt.browser, "active_session_short_ids", return_value=set()) as scan:
            prune(now=100)
            prune(now=109.999)
            prune(now=110, idle_sec=0)
            scan.assert_called_once()
            scan.side_effect = RuntimeError("busy scan failed")
            with self.assertRaisesRegex(RuntimeError, "busy scan failed"):
                prune(now=110)
            scan.side_effect = None
            prune(now=110)
            prune(now=112, min_interval_s=2)
            prune(now=112, min_interval_s=0)
            self.assertEqual(scan.call_count, 5)

    def test_idle_scan_rechecks_activity_and_concurrent_prune(self) -> None:
        clients = self.rt.browser.clients
        ident = CallerIdentity("Codex", os.getpid(), self.me.start, "back")
        client = clients.client_for(ident)
        client.last_active = 1
        started, resume = threading.Event(), threading.Event()

        def scan() -> set[str]:
            started.set()
            self.assertTrue(resume.wait(5))
            return set()

        with mock.patch.object(self.rt.browser, "active_session_short_ids", scan):
            pending = self.rt._pool.submit(self.rt._prune_idle_clients, idle_sec=10, now=100)
            self.assertTrue(started.wait(5))
            try:
                # A second sweep sees a busy tab while the first is probing.
                self.assertEqual(clients.take_idle(10, {client.short_id}, now=100), [])
            finally:
                resume.set()
            self.assertEqual(pending.result(timeout=5), [])

        def returning() -> set[str]:
            clients.client_for(ident)
            return set()

        with mock.patch.object(self.rt.browser, "active_session_short_ids", returning):
            self.assertEqual(self.rt._prune_idle_clients(idle_sec=10, now=110), [])
        self.assertIs(clients.by_short(client.short_id), client)

    def test_idle_prune_retires_owner_with_activity_cutoff(self) -> None:
        bridge = self._install_bridge([])
        start = self.me.start
        idle_ident = CallerIdentity("Antigravity", os.getpid(), start, "idle-task")
        back_ident = CallerIdentity("Antigravity", os.getpid(), start, "back-task")
        idle = self.rt.browser.clients.client_for(idle_ident)
        back = self.rt.browser.clients.client_for(back_ident)
        idle.last_active = back.last_active = time.time() - 4000
        self.rt.browser.clients._last_idle_prune = 0.0
        self.rt.execute_for_client({"agentSessions": {"format": "json"}}, back_ident)
        self.assertIs(self.rt.browser.clients.by_short(idle.short_id), idle)
        self.rt.execute_for_client({"code": "1"}, back_ident)
        deadline = time.time() + 5
        while time.time() < deadline and not any(m == "retireOwner" for m, _ in bridge.calls):
            time.sleep(0.02)
        time.sleep(0.1)
        retire = [p for m, p in bridge.calls if m == "retireOwner"]
        self.assertEqual([p["owner"] for p in retire], [idle.owner], "a session coming back is never retired under itself")
        self.assertEqual(retire[0]["before"], int(idle.last_active * 1000))
        self.assertIn("Antigravity · idle-task", retire[0]["titles"])

        swept = self.rt.browser.clients.client_for(CallerIdentity("Codex", os.getpid(), start, "sweep-task"))
        swept.last_active = time.time() - 4000
        res = self.rt.run_maintenance_sweep()
        self.assertIn(swept.short_id, res["retiredIdleSessions"])
        retire = [p for m, p in bridge.calls if m == "retireOwner"]
        self.assertEqual(retire[-1]["owner"], swept.owner)
        self.assertEqual(retire[-1]["before"], int(swept.last_active * 1000))

    def test_idle_scan_overlapping_request_keeps_session_until_next_scan(self) -> None:
        ident = CallerIdentity("Codex", os.getpid(), self.me.start, "busy")
        browser = self.rt.browser
        entered, resume = threading.Event(), threading.Event()

        def execute(req):
            entered.set()
            self.assertTrue(resume.wait(5))
            return req["agent"]

        with mock.patch.object(self.rt, "execute", execute):
            pending = self.rt._pool.submit(self.rt.execute_for_client, {"code": "1"}, ident)
            try:
                self.assertTrue(entered.wait(5))
                client, = browser.clients.live()
                now = client.last_active + 60
                prune = self.rt._prune_idle_clients
                self.assertEqual(prune(idle_sec=10, now=now, min_interval_s=0), [])

                def scan():
                    # The request publishes its page after the tab snapshot but before commit.
                    resume.set()
                    self.assertEqual(pending.result(5), client.short_id)
                    return set()

                with mock.patch.object(browser, "active_session_short_ids", scan):
                    self.assertEqual(prune(idle_sec=10, now=now, min_interval_s=0), [])
                self.assertIs(browser.clients.by_short(client.short_id), client)
                self.assertEqual(prune(idle_sec=10, now=now, min_interval_s=0), [client])
            finally:
                resume.set()
                pending.result(5)

    def test_idle_retirement_rechecks_headless_page_on_worker(self) -> None:
        browser = self.rt.browser
        client = browser.clients.client_for(CallerIdentity("Codex", os.getpid(), self.me.start, "late"))
        tid = client.short_id + ".sub:t1"
        page = mock.Mock()
        page.is_closed.return_value = False
        session = mock.Mock(is_extension=False, group_name=client.label, _raw_page=page)
        with mock.patch.object(browser, "_raw_browser", mock.Mock()), mock.patch.dict(browser._tabs, {tid: session}):
            browser.retire_client(client, idle=True)
            page.close.assert_not_called()
            self.assertIs(browser._tabs[tid], session)
            browser.retire_client(client)
            page.close.assert_called_once_with()
            self.assertNotIn(tid, browser._tabs)

    def test_retirement_events_keep_human_and_other_profile_ledger_rows(self) -> None:
        owner = "codex:4242:77:proj"
        ledger = TabLedger()
        for profile in ("one", "two"):
            for tid in (2, 3):
                ledger.record(tid, profile_id=profile, owner=owner, now=100)
        events = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:4242:77:proj";
for (const id of [2, 3]) {
  (await chrome.tabs.get(id)).url = "about:blank";
  await claimTab(id, owner, true);
}
const get = chrome.tabs.get;
chrome.tabs.get = async id => {
  const tab = {...await get(id)};
  if (id === 3) {
    const pinned = await get(2);
    pinned.pinned = true;
    for (const fn of state.listeners.onUpdated) fn(2, {pinned:true}, pinned);
  }
  return tab;
};
await handleRpc({id:1, method:"retireOwner", params:{owner}});
return state.bridgeEvents.filter(event => ["tabRemoved", "tabUserTouched"].includes(event.type));
""")
        for event in events:
            self.rt.browser._on_extension_event({**event, "profileId": "one"})
        rows = ledger.entries()
        self.assertEqual(set(rows), {"one:2", "two:2", "two:3"})
        self.assertEqual(rows["one:2"]["touch_kind"], "human")
        self.assertFalse(rows["two:2"].get("touch_kind"))

    def test_fresh_session_label_skips_stale_ledger_group(self) -> None:
        self._install_bridge([])
        dead_owner = f"devin:{_dead_pid()}:3:proj"
        TabLedger().record(37, owner=dead_owner, url="https://agent.example.com/x", group_title="Devin · proj", now=time.time())
        ident = CallerIdentity("Devin", os.getpid(), self.me.start, "proj")
        self.rt.execute_for_client({"agentSessions": {"format": "json"}}, ident)
        self.assertEqual([c.label for c in self.rt.browser.clients.live()], ["Devin · proj 2"])

    def test_explicit_close_paths_forward_ledger_proof(self) -> None:
        owner = f"devin:{os.getpid()}:{self.me.start}:proj"
        TabLedger().record(38, owner=owner, window_id=90, url="https://agent.example.com/a", now=time.time())
        TabLedger().record(39, owner="codex:1:1:other", window_id=90, url="https://agent.example.com/b", now=time.time())
        bridge = self._install_bridge([])
        self.rt.browser.close_chrome_tab(38)
        self.rt.browser.close_chrome_tab(40)
        close_tab = [p for m, p in bridge.calls if m == "closeTab"]
        self.assertEqual([c["tabId"] for c in close_tab[0]["ledgerClaims"]], [38])
        self.assertEqual(close_tab[0]["ledgerClaims"][0]["urlOrigin"], "https://agent.example.com")
        self.assertNotIn("ledgerClaims", close_tab[1], "no ledger row means no ownership proof")
        client = self.rt.browser.clients.client_for(CallerIdentity("Devin", os.getpid(), self.me.start, "proj"))
        self.rt.browser.close_agent_tabs(client.short_id)
        cat = [p for m, p in bridge.calls if m == "closeAgentTabs"]
        self.assertEqual([c["tabId"] for c in cat[0]["ledgerClaims"]], [38], "only the caller's own ledger rows are offered")

    def test_bridge_status_reports_agent_tab_summary(self) -> None:
        bridge = self._install_bridge([])
        bridge.get_status = lambda: {  # type: ignore[attr-defined]
            "connected": True, "port": 1, "preferredPort": 1, "wsUrl": "ws://x", "clientCount": 1, "client": {}
        }
        TabLedger().record(42, owner=f"codex:{_dead_pid()}:1:p", url="https://a.example.com", keep_open=True, now=time.time())
        st = json.loads(self.rt.browser.execute_batch({"bridgeStatus": True, "format": "json"}))
        self.assertEqual(st["agentTabs"], {"tracked": 1, "keep": 1, "deadOwner": 1})
        self.assertIn("# agent-tabs tracked=1 keep=1 deadOwner=1", self.rt.browser.execute_batch({"bridgeStatus": True}))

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

    def test_agy_cua_style_wrapper_notifies_session_end_on_eof_sigterm_and_sigint(self) -> None:
        """`agy-cua mcp` wraps `fmu.cli.execute_traced` and calls `fmu.cli.main`; the exit hook must still fire."""
        tmp = tempfile.mkdtemp(prefix="fmu-agy-", dir="/tmp")
        sock_path = os.path.join(tmp, "rt.sock")
        wrapper = Path(tmp) / "agy-cua"
        wrapper.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "from pathlib import Path\n"
            "import fmu.cli as _fmu_cli\n"
            "_orig = _fmu_cli.execute_traced\n"
            "_fmu_cli.execute_traced = lambda req, runner: _orig(req, runner)\n"
            "_fmu_cli.main(Path(__file__).resolve())\n"
        )
        received: list[bytes] = []
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(8)
        srv.settimeout(0.2)
        stop = threading.Event()

        def _serve() -> None:
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                with conn:
                    received.append(conn.recv(4096))
                    conn.sendall(b"# fmu session end recorded")

        server = threading.Thread(target=_serve, daemon=True)
        server.start()
        env = {**os.environ, "FMU_RUNTIME_SOCK": sock_path, "FMU_NO_UPDATE_CHECK": "1"}
        try:
            for trigger, rc in (("eof", 0), (signal.SIGTERM, 128 + 15), (signal.SIGINT, 128 + 2)):
                before = len(received)
                proc = subprocess.Popen([sys.executable, str(wrapper), "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        text=True, env=env)
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write('{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n')
                proc.stdin.flush()
                self.assertIn('"id": 1', proc.stdout.readline(), "the MCP loop (and its signal handlers) is running")
                if trigger == "eof":
                    proc.stdin.close()
                else:
                    proc.send_signal(trigger)
                self.assertEqual(proc.wait(timeout=20), rc, trigger)
                proc.stdout.close()
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.close()
                deadline = time.time() + 5
                while time.time() < deadline and len(received) == before:
                    time.sleep(0.02)
                self.assertEqual(received[before:], [b'{"sessionEnd": true}\n'], trigger)
        finally:
            stop.set()
            server.join(timeout=2)
            srv.close()
            Path(sock_path).unlink(missing_ok=True)
            wrapper.unlink(missing_ok=True)
            os.rmdir(tmp)

    def test_notify_session_end_never_spawns_a_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sock = str(Path(tmp) / "missing.sock")
            cli.notify_session_end(sock)
            self.assertFalse(Path(sock).exists())


_CHROME_FIXTURE = """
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
  discarded: [],
  listeners: { onCreated: [], onUpdated: [], onActivated: [], onRemoved: [], onReplaced: [] }
};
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
    discard: async id => {
      const index = state.tabs.findIndex(t => t.id === id);
      const newId = id + 3;
      if (index < 0 || state.tabs.some(t => t.id === newId)) throw Error("bad discard fixture id");
      const tab = state.tabs[index] = { ...state.tabs[index], id: newId, discarded: true, status: "unloaded" };
      state.discarded.push(id);
      for (const fn of state.listeners.onReplaced) fn(newId, id);
      return tab;
    },
    onReplaced: { addListener: fn => state.listeners.onReplaced.push(fn) },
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


_EXT_PREAMBLE = _CHROME_FIXTURE + """
globalThis.WebSocket = class {
  constructor() { this.readyState = 1; }
  send(msg) { state.bridgeEvents.push(JSON.parse(msg)); }
  close() {}
};
globalThis.WebSocket.OPEN = 1;
globalThis.WebSocket.CONNECTING = 0;
"""


class ExtensionCleanupTests(unittest.TestCase):
    def _run(self, body: str) -> dict[str, Any]:
        proc = run_bg_node(_EXT_PREAMBLE, body, timeout=20.0)
        self.assertEqual(proc.returncode, 0, f"Node harness failed:\n{proc.stderr}\n{proc.stdout}")
        line = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT:")][-1]
        return json.loads(line.split("RESULT:", 1)[1])

    def test_discard_replacement_and_memory_saver_migrate_only_claimed_tabs(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:32:77:test";
for (const id of [20,30,40,50]) {
  state.tabs.push({...state.tabs[1],id,groupId:id===50 ? -1 : 9});
}
await claimTab(20,owner,true);
sessionTabs.set("work",20);
recycledAliases.set(20,new Set(["work"]));
agentTabUrls.set(20,{url:"https://agent.example.com/"});
agentTabClaims.get(20).lastUsedAt = Date.now() - 1800000;
const parked = await sweepAgentTabs({mode:"park"});
const carried = [sessionTabs.get("work"),recycledAliases.get(23)?.has("work"),agentTabUrls.has(23),
  lastClaimTouchSavedAt.has(23),state.storage[AGENT_TAB_CLAIMS_KEY][23]?.owner];
await claimTab(30,owner,true);
for (const id of [30,40,50]) await chrome.tabs.discard(id);
await new Promise(setImmediate);
const check = await sweepAgentTabs({dryRun:true,mode:"off"});
const reaped = await reapAgentTabs({tabs:[{tabId:23,owner},{tabId:43,owner}]});
const {result:closed} = await handleCloseAgentTabs(1,{force:true});
return {parked:parked.parkedTabIds,carried,
  opened:check.tabs.filter(t=>t.opened).map(t=>t.tabId),
  reaped:reaped.reapedTabs.map(t=>t.tabId),closed:closed.tabIds,
  remaining:state.tabs.map(t=>t.id),events:state.bridgeEvents.filter(e=>e.type==="tabReplaced")};
""")
        self.assertEqual(result["parked"], [23])
        self.assertEqual(result["carried"], [23, True, True, True, "codex:32:77:test"])
        self.assertEqual(result["opened"], [23, 33])
        self.assertEqual((result["reaped"], result["closed"]), ([23], [33]))
        self.assertEqual(result["remaining"], [1, 2, 3, 4, 5, 6, 43, 53])
        self.assertEqual(result["events"], [{"type": "tabReplaced", "oldTabId": i, "newTabId": i + 3} for i in (20, 30)])

    def test_discard_result_without_event_and_regroup_during_replacement(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
state.tabs.push({...state.tabs[1],id:20});
await claimTab(20,"owner",true);
const handlers = state.listeners.onReplaced.splice(0);
const parked = await sweepAgentTabs({mode:"park",nowMs:Date.now()+4000000});
const t = await chrome.tabs.get(23);
let finish;
chrome.tabGroups.get = () => new Promise(r => { finish = r; });
for(const fn of state.listeners.onUpdated) fn(23, {groupId:8}, t);
await new Promise(setImmediate);
state.listeners.onReplaced = handlers;
await chrome.tabs.discard(23);
await new Promise(setImmediate);
const pending = pendingGroupChecks.has(26);
finish({title:"Personal"});
await new Promise(setImmediate);
const check = await sweepAgentTabs({mode:"safe-reap",nowMs:Date.now()+8000000});
return {parked:parked.parkedTabIds, pending, settled:!pendingGroupChecks.has(26),
        reason:check.tabs.find(t=>t.tabId===26).reason, removed:state.removedIds};
""")
        self.assertEqual(result, {"parked": [23], "pending": True, "settled": True, "reason": "user-touched", "removed": []})

    def test_orphan_and_sweep_protect_sensitive_tabs_and_report_reasons(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:42:77:dead", base = state.tabs[1];
state.tabs = [];
const options = [{url:"https://example.com/login"},{url:"https://example.com/payment"},{title:"Sign in"},
  {},{},{},{pinned:true},{},{},{},{active:true},{audible:true},{},
  {url:"about:blank",pendingUrl:"https://example.com/login"},{url:"about:blank",title:"Sign in"},{},{}];
for (const [index,opts] of options.entries()) {
  const id = index+10;
  state.tabs.push({...base,id,...opts});
  if (id!==19) await claimTab(id,owner,true,"",{keep:id===17,userTouched:id===18,ephemeral:id===13});
}
let active = 0, peak = 0;
chrome.scripting.executeScript = async ({target:{tabId}}) => {
  peak=Math.max(peak,++active);
  if(tabId===15) return new Promise(r=>setTimeout(()=>r([{result:{safe:true}}]),1000));
  await new Promise(r=>setTimeout(r,15));
  active--;
  if(tabId===26) (await chrome.tabs.get(tabId)).pinned = true;
  const reason = ({13:"dirty-input",14:"beforeunload"})[tabId];
  return [{result:{safe:!reason,reason}}];
};
const sweep = await sweepAgentTabs({mode:"safe-reap",nowMs:Date.now()+4000000,dryRun:true,keepTabIds:[25]});
(await chrome.tabs.get(26)).pinned = false;
const reap = await reapAgentTabs({keepTabIds:[25],tabs:state.tabs.map(t=>({tabId:t.id,owner,releaseKeep:true}))});
return {peak,sweep:sweep.skipped,reap:reap.skipped,counts:reap.skippedCounts,removed:state.removedIds};
""")
        reasons = {10: "auth-or-payment-url", 11: "auth-or-payment-url", 12: "auth-or-payment-title",
                   13: "dirty-input", 14: "beforeunload", 15: "probe-failed", 16: "pinned", 17: "keep",
                   18: "user-touched", 19: "not-fmu-opened", 20: "active-tab", 21: "audible",
                   23: "auth-or-payment-url", 24: "auth-or-payment-title", 25: "keep", 26: "pinned"}
        self.assertEqual({t["tabId"]: t["reason"] for t in result["reap"]}, reasons)
        self.assertEqual({t["tabId"]: t["reason"] for t in result["sweep"]}, {**reasons, 19: "user-opened"})
        self.assertEqual(result["removed"], [22])
        self.assertEqual(result["counts"]["auth-or-payment-url"], 3)
        self.assertTrue(2 <= result["peak"] <= 6)

    def test_delayed_force_batch_preserves_pins_personal_tabs_and_explicit_keep(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const base = state.tabs[1], owner = "owner";
state.tabs=[];
let active=0, peak=0, attached=0;
chrome.debugger.attach=async()=>{attached++};
chrome.tabs.remove=async id=>{
  peak=Math.max(peak,++active);
  await new Promise(r=>setTimeout(r,45));
  removeTab(id);
  active--;
};
for (let id=10;id<40;id++) {
  state.tabs.push({...base,id,discarded:id%2===0,pinned:id===35,groupId:id===37?-1:id===38?8:9});
  if(id<37) await claimTab(id,owner,true);
}
state.groups.push({id:8,title:"Personal"});
const start=Date.now();
const {result} = await handleCloseAgentTabs(1,{force:true,keepTabIds:[36]});
const elapsed=Date.now()-start, remaining=state.tabs.map(t=>t.id);
const {result:normal} = await handleCloseAgentTabs(2,{});
const {result:opted} = await handleCloseAgentTabs(3,{force:true,includePinned:true});
return {elapsed,attached,peak,remaining,skipped:result.skipped,counts:result.skippedCounts,
        normal:normal.skippedCounts,closed:result.closedCount,opted:opted.tabIds};
""")
        self.assertEqual(result["remaining"], [35, 36, 37, 38, 39])
        self.assertEqual(result["closed"], 25)
        self.assertEqual(result["attached"], 0)
        self.assertTrue(2 <= result["peak"] <= 6)
        self.assertLess(result["elapsed"], 1000)
        self.assertEqual(result["counts"], {"pinned": 1, "keep": 1, "unowned": 3})
        self.assertEqual({t["tabId"]: t["reason"] for t in result["skipped"]},
                         {35: "pinned", 36: "keep", 37: "unowned", 38: "unowned", 39: "unowned"})
        self.assertEqual(result["normal"]["pinned"], 1)
        self.assertEqual(result["opted"], [35])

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

    def test_handoff_activation_expires_but_later_human_takeover_wins(self) -> None:
        res = self._run("""
const owner = "codex:4242:77:proj";
const activate = async tabId => {
  for (const fn of state.listeners.onActivated) fn({tabId, windowId: 90});
  await new Promise(r => setTimeout(r, 5));
};
for (const tid of [2, 3, 6]) {
  await claimTab(tid, owner, true, "codex1", {keep: true, keepReason: "captcha_handoff:test"});
  await activate(tid);
}
const before = (await sweepAgentTabs({dryRun:true})).tabs.find(t => t.tabId === 2);
const tabs = [2, 3, 6].map(tabId => ({tabId, owner, releaseTouchAt:agentTabClaims.get(tabId).userTouchedAt}));
const held = await reapAgentTabs({tabs, dryRun:true});
for (const {tabId} of tabs) agentTabClaims.get(tabId).keepExpiresAt = Date.now() - 1;
await sweepAgentTabs({mode:"off"});
const unverified = await reapAgentTabs({tabs:[{tabId:2,owner,releaseKeep:true}],dryRun:true});
await activate(3);
for (const fn of state.listeners.onUpdated) fn(6,{pinned:true},{});
const after = await reapAgentTabs({tabs});
console.log("RESULT:" + JSON.stringify({before, held, unverified, after, removed:state.removedIds}));
process.exit(0);
""")
        self.assertEqual(res["before"]["touchKind"], "captcha-handoff")
        self.assertGreater(res["before"]["userTouchedAt"], 0)
        self.assertEqual(res["held"]["reapedTabs"], [])
        self.assertEqual(res["unverified"]["reapedTabs"], [])
        self.assertEqual(res["removed"], [2])
        self.assertEqual([r["tabId"] for r in res["after"]["skipped"]], [3, 6])

    def test_touch_events_survive_claim_loss_and_unmute_does_not_grant_ownership(self) -> None:
        res = self._run("""
let now = 1000000;
Date.now = () => now;
const owner = "codex:41:77:p";
await claimTab(2, owner, true, "", {keep:true, keepReason:"captcha_handoff:test", keepTtlSec:60});
const activate = async () => {
  for (const fn of state.listeners.onActivated) fn({tabId:2, windowId:90});
  await new Promise(setImmediate);
};
await activate();
now = 1176000;
await activate();
for (const fn of state.listeners.onUpdated) {
  fn(3, {groupId:-1}, state.tabs.find(t => t.id === 3));
  fn(5, {mutedInfo:{muted:false, reason:"user"}}, state.tabs.find(t => t.id === 5));
}
await new Promise(setImmediate);
await restoreTabClaims({claims:[{tabId:3, owner, windowId:90, urlOrigin:"https://agent.example.com"}]});
await reapAgentTabs({tabs:[{tabId:3, owner}, {tabId:5}]});
console.log("RESULT:" + JSON.stringify({
  touches: state.bridgeEvents.filter(e => e.type === "tabUserTouched").map(e => [e.tabId,e.touchKind,e.userTouchedAt]),
  opened: Boolean(agentTabClaims.get(5)?.opened), removed: state.removedIds
}));
process.exit(0);
""")
        self.assertEqual(res["removed"], [])
        self.assertFalse(res["opened"])
        self.assertIn([2, "captcha-handoff", 1000000], res["touches"])
        self.assertIn([2, "human", 1176000], res["touches"])
        self.assertIn([3, "human", 1176000], res["touches"])

    def test_restore_and_reap_preserve_newer_activity(self) -> None:
        res = self._run("""
Date.now = () => 3000000;
const rec = {tabId:2, owner:"codex:52:77:p", windowId:90, urlOrigin:"https://agent.example.com", lastUsedAt:1000000};
await bindSessionTab("s", 2, rec.owner);
await restoreTabClaims({claims:[rec]});
const last = agentTabClaims.get(2).lastUsedAt;
await sweepAgentTabs({nowMs:3001000});
await reapAgentTabs({tabs:[rec]});
console.log("RESULT:" + JSON.stringify({last, removed:state.removedIds}));
process.exit(0);
""")
        self.assertEqual(res["last"], 3000000)
        self.assertEqual(res["removed"], [])

    def test_stale_restore_cannot_claim_a_new_tab_with_the_removed_id(self) -> None:
        res = self._run("""
const rec = {tabId:2, owner:"codex:41:77:p", windowId:90, urlOrigin:"https://agent.example.com"};
await claimTab(2, rec.owner, true);
const replacement = {...state.tabs.find(t => t.id === 2), openerTabId:1, url:rec.urlOrigin+"/human"};
await chrome.tabs.remove(2);
await new Promise(setImmediate);
state.tabs.push(replacement);
for (const fn of state.listeners.onCreated) fn(replacement);
const {restored} = await restoreTabClaims({claims:[rec]});
await reapAgentTabs({tabs:[rec]});
console.log("RESULT:" + JSON.stringify({restored, removed:state.removedIds}));
process.exit(0);
""")
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [2], "only the original tab was removed")

    def test_observed_birth_blocks_older_proof_even_without_removal_or_opener(self) -> None:
        res = self._run("""
const owner = "codex:41:77:p";
const urlOrigin = "https://news.example";
await bindSessionTab("s", 3, owner);
for (const fn of state.listeners.onActivated) fn({tabId:3, windowId:90});
await new Promise(setImmediate);
const ids = [7, 8, 9];
for (const id of ids) {
  const tab = {id, windowId:90, groupId:-1, url:urlOrigin+"/human", ...(id===7 ? {openerTabId:3} : {})};
  state.tabs.push(tab);
  for (const fn of state.listeners.onCreated) fn(tab);
}
await new Promise(setImmediate);
await claimTab(9, owner, true, "codex1");
const tabs = ids.map(tabId => ({tabId, owner, urlOrigin, windowId:90, createdAt:1000000}));
const {restored} = await restoreTabClaims({claims:tabs});
await reapAgentTabs({tabs});
await reapAgentTabs({tabs});
console.log("RESULT:" + JSON.stringify({restored, removed:state.removedIds,
  born:state.bridgeEvents.filter(e => e.type === "tabCreated").map(e => e.tabId)}));
process.exit(0);
""")
        self.assertEqual(res["restored"], [])
        self.assertEqual(res["removed"], [9])
        self.assertEqual(res["born"], [7, 8, 9])

    def test_new_identity_supersedes_cached_claim_and_legacy_unmute(self) -> None:
        res = self._run("""
const owner = "codex:41:77:p";
Date.now = () => 1000000;
await claimTab(2, owner, true);
await claimTab(3, owner, true, "", {userTouched:true});
agentTabClaims.set(5, normalizeClaimRecord({opened:true, owner:"", agent:"", allowAudio:true}));
for (const fn of state.listeners.onActivated) fn({tabId:6, windowId:90});
await new Promise(setImmediate);
Date.now = () => 1179000;
for (const id of [2,3,6]) {
  for (const fn of state.listeners.onCreated) fn(state.tabs.find(t => t.id === id));
}
await new Promise(setImmediate);
await claimTab(3, owner, true);
await claimTab(6, "", true, "", {allowAudio:true});
agentTabClaims.set(6, normalizeClaimRecord(agentTabClaims.get(6)));
const fresh = {...agentTabClaims.get(3)};
await reapAgentTabs({tabs:[{tabId:2,owner},{tabId:3,owner}]});
await sweepAgentTabs({mode:"safe-reap", nowMs:3000000});
console.log("RESULT:" + JSON.stringify({fresh, removed:state.removedIds}));
process.exit(0);
""")
        self.assertEqual(res["removed"], [3, 6])
        self.assertEqual(res["fresh"]["createdAt"], 1179000)
        self.assertFalse(res["fresh"]["userTouched"])

    def test_user_activation_during_dom_check_stops_both_reapers(self) -> None:
        res = self._run("""
const owner = "codex:41:77:p";
Date.now = () => 1000000;
for (const id of [2,3]) await claimTab(id, owner, true);
chrome.scripting.executeScript = async ({target}) => {
  for (const fn of state.listeners.onActivated) fn({tabId:target.tabId, windowId:90});
  await new Promise(setImmediate);
  return [{result:{safe:true, reason:"clean"}}];
};
await reapAgentTabs({tabs:[{tabId:2,owner}]});
await sweepAgentTabs({mode:"safe-reap", policy:{reapIdleSec:1800}, nowMs:3000000});
console.log("RESULT:" + JSON.stringify({touched:[2,3].map(id => agentTabClaims.get(id)?.userTouched), removed:state.removedIds}));
process.exit(0);
""")
        self.assertEqual(res["touched"], [True, True])
        self.assertEqual(res["removed"], [])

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

    def test_keep_ttl_sets_expiry_and_sweep_releases_expired_keep(self) -> None:
        res = self._run("""
(async () => {
  const owner = "codex:4242:77:proj";
  await claimTab(2, owner, true, "codex1");
  await claimTab(3, owner, true, "codex1");
  await claimTab(4, owner, true, "codex1");
  await handleRpc({ id: 1, method: "setCleanupPolicy", params: { policy: { keepTtlSec: 120 } } });
  const t0 = Date.now();
  const explicit = await handleRpc({ id: 2, method: "setTabKeep", params: { tabId: 2, keep: true, reason: "captcha_handoff:turnstile", keepTtlSec: 60 } });
  const fromPolicy = await handleRpc({ id: 3, method: "setTabKeep", params: { tabId: 3, keep: true, reason: "captcha_handoff:recaptcha" } });
  const handoff = await handleRpc({ id: 4, method: "setTabKeep", params: { tabId: 4, keep: true, reason: "handoff" } });
  const protectedBefore = await getProtectedCloseReason(3, state.tabs.find(t => t.id === 3), agentTabClaims.get(3));
  agentTabClaims.get(3).keepExpiresAt = Date.now() - 1;
  const dry = await sweepAgentTabs({ dryRun: true, mode: "off" });
  const keptAfterDry = agentTabClaims.get(3).keep;
  const sweep = await sweepAgentTabs({ mode: "off" });
  const rows = Object.fromEntries(sweep.tabs.map(t => [t.tabId, t]));
  console.log("RESULT:" + JSON.stringify({
    t0, explicit: explicit.result, fromPolicy: fromPolicy.result, handoff: handoff.result, protectedBefore,
    dryRow3: Object.fromEntries(dry.tabs.map(t => [t.tabId, t]))[3], keptAfterDry,
    c3: agentTabClaims.get(3), row2: rows[2], row3: rows[3], row4: rows[4]
  }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        t0 = res["t0"]
        self.assertAlmostEqual(res["explicit"]["keepExpiresAt"] - t0, 60_000, delta=2_000)
        self.assertAlmostEqual(res["fromPolicy"]["keepExpiresAt"] - t0, 120_000, delta=2_000, msg="captcha keeps fall back to keepTtlSec")
        self.assertEqual(res["handoff"]["keepExpiresAt"], 0, "explicit handoff keeps have no TTL by default")
        self.assertEqual(res["protectedBefore"], "keep:captcha_handoff:recaptcha")
        self.assertFalse(res["dryRow3"]["keep"], "an expired keep no longer protects, even in a dry run")
        self.assertTrue(res["keptAfterDry"], "dry runs never mutate claims")
        self.assertEqual((res["c3"]["keep"], res["c3"]["keepReason"], res["c3"]["keepExpiresAt"]), (False, "", 0))
        self.assertEqual(res["row3"]["bucket"], "B")
        self.assertTrue(res["row2"]["keep"])
        self.assertGreater(res["row2"]["keepExpiresAt"], 0)
        self.assertTrue(res["row4"]["keep"])
        self.assertEqual(res["row4"]["keepExpiresAt"], 0)

    def test_reap_releases_only_expired_keep_and_spares_protected_and_human_tabs(self) -> None:
        res = self._run("""
(async () => {
  const owner = "codex:4242:77:proj";
  await claimTab(2, owner, true, "codex1", { keep: true, keepReason: "captcha_handoff:cloudflare_challenge" });
  await claimTab(3, owner, true, "codex1", { keep: true, keepReason: "handoff" });
  await claimTab(4, owner, true, "codex1", { keep: true, keepReason: "handoff" });
  await claimTab(6, "", true, "codex1", { keep: true, keepReason: "handoff" });
  agentTabClaims.get(2).keepExpiresAt = Date.now() - 1;
  state.tabs.push({ id: 7, windowId: 90, groupId: 9, active: true, pinned: false, audible: false, discarded: false, title: "Active", url: "https://agent.example.com/active", status: "complete" });
  await claimTab(7, owner, true, "codex1", { keep: true, keepReason: "handoff" });
  state.tabs.push({ id: 8, windowId: 90, groupId: 9, active: false, pinned: false, audible: false, discarded: false, title: "Other owner", url: "https://agent.example.com/o", status: "complete" });
  await claimTab(8, "codex:1:1:other", true, "codex9", { keep: true, keepReason: "handoff" });
  const rec = (tabId, extra = {}) => ({ tabId, owner, urlOrigin: claimUrlOrigin(state.tabs.find(t => t.id === tabId).url), ...extra });
  const dry = await handleRpc({ id: 1, method: "reapAgentTabs", params: { reason: "orphan-owner", dryRun: true, tabs: [rec(3, { releaseKeep: true })] } });
  const keepAfterDry = agentTabClaims.get(3).keep;
  const real = await handleRpc({ id: 2, method: "reapAgentTabs", params: { reason: "orphan-owner", tabs: [
    rec(2), rec(3, { releaseKeep: true }), rec(4, { releaseKeep: true }), rec(5, { releaseKeep: true }),
    rec(6, { releaseKeep: true }), rec(7, { releaseKeep: true }), rec(8, { releaseKeep: true }),
    { ...rec(3), tabId: 1, releaseKeep: true }
  ] } });
  const noOwner = await handleRpc({ id: 3, method: "reapAgentTabs", params: { reason: "orphan-owner", tabs: [{ tabId: 8, releaseKeep: true, urlOrigin: "https://agent.example.com" }] } });
  console.log("RESULT:" + JSON.stringify({ dry: dry.result, keepAfterDry, real: real.result, noOwner: noOwner.result,
    removed: state.removedIds, c4keep: agentTabClaims.get(4).keep, c7keep: agentTabClaims.get(7).keep, c8keep: agentTabClaims.get(8).keep }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        self.assertEqual(res["dry"]["skipped"], [{"tabId": 3, "reason": "keep:handoff"}])
        self.assertTrue(res["keepAfterDry"])
        self.assertEqual(res["removed"], [2], "only the expired keep can be released")
        skipped = {s["tabId"]: s["reason"] for s in res["real"]["skipped"]}
        for tid in (3, 4, 6):
            self.assertEqual(skipped[tid], "keep:handoff")
        self.assertEqual(skipped[5], "not-fmu-opened", "human tab dragged into the agent group")
        self.assertEqual(skipped[1], "not-fmu-opened", "human tab")
        self.assertEqual(skipped[7], "active-tab")
        self.assertEqual(skipped[8], "owner-changed")
        self.assertEqual(res["real"]["keepReleased"], [2])
        self.assertTrue(res["c4keep"])
        self.assertTrue(res["c7keep"], "active tabs are skipped before their keep is touched")
        self.assertEqual({s["tabId"]: s["reason"] for s in res["noOwner"]["skipped"]}, {8: "keep:handoff"},
                         "releaseKeep without the dead owner's identity is ignored")
        self.assertTrue(res["c8keep"])

    def test_explicit_close_and_bind_require_claim_or_ledger_proof(self) -> None:
        res = self._run("""
(async () => {
  const owner = "codex:4242:77:proj";
  await claimTab(2, owner, true, "codex1");
  const closeHuman = await handleRpc({ id: 1, method: "closeTab", params: { tabId: 5 } });
  await bindSessionTab("codex1:t9", 5, owner, 9, "codex1");
  const c5 = { ...agentTabClaims.get(5) };
  const closeBound = await handleRpc({ id: 2, method: "closeTab", params: { tabId: 5 } });
  const closeAll = await handleRpc({ id: 3, method: "closeAgentTabs", params: {} });
  const closeScoped = await handleRpc({ id: 4, method: "closeAgentTabs", params: { owner, groupTitle: "Codex · proj" } });
  const fakeProof = await handleRpc({ id: 5, method: "closeTab", params: { tabId: 5, ledgerClaims: [
    { tabId: 5, windowId: 90, urlOrigin: "https://agent.example.com", owner } ] } });
  await bindSessionTab("codex1:t6", 6, owner, -1, "codex1");
  const c6Bound = { ...agentTabClaims.get(6) };
  const foreign = await restoreTabClaims({ claims: [{ tabId: 6, windowId: 90, urlOrigin: "https://agent.example.com", owner: "codex:1:1:other" }] });
  const proofClose = await handleRpc({ id: 6, method: "closeTab", params: { tabId: 6, ledgerClaims: [
    { tabId: 6, windowId: 90, urlOrigin: "https://agent.example.com", owner, agent: "codex1" } ] } });
  console.log("RESULT:" + JSON.stringify({ closeHuman: closeHuman.result, c5, closeBound: closeBound.result,
    closeAll: closeAll.result, closeScoped: closeScoped.result, fakeProof: fakeProof.result, c6Bound, foreign,
    proofClose: proofClose.result, removed: state.removedIds, remaining: state.tabs.map(t => t.id) }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        self.assertFalse(res["closeHuman"]["closed"])
        self.assertTrue(res["closeHuman"]["keptUserTab"])
        self.assertFalse(res["closeHuman"]["ungrouped"], "an unclaimed tab is not even regrouped")
        self.assertFalse(res["c5"]["opened"], "binding a tab in an agent group never grants opened")
        self.assertEqual(res["c5"]["owner"], "codex:4242:77:proj")
        self.assertFalse(res["closeBound"]["closed"])
        self.assertEqual(res["closeAll"]["tabIds"], [2])
        self.assertEqual(res["closeScoped"]["tabIds"], [])
        self.assertFalse(res["fakeProof"]["closed"], "ledger proof with a different origin is refused")
        self.assertFalse(res["c6Bound"]["opened"])
        self.assertEqual(res["foreign"]["skipped"], [{"tabId": 6, "reason": "already-claimed"}])
        self.assertTrue(res["proofClose"]["closed"], "same-owner ledger proof upgrades the attach claim")
        self.assertEqual(sorted(res["removed"]), [2, 6])
        self.assertIn(5, res["remaining"])

    def test_retire_owner_respects_activity_cutoff(self) -> None:
        res = self._run("""
(async () => {
  const owner = "codex:4242:77:proj";
  await claimTab(2, owner, true, "codex1");
  await claimTab(3, owner, true, "codex1");
  agentTabClaims.get(2).lastUsedAt = 1000;
  agentTabClaims.get(3).lastUsedAt = 5000;
  const r = await handleRpc({ id: 1, method: "retireOwner", params: { owner, titles: [], before: 2000 } });
  console.log("RESULT:" + JSON.stringify({ r: r.result, c2: agentTabClaims.get(2), c3: agentTabClaims.get(3) }));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
""")
        self.assertEqual(res["c2"]["owner"], "", "untouched since the idle cutoff: ownerless, left to the idle TTL")
        self.assertTrue(res["c2"]["opened"])
        self.assertEqual(res["c3"]["owner"], "codex:4242:77:proj", "claims the returning session used are kept")

    def test_recycle_checks_user_move_before_navigation_and_before_binding(self) -> None:
        for when in ("unchanged", "before", "during", "after", "lost"):
            with self.subTest(when=when):
                row = run_bg_json(_EXT_PREAMBLE + "const when=" + json.dumps(when) + ";", """
const t = state.tabs[1], owner = "fixture", calls = [];
t.url = "about:blank";
await claimTab(2, owner, true);
await bindSessionTab("old", 2, owner);
chrome.storage.session.set = async o => Object.assign(state.storage, structuredClone(o));
let complete;
const pending = new Promise(r => { complete = r; });
const get = chrome.tabGroups.get;
chrome.tabGroups.get = id => id === 8 ? pending : get(id);
function move() {
  t.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(2, {groupId:8}, t);
}
chrome.debugger.attach = async ({tabId}) => {
  if (tabId === 2 && when === "during") move();
};
chrome.debugger.detach = async ({tabId}) => calls.push("detach " + tabId);
chrome.tabs.update = async (id, opts) => {
  calls.push("navigate " + id);
  Object.assign(t, opts);
  if (when === "lost") throw Error("lost reply");
  if (when === "after") move();
  return {...t};
};
chrome.tabs.create = async opts => {
  calls.push("create");
  const tab = {...t, ...opts, id:7, groupId:-1};
  state.tabs.push(tab);
  return tab;
};
chrome.tabs.group = async ({tabIds:[id]}) => {
  calls.push("group " + id);
  (await chrome.tabs.get(id)).groupId = 9;
  return 9;
};
if (when === "before") move();
const reply = await handleRpc({id:1, method:"createBrowserTab", params:{
  owner, sessionId:"next", sessionName:"Codex · proj", windowId:90,
  url:"https://fixture.invalid/next", skipPreview:true
}});
complete({title:"Personal"});
await new Promise(setImmediate);
return {calls, bindings:Object.fromEntries(sessionTabs), group:t.groupId, url:t.url,
  error:reply.error || "", saved:state.storage[AGENT_TAB_CLAIMS_KEY][2].userTouched};
""")
                if when == "unchanged":
                    self.assertEqual(row["calls"], ["navigate 2", "group 2"])
                    self.assertEqual(row["bindings"]["next"], 2)
                    continue
                if when in ("after", "lost"):
                    self.assertIn("interrupted", row["error"])
                    self.assertEqual(row["calls"], ["navigate 2", "detach 2"])
                    self.assertEqual(row["bindings"], {"old": 2})
                else:
                    prefix = ["detach 2"] if when == "during" else []
                    self.assertEqual(row["calls"], prefix + ["create", "group 7"])
                    self.assertEqual(row["bindings"], {"old": 2, "next": 7})
                    self.assertEqual(row["url"], "about:blank")
                if when != "lost":
                    self.assertEqual(row["group"], 8)
                    self.assertTrue(row["saved"])

    def _recycle_handoff(self, when: str, fused: bool = False) -> dict[str, Any]:
        return run_bg_json(_EXT_PREAMBLE + "const [when,fused]=" + json.dumps([when, fused]) + ";", """
state.tabs = state.tabs.slice(0, 3);
state.groups.push({id:8, title:"Personal", windowId:90});
const tab = state.tabs[1], owner = "fixture", calls = [];
tab.url = "about:blank";
await claimTab(2, owner, true);
await bindSessionTab("prior", 2, owner);
if (when === "attached") attachedDebuggers.add(2);
let complete;
const lookup = new Promise(r => { complete = r; });
const get = chrome.tabGroups.get;
chrome.tabGroups.get = id => id === 8 && when.endsWith("pending") ? lookup : get(id);
async function move() {
  tab.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(2, {groupId:8}, tab);
  await new Promise(setImmediate);
}
chrome.tabs.update = async (id, opts) => {
  if (opts.muted !== undefined) {
    calls.push("mute " + id);
    return {mutedInfo:{muted:opts.muted}};
  }
  calls.push("navigate " + id);
  return Object.assign(await chrome.tabs.get(id), opts);
};
chrome.tabs.group = async ({tabIds:[id]}) => {
  calls.push("group " + id);
  (await chrome.tabs.get(id)).groupId = 9;
  return 9;
};
chrome.tabs.query = async opts => {
  if (opts.active && ["active", "pending", "split-resume-pending"].includes(when)) await move();
  return state.tabs.slice();
};
chrome.debugger.detach = async ({tabId}) => calls.push("detach " + tabId);
chrome.debugger.sendCommand = async ({tabId}, method, params) => {
  const expr = params?.expression || "";
  if (expr === "init" && ["inject", "split-resume-inject"].includes(when)) await move();
  if (expr.startsWith("window.__fmu.executeBatch(")) {
    calls.push("write " + tabId);
    return {result:{value:{ok:true,evalOutputs:["17"]}}};
  }
  return {result:{value:true}};
};
const base = {owner, sessionId:"next", sessionName:"Codex · proj", windowId:90, skipPreview:true};
const params = {...base, url:"https://fixture.invalid/next", deferRecycleBinding:true};
if (fused) Object.assign(params, {runtimeJs:"init", batchReq:{steps:[{op:"eval",js:"17"}]}});
const reply = await handleRpc({id:1, method:"createBrowserTab", params});
const before = Object.fromEntries(sessionTabs);
const finish = accepted => handleRpc({id:2, method:"finishTabRecycle",
  params:{tabId:2, token:reply.result?.recycleToken, accepted}});
if (when === "newer") await bindSessionTab("next", 3, owner);
if (when === "rebound") await bindSessionTab("next", 2, owner);
if (!fused && ["reject","attached","late"].includes(when)) await move();
const ack = await finish(!["reject","attached","rebound"].includes(when));
if (when.startsWith("option-")) {
  const method = when === "option-keep" ? "setTabKeep" : "setTabMuted";
  const pending = handleRpc({id:3, method, params:{
    tabId:2, recycleGuard:reply.result.recycleGuard, muted:false, keep:true
  }});
  // Keep awaits the claim load. Unmute already submitted the browser update
  // but must not reset the user's preferences when its reply arrives.
  await move();
  const result = await pending;
  const claim = agentTabClaims.get(2);
  return {calls, error:result.error || "", keep:claim.keep, allowAudio:claim.allowAudio,
    saved:state.storage[AGENT_TAB_CLAIMS_KEY][2].userTouched};
}
if (when.startsWith("split-")) {
  const resolved = when.startsWith("split-resume")
    ? await handleRpc({id:3, method:"createBrowserTab", params:{...base, reattach:true}})
    : reply;
  if (when === "split-finish" || when === "split-resume") await move();
  const batch = await handleRpc({id:4, method:"executeBatch", params:{
    tabId:2, runtimeJs:"init", recycleGuard:resolved.result.recycleGuard, steps:[{op:"eval",js:"17"}]
  }});
  complete(state.groups[1]);
  await new Promise(setImmediate);
  return {calls, error:batch.error || "", group:tab.groupId, final:Object.fromEntries(sessionTabs),
    saved:state.storage[AGENT_TAB_CLAIMS_KEY][2].userTouched};
}
// A successful finish may never reach the client. Only the extension knows
// this alias, so the next implicit request cannot prove the handoff.
if (when === "lost-newer") await bindSessionTab("next", 3, owner);
if (when === "lost-rebound") await bindSessionTab("next", 2, owner);
if (when.startsWith("lost")) await move();
await finish(false);
if (when !== "lost-pending") complete(state.groups[1]);
await new Promise(setImmediate);
const bindings = Object.fromEntries(sessionTabs);
let follow;
if (!fused) {
  tab.url = "https://fixture.invalid/manual";
  follow = (await handleRpc({id:3, method:"createBrowserTab", params:{...base, reattach:true}})).result.tabId;
}
complete(state.groups[1]);
await new Promise(setImmediate);
return {before, bindings, calls, follow, bound:ack.result?.bound, error:reply.error || "",
  group:tab.groupId, saved:state.storage[AGENT_TAB_CLAIMS_KEY][2].userTouched,
  final:Object.fromEntries(sessionTabs)};
""")

    def test_recycled_options_recheck_before_updating_the_claim(self) -> None:
        for when in ("option-keep", "option-unmute"):
            with self.subTest(when=when):
                row = self._recycle_handoff(when)
                self.assertIn("interrupted", row["error"])
                self.assertEqual(row["calls"].count("mute 2"), int(when == "option-unmute"))
                self.assertFalse(row["keep"])
                self.assertFalse(row["allowAudio"])
                self.assertTrue(row["saved"])

    def test_recycled_split_batch_checks_original_target_at_dispatch(self) -> None:
        for when in ("split-finish", "split-resume", "split-resume-pending", "split-resume-inject", "split-control"):
            with self.subTest(when=when):
                row = self._recycle_handoff(when)
                self.assertEqual(row["calls"].count("navigate 2"), 1)
                self.assertEqual(row["final"]["prior"], 2)
                if when == "split-control":
                    self.assertFalse(row["error"])
                    self.assertEqual(row["calls"].count("write 2"), 1)
                else:
                    self.assertIn("interrupted", row["error"])
                    self.assertNotIn("write 2", row["calls"])
                    self.assertEqual(row["group"], 8)
                    self.assertTrue(row["saved"])

    def test_recycled_alias_lost_confirmation_cannot_reclaim_a_personal_tab(self) -> None:
        for when in ("lost", "lost-pending", "lost-newer", "lost-rebound"):
            with self.subTest(when=when):
                row = self._recycle_handoff(when)
                self.assertTrue(row["bound"])
                self.assertEqual(row["calls"].count("navigate 2"), 1)
                expected = 2 if when == "lost-rebound" else 3
                self.assertEqual(row["follow"], expected)
                self.assertEqual(row["final"], {"prior": 2, "next": expected})
                if expected == 3:
                    self.assertEqual(row["group"], 8)
                    self.assertEqual(row["calls"].count("group 2"), 1)
                    self.assertTrue(row["saved"])

    def test_recycled_alias_requires_current_ledger_acceptance(self) -> None:
        for when in ("reject", "attached", "late", "newer", "rebound", "success"):
            with self.subTest(when=when):
                row = self._recycle_handoff(when)
                self.assertEqual(row["before"], {"prior": 2})
                self.assertEqual(row["bound"], when == "success")
                self.assertEqual(row["follow"], 2 if when in ("success", "rebound") else 3)
                self.assertEqual(row["calls"].count("navigate 2"), 1)
                if when in ("newer", "rebound", "success"):
                    self.assertEqual(row["bindings"], {"prior": 2, "next": row["follow"]})
                    if when == "rebound":
                        self.assertNotIn("detach 2", row["calls"])
                else:
                    self.assertEqual(row["bindings"], {"prior": 2})
                    self.assertEqual(row["calls"].count("detach 2"), int(when != "attached"))
                    self.assertEqual(row["group"], 8)
                    self.assertTrue(row["saved"])

    def test_recycled_fused_batch_checks_ownership_at_dispatch(self) -> None:
        for when in ("active", "pending", "inject", "success"):
            with self.subTest(when=when):
                row = self._recycle_handoff(when, fused=True)
                self.assertEqual(row["calls"][:2], ["navigate 2", "group 2"])
                if when == "success":
                    self.assertEqual(row["calls"][2:], ["write 2"])
                    self.assertTrue(row["bound"])
                else:
                    self.assertIn("interrupted", row["error"])
                    self.assertEqual(row["calls"][2:], ["detach 2"])
                    self.assertEqual(row["bindings"], {"prior": 2})
                    self.assertEqual(row["group"], 8)
                    self.assertTrue(row["saved"])

    def test_nonforce_close_protects_pending_regroup_and_respects_force(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "fixture";
let complete;
const pending = new Promise(r => { complete = r; });
chrome.tabGroups.get = () => pending;
for (const id of [2, 3, 4, 5]) {
  const t = await chrome.tabs.get(id);
  t.url = "about:blank";
  await claimTab(id, owner, true);
  if (id === 5) continue;
  t.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(id, {groupId:8}, t);
}
const single = await handleRpc({id:1,method:"closeTab",params:{tabId:2}});
const forced = await handleRpc({id:2,method:"closeTab",params:{tabId:3,force:true}});
const batch = await handleRpc({id:3,method:"closeAgentTabs",params:{owner}});
complete({title:"Personal"});
await new Promise(setImmediate);
return {removed:state.removedIds, single:single.result.closed, forced:forced.result.closed,
  batch:batch.result.tabIds, touches:[2,4].map(id => agentTabClaims.get(id)?.touchKind)};
""")
        self.assertEqual(result, {"removed": [3, 5], "single": False, "forced": True,
                                  "batch": [5], "touches": ["human", "human"]})

    def test_nonforce_batch_rechecks_siblings_before_close_and_ungroup(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "fixture", get = chrome.tabs.get, remove = chrome.tabs.remove, ungrouped = [];
state.groups.push({id:8, title:"Personal", windowId:90});
for (const id of [2,3,4]) {
  (await get(id)).url = "about:blank";
  await claimTab(id, owner, id !== 4);
  await bindSessionTab("t" + id, id, owner);
}
async function move(id) {
  const t = await get(id);
  t.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(id, {groupId:8}, t);
  await new Promise(setImmediate);
}
chrome.tabs.get = async id => {
  if (id === 3) await move(2);
  return {...await get(id)};
};
chrome.tabs.remove = async id => {
  if (id === 3) await move(4);
  await remove(id);
};
chrome.tabs.ungroup = async ids => ungrouped.push(...ids);
await handleRpc({id:1,method:"closeAgentTabs",params:{owner,groupTitle:"Codex · proj"}});
return {removed:state.removedIds, ungrouped, bound:[...sessionTabs.values()],
  touches:[2,4].map(id => agentTabClaims.get(id)?.touchKind)};
""")
        self.assertEqual(result, {"removed": [3], "ungrouped": [], "bound": [2, 4], "touches": ["human", "human"]})

    def test_retire_owner_protects_regroup_before_and_during_lookup(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:42:7:test", get = chrome.tabs.get;
state.groups.push({id:8, title:"Personal", windowId:90});
chrome.storage.session.set = async data => Object.assign(state.storage, structuredClone(data));
for (const id of [2, 3, 4]) {
  (await get(id)).url = "about:blank";
  await claimTab(id, owner, true);
  await bindSessionTab("t" + id, id, owner);
}
let resolve;
const lookup = new Promise(done => { resolve = done; });
chrome.tabGroups.get = () => lookup;
function move(tab) {
  tab.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(tab.id, {groupId:8}, {...tab});
}
move(await get(2));
chrome.tabs.get = async id => {
  const tab = await get(id);
  if (id === 3 && tab.groupId === 9) move(tab);
  return {...tab};
};
const reply = await handleRpc({id:1, method:"retireOwner", params:{owner}});
resolve(state.groups[1]);
await new Promise(setImmediate);
return {removed:state.removedIds, count:reply.result.closedCount, bound:[...sessionTabs.values()],
  saved:[2,3].map(id => state.storage[AGENT_TAB_CLAIMS_KEY][id]?.touchKind)};
""")
        self.assertEqual(result, {"removed": [4], "count": 1, "bound": [2, 3], "saved": ["human", "human"]})

    def test_regroup_after_agent_grouping_matches_destination(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
let now = 1000;
Date.now = () => now;
const owner = "codex:42:7:test", controls = [0,350,499,500,1000];
state.groups.push({id:8, title:"Personal", windowId:90});
for (const [i, delay] of controls.entries()) {
  const tab = {...state.tabs[1], id:10+i, url:"about:blank"};
  state.tabs.push(tab);
  await claimTab(tab.id, owner, true);
  await ensureAgentGroup(tab.id, "Codex · proj", "blue", 90);
  now += delay;
  tab.groupId = delay ? 8 : 9;
  for (const fn of state.listeners.onUpdated) fn(tab.id, {groupId:tab.groupId}, {...tab});
}
await new Promise(setImmediate);
now += 4000000;
const reply = await handleRpc({id:1, method:"retireOwner", params:{owner}});
return {removed:state.removedIds, count:reply.result.closedCount,
  touched:[...agentTabClaims.values()].map(c => c.touchKind)};
""")
        self.assertEqual(result, {"removed": [10], "count": 1, "touched": ["human"] * 4})

    def test_regroup_before_new_group_gets_a_title(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
let now = 1000;
Date.now = () => now;
const owner = "codex:42:7:test";
for (const id of [2, 3]) {
  await claimTab(id, owner, true);
  (await chrome.tabs.get(id)).url = "about:blank";
}
chrome.tabGroups.query = async () => [];
chrome.tabGroups.get = async () => { throw Error("lookup failed"); };
chrome.tabs.group = async () => {
  now += 650;
  for (const id of [2, 3]) {
    const tab = await chrome.tabs.get(id);
    tab.groupId = id === 2 ? 88 : 8;
    for (const fn of state.listeners.onUpdated) fn(id, {groupId:tab.groupId}, tab);
  }
  await new Promise(setImmediate);
  return 88;
};
await ensureAgentGroup(2, "Codex · new", "blue", 90);
await new Promise(setImmediate);
await handleRpc({id:1, method:"retireOwner", params:{owner}});
return {removed:state.removedIds, protected:agentTabClaims.get(3)?.touchKind};
""")
        self.assertEqual(result, {"removed": [2], "protected": "human"})

    def test_retire_owner_rechecks_attached_group_after_sibling_close(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:42:7:test", ungrouped = [], remove = chrome.tabs.remove;
const get = chrome.tabGroups.get;
let finish;
const pending = new Promise(done => { finish = done; });
chrome.tabGroups.get = id => id === 8 ? pending : get(id);
for (const id of [2,3,4]) await bindSessionTab("t" + id, id, owner);
await claimTab(5, owner, true);
(await chrome.tabs.get(5)).url = "about:blank";
chrome.tabs.ungroup = async ids => ungrouped.push(...ids);
chrome.tabs.remove = async id => {
  const tab = await chrome.tabs.get(2);
  tab.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(2, {groupId:8}, {...tab});
  // Tab 3 also moved, but only the final live read can see it yet.
  (await chrome.tabs.get(3)).groupId = 8;
  return remove(id);
};
await handleRpc({id:1, method:"retireOwner", params:{owner}});
finish({id:8,title:"Personal"});
await new Promise(setImmediate);
return {removed:state.removedIds, ungrouped, bound:sessionTabs.get("t2"),
  human:agentTabClaims.get(2)?.userTouched, other:agentTabClaims.has(3)};
""")
        self.assertEqual(result, {"removed": [5], "ungrouped": [4], "bound": 2, "human": True, "other": True})

    def test_pending_regroup_protects_automatic_reap_and_park(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:42:7:test";
let finish, now = 1000;
Date.now = () => now;
const pending = new Promise(done => { finish = done; });
chrome.tabGroups.get = () => pending;
for (const id of [2,3,6]) await claimTab(id, owner, true);
const move = async id => {
  const tab = await chrome.tabs.get(id);
  tab.groupId = 8;
  for (const fn of state.listeners.onUpdated) fn(id, {groupId:8}, tab);
};
now += 4000000;
(await chrome.tabs.get(2)).url = "about:blank";
await move(2);
await reapAgentTabs({tabs:[{tabId:2,owner}]});
chrome.scripting.executeScript = async ({target}) => {
  if (target.tabId === 3) await move(3);
  return [{result:{safe:true}}];
};
await sweepAgentTabs({mode:"park", nowMs:now});
finish({id:8,title:"Personal"});
await new Promise(setImmediate);
return {removed:state.removedIds, discarded:state.discarded, touches:[2,3].map(id => agentTabClaims.get(id)?.touchKind)};
""")
        self.assertEqual(result, {"removed": [], "discarded": [6], "touches": ["human", "human"]})

    def test_regroup_completion_is_scoped_to_move_and_tab(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:42:7:test", resolve = {};
chrome.tabGroups.get = gid => new Promise(done => { resolve[gid] = done; });
for (const id of [2,3]) {
  await claimTab(id, owner, true);
  (await chrome.tabs.get(id)).url = "about:blank";
}
const move = async (id, groupId) => {
  const tab = await chrome.tabs.get(id);
  tab.groupId = groupId;
  for (const fn of state.listeners.onUpdated) fn(id, {groupId}, tab);
};
await move(2, 7);
await move(2, 8);
await move(3, 11);
await claimTab(3, owner, true);
await new Promise(setImmediate);
resolve[8]({title:"Codex · proj"});
resolve[7]({title:"Personal"});
resolve[11]({title:"Personal"});
await new Promise(setImmediate);
await handleRpc({id:1, method:"retireOwner", params:{owner}});
return state.removedIds;
""")
        self.assertCountEqual(result, [2, 3])

    def test_retire_owner_rechecks_claim_and_live_blank_before_removal(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:4242:77:proj", other = "other:42:1:new";
const tab = state.tabs[1], reads = {}, attempts = [];
const cases = ["eligible", "activate", "pin", "reclaim", "touch", "new", "held", "busy",
               "pending", "navigate", "move", "audible", "active", "reload", "failed", "expired"];
for (const [i, name] of cases.entries()) {
  const id = i + 10;
  state.tabs.push({...tab, id, url: "about:blank"});
  await claimTab(id, owner, true, "codex1");
  agentTabClaims.get(id).lastUsedAt = 1000;
}
const get = chrome.tabs.get;
chrome.tabs.get = async id => {
  const live = {...await get(id)};
  const n = reads[id] = (reads[id] || 0) + 1;
  const name = cases[id - 10];
  if (n === 1 && name === "activate") {
    for (const fn of state.listeners.onActivated) fn({tabId:id, windowId:90});
  }
  if (n === 2) {
    if (name === "pin") live.pinned = true;
    if (name === "active") live.active = true;
    if (name === "audible") live.audible = true;
    if (name === "reclaim") await claimTab(id, other, true, "other1");
    if (name === "touch") touchAgentTab(id, 1001);
    if (name === "new") for (const fn of state.listeners.onCreated) fn(live);
    if (name === "busy") inFlightRpcCounts.set(id, 1);
    if (name === "held" || name === "expired") Object.assign(agentTabClaims.get(id),
        {keep:true, keepExpiresAt:name === "held" ? 0 : Date.now() - 1});
    if (name === "pending") live.pendingUrl = "https://example.org/";
    if (name === "navigate") live.url = "https://example.org/";
    if (name === "move") live.windowId++;
    if (name === "reload") for (const fn of state.listeners.onUpdated) fn(id, {status:"loading"}, live);
  }
  return live;
};
chrome.tabs.remove = async id => {
  attempts.push(cases[id - 10]);
  if (cases[id - 10] === "failed") throw new Error("remove failed");
  removeTab(id);
};
const {result} = await handleRpc({id:1, method:"retireOwner", params:{owner, before:2000}});
return {result, attempts, removed:state.removedIds, claims:Object.fromEntries(agentTabClaims)};
""")
        self.assertCountEqual(result["attempts"], ["eligible", "expired", "failed"])
        self.assertCountEqual(result["removed"], [10, 25])
        self.assertEqual(result["result"]["closedCount"], 2)
        claims = result["claims"]
        self.assertEqual(set(claims), {str(i) for i in range(11, 25) if i != 15})
        self.assertTrue(claims["11"]["userTouched"])
        self.assertEqual(claims["13"]["owner"], "other:42:1:new")
        self.assertEqual(claims["14"]["lastUsedAt"], 1001)

    def test_retire_owner_does_not_release_reassigned_claims_after_await(self) -> None:
        result = run_bg_json(_EXT_PREAMBLE, """
const owner = "codex:4242:77:proj", other = "other:42:1:new";
await claimTab(2, owner, true);
await claimTab(3, owner, false);
await claimTab(4, owner, true);
state.tabs[3].url = "about:blank";
const ungrouped = [];
chrome.tabs.ungroup = async ids => ungrouped.push(...ids);
const remove = chrome.tabs.remove;
chrome.tabs.remove = async id => {
  await claimTab(2, other, true);
  await claimTab(3, other, false);
  return remove(id);
};
await handleRpc({id:1, method:"retireOwner", params:{owner}});
return {ungrouped, removed:state.removedIds, owners:[2,3].map(id => agentTabClaims.get(id)?.owner)};
""")
        self.assertEqual(result["removed"], [4])
        self.assertEqual(result["ungrouped"], [])
        self.assertEqual(result["owners"], ["other:42:1:new"] * 2)


if __name__ == "__main__":
    unittest.main()
