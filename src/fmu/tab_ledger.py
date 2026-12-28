# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Persistent ownership ledger for Chrome tabs FMU opened (`~/.fmu/state/agent-tabs.json`).

The MV3 extension keeps live claims in `chrome.storage.session`, which Chrome clears on extension reload or
browser restart, and the daemon keeps caller identities in memory. The ledger survives both, records the owning
harness PID plus its start time (PID-reuse guard), and drives the dead-owner, ended-session, and idle reapers.
Only tabs the extension reports as FMU-opened (`opened` claim, including `openerTabId` children) are recorded.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

from fmu.orca_context import OrcaCardState, ledger_orca_fields, lookup_orca_card_states
from fmu.platform import get_platform_backend
from fmu.sessions import proc_info

MISSING_DROP_SEC = 600.0
DISCONNECTED_PROFILE_TTL = 24 * 3600
_ORCA_FIELDS = ("orca_item", "orca_session_id", "orca_terminal_handle", "orca_dispatch_id", "orca_data_dir")


def ledger_path() -> Path:
    return Path(os.environ.get("FMU_TAB_LEDGER") or Path.home() / ".fmu" / "state" / "agent-tabs.json")


def url_origin(url: str | None) -> str:
    p = urlsplit(str(url or ""))
    if not p.scheme:
        return ""
    return f"{p.scheme}://{p.netloc.lower()}" if p.netloc else f"{p.scheme}:"


def sanitize_url(url: str | None) -> str:
    """`scheme://host/path` only: query strings and fragments often carry tokens or private identifiers."""
    p = urlsplit(str(url or ""))
    if not p.scheme:
        return ""
    return f"{p.scheme}://{p.netloc}{p.path}" if p.netloc else f"{p.scheme}:{p.path}"


def _parse_start(raw: Any) -> int | float:
    if isinstance(raw, bool) or raw is None:
        return 0
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else raw
    s = str(raw).strip()
    if s.isdigit():
        return int(s)
    try:
        val = float(s)
        if val > 0 and val == val:
            return int(val) if val.is_integer() else val
    except ValueError:
        pass
    return 0


def parse_owner(owner: str | None) -> tuple[int, int | float]:
    """Owner strings are `harness:pid:start:scope` (see `CallerIdentity.owner`)."""
    parts = str(owner or "").split(":", 3)
    if len(parts) >= 3 and parts[1].isdigit():
        start = _parse_start(parts[2])
        if start > 0 or parts[2].strip() == "0":
            return int(parts[1]), start
    return 0, 0


def owner_alive(pid: int, start: int | float) -> bool | None:
    if pid <= 0:
        return None
    info = proc_info(pid)
    return info is not None and (start <= 0 or info.start == start)


def keep_status(entry: dict[str, Any], now: float) -> str:
    """A keep lasts until explicit release or expiry, including after owner death."""
    if not entry.get("keep_open"):
        return ""
    expires = float(entry.get("keep_expires_at") or 0)
    if expires > 0 and now >= expires:
        return "expired"
    return "held"


def tab_key(profile_id: str, tab_id: int) -> str:
    return f"{profile_id}:{int(tab_id)}"


def _has_open_proof(entry: dict[str, Any]) -> bool:
    # Older unmute handlers marked human tabs opened with no owner, agent or parent.
    return bool(entry.get("owner") or entry.get("session_id") or entry.get("parent_tab_id") or entry.get("explicit_open"))


def ledger_claims_payload(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ledger rows as extension `restoreTabClaims` records (the durable proof that FMU opened the tab)."""
    return [
        {
            "profileId": r.get("profile_id") or "",
            "tabId": int(r["tab_id"]),
            "windowId": r.get("window_id"),
            "urlOrigin": r.get("url_origin"),
            "owner": r.get("owner") or "",
            "agent": r.get("session_id") or "",
            **({"explicitOpen": True} if r.get("explicit_open") else {}),
            "createdAt": int(float(r.get("opened_at") or 0) * 1000),
            "lastUsedAt": int(float(r.get("last_used_at") or 0) * 1000),
            "keep": bool(r.get("keep_open")),
            "keepExpiresAt": int(float(r.get("keep_expires_at") or 0) * 1000),
            "keepReason": r.get("keep_reason") or "",
            "userTouched": bool(r.get("user_touched")),
            "touchKind": r.get("touch_kind") or "",
            "userTouchedAt": int(r.get("user_touched_at") or 0),
            "parentTabId": int(r.get("parent_tab_id") or 0),
        }
        for r in rows if "missing_since" not in r and _has_open_proof(r)
    ]


def _host_key(pid: int, start: int | float) -> str:
    return f"{int(pid)}:{_parse_start(start)}"


class TabLedger:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else ledger_path()

    def _read(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        tabs = raw.get("tabs")
        ended = raw.get("endedHosts")
        # V1 had numeric keys and no profile. Keep that namespace separate
        # until the extension confirms the original owner's live claim.
        normalized = {}
        for key, entry in (tabs if isinstance(tabs, dict) else {}).items():
            profile, _, tid = key.rpartition(":")
            if not isinstance(entry, dict) or not tid.lstrip("-").isdigit():
                continue
            profile = profile or entry.get("profile_id") or ""
            entry.update(profile_id=profile, tab_id=int(tid))
            normalized[tab_key(profile, int(tid))] = entry
        return {
            "version": 2,
            "tabs": normalized,
            "endedHosts": ended if isinstance(ended, dict) else {},
        }

    def _write(self, data: dict[str, Any]) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".agent-tabs.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=1, sort_keys=True)
                fp.flush()
                os.fsync(fp.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @contextmanager
    def _locked_data(self) -> Iterator[dict[str, Any]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = get_platform_backend().make_file_lock(Path(f"{self.path}.lock"))
        lock.acquire(timeout=-1.0)
        try:
            yield self._read()
        finally:
            lock.release()

    @contextmanager
    def _edit(self) -> Iterator[dict[str, Any]]:
        with self._locked_data() as data:
            before = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) != before:
                self._write(data)

    def snapshot(self) -> dict[str, Any]:
        return self._read()

    def entries(self) -> dict[str, dict[str, Any]]:
        return dict(self._read()["tabs"])

    @staticmethod
    def _apply(entry: dict[str, Any], *, tab_id: int, owner: str, now: float, **fields: Any) -> dict[str, Any]:
        pid, start = parse_owner(owner)
        if pid:
            if owner != entry.get("owner"):
                entry.pop("owner_dead_since", None)
            entry.update(owner=owner, owner_pid=pid, owner_pid_start_time=start)
        entry.setdefault("owner", owner)
        entry.setdefault("owner_pid", pid)
        entry.setdefault("owner_pid_start_time", start)
        entry["tab_id"] = tab_id
        entry.setdefault("opened_at", now)
        entry.setdefault("window_id", None)
        entry.setdefault("group_id", -1)
        entry.setdefault("session_id", "")
        entry.setdefault("parent_tab_id", 0)
        entry.setdefault("url_origin", "")
        entry.setdefault("keep_open", False)
        entry.setdefault("keep_expires_at", 0.0)
        entry.setdefault("group_title", "")
        for key, val in fields.items():
            if val is not None:
                entry[key] = val
        entry.pop("missing_since", None)
        return entry

    def record(
        self,
        tab_id: int,
        *,
        profile_id: str = "",
        owner: str = "",
        window_id: int | None = None,
        group_id: int | None = None,
        session_id: str | None = None,
        parent_tab_id: int | None = None,
        url: str | None = None,
        keep_open: bool | None = None,
        keep_expires_at: float | None = None,
        group_title: str | None = None,
        orca: dict[str, Any] | None = None,
        recycled: bool = False,
        opened_at: float | None = None,
        last_used_at: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Record a fresh FMU open. Only sync handles reattachment to an existing tab."""
        cur = time.time() if now is None else float(now)
        with self._edit() as data:
            key = tab_key(profile_id, tab_id)
            # A takeover event may reach the ledger before the create reply.
            # Only a genuinely new tab can supersede a human claim.
            if recycled and data["tabs"].get(key, {}).get("user_touched"):
                raise RuntimeError("Tab reuse interrupted by human activity")
            entry: dict[str, Any] = {"explicit_open": True}
            data["tabs"][key] = entry
            if opened_at is not None:
                entry["opened_at"] = float(opened_at)
            return dict(
                self._apply(
                    entry,
                    tab_id=int(tab_id),
                    profile_id=profile_id,
                    owner=owner,
                    now=cur,
                    window_id=window_id,
                    group_id=group_id,
                    session_id=session_id,
                    parent_tab_id=parent_tab_id,
                    url_origin=url_origin(url) if url is not None else None,
                    keep_open=keep_open,
                    keep_expires_at=keep_expires_at,
                    group_title=group_title or None,
                    last_used_at=cur if last_used_at is None else float(last_used_at),
                    **ledger_orca_fields(orca),
                )
            )

    def attach_orca(self, key: str, orca: dict[str, Any] | None) -> None:
        fields = ledger_orca_fields(orca)
        if not fields:
            return
        with self._edit() as data:
            entry = data["tabs"].get(key)
            if entry is not None:
                for k, v in fields.items():
                    entry.setdefault(k, v)

    def reserved_labels(self, owner: str) -> set[str]:
        """Tab group titles still recorded for other owners, so a fresh session never merges into a stale group."""
        return {
            str(e.get("group_title"))
            for e in self._read()["tabs"].values()
            if e.get("group_title") and str(e.get("owner") or "") != owner
        }

    def summary(self, now: float | None = None) -> dict[str, int]:
        """Read-only counts for status surfaces; unlike `classify` it never mutates the ledger."""
        cur = time.time() if now is None else float(now)
        rows = list(self._read()["tabs"].values())
        alive: dict[str, bool | None] = {}
        dead = 0
        for e in rows:
            pid, start = int(e.get("owner_pid") or 0), _parse_start(e.get("owner_pid_start_time"))
            key = _host_key(pid, start)
            if key not in alive:
                alive[key] = owner_alive(pid, start)
            dead += alive[key] is False
        return {
            "tracked": len(rows),
            "keep": sum(keep_status(e, cur) == "held" for e in rows),
            "deadOwner": dead,
        }

    def replace_tab_id(self, profile_id: str, old_tab_id: int, new_tab_id: int) -> None:
        with self._edit() as data:
            tabs = data["tabs"]
            entry = tabs.pop(tab_key(profile_id, old_tab_id), None)
            if entry is not None:
                entry["tab_id"] = new_tab_id
                tabs[tab_key(profile_id, new_tab_id)] = entry

    def remove(self, keys: set[str]) -> None:
        with self._locked_data() as data:
            tabs = data["tabs"]
            before = len(tabs)
            for key in keys:
                tabs.pop(key, None)
            if len(tabs) != before:
                self._write(data)

    @staticmethod
    def _touch(entry: dict[str, Any], kind: str, at: int, expires: int = 0) -> None:
        # Human takeover is final. A delayed snapshot cannot downgrade it to a timed handoff.
        if entry.get("user_touched"):
            if "pending_activation_after" in entry and (kind == "human" or at > entry["pending_activation_after"]):
                del entry["pending_activation_after"]
            elif entry.get("touch_kind") != "captcha-handoff" or (kind == "captcha-handoff" and at < entry["user_touched_at"]):
                return
        entry.update(user_touched=True, touch_kind=kind or "human", user_touched_at=at)
        if kind == "captcha-handoff" and expires:
            entry["keep_expires_at"] = expires / 1000.0

    def user_touch(self, key: str, kind: str, at: int, expires: int) -> None:
        with self._edit() as data:
            entry = data["tabs"].get(key)
            if entry is not None:
                # Old MV3 activation events have no provenance. Protect immediately,
                # but let a newer timestamped snapshot identify a genuine handoff.
                if not kind and not at and entry.get("touch_kind") == "captcha-handoff":
                    entry["pending_activation_after"] = entry["user_touched_at"]
                self._touch(entry, kind, at, expires)

    def end_host(self, pid: int, start: int | float, now: float | None = None) -> None:
        with self._edit() as data:
            data["endedHosts"][_host_key(pid, start)] = time.time() if now is None else float(now)

    def clear_host(self, pid: int, start: int | float) -> bool:
        with self._edit() as data:
            return data["endedHosts"].pop(_host_key(pid, start), None) is not None

    def sync(
        self, live_tabs: list[dict[str, Any]], now: float | None = None, *, swept_profiles: list[str] | None = None,
        incremental: bool = False, added: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Mirror the extension's FMU-opened claims and return ledger rows whose claim Chrome dropped.

        Only complete profile queries prove absence. A conflicting owner, window or origin retires the old
        identity even if a later observation matches again. Same-owner reattachments retain their newer use time.
        """
        cur = time.time() if now is None else float(now)
        live = {
            tab_key(t.get("profileId") or "", t["tabId"]): t
            for t in live_tabs if isinstance(t, dict) and t.get("tabId") is not None
        }
        profiles = {t.get("profileId") or "" for t in live.values()} if swept_profiles is None else swept_profiles
        restore: list[dict[str, Any]] = []
        with self._edit() as data:
            tabs = data["tabs"]
            for key, t in live.items():
                if not t.get("opened"):
                    continue
                tid = int(t["tabId"])
                legacy = tab_key("", tid)
                if key != legacy and legacy in tabs and t.get("owner") and tabs[legacy].get("owner") == t["owner"]:
                    tabs.setdefault(key, tabs.pop(legacy))
                # Pre-reload sweeps can still come from the old unmute handler.
                if not (t.get("owner") or t.get("agent") or t.get("parentTabId") or t.get("explicitOpen")):
                    tabs.pop(key, None)
                    continue
                entry = tabs.setdefault(key, {})
                created = float(t.get("createdAt") or 0) / 1000.0
                used = float(t.get("lastUsedAt") or 0) / 1000.0
                # A newly opened popup may first be reported on reconnect. A
                # restored claim carries the original creation time instead.
                if t.get("explicitOpen") and created > entry.get("opened_at", 0):
                    entry.clear()
                if created > 0 and "opened_at" not in entry:
                    entry["opened_at"] = created
                expires = int(t.get("keepExpiresAt") or 0)
                if t.get("userTouched"):
                    self._touch(entry, str(t.get("touchKind") or ""), int(t.get("userTouchedAt") or 0), expires)
                self._apply(
                    entry,
                    tab_id=tid,
                    profile_id=t.get("profileId") or "",
                    explicit_open=t.get("explicitOpen"),
                    owner=str(t.get("owner") or ""),
                    now=cur,
                    window_id=t.get("windowId"),
                    group_id=t.get("groupId"),
                    session_id=str(t.get("agent") or "") or None,
                    parent_tab_id=int(t["parentTabId"]) if t.get("parentTabId") else None,
                    url_origin=url_origin(t.get("url")) or None,
                    keep_open=bool(t.get("keep")),
                    keep_expires_at=None if entry.get("touch_kind") == "captcha-handoff" else expires / 1000.0,
                    group_title=str(t.get("groupTitle") or "") or None,
                    keep_reason=str(t.get("keepReason") or ""),
                    last_used_at=used if used > entry.get("last_used_at", 0) else None,
                )
                parent_tid = int(entry.get("parent_tab_id") or 0)
                if parent_tid > 0:
                    parent = tabs.get(tab_key(entry["profile_id"], parent_tid))
                    if parent is not None:
                        for ofield in _ORCA_FIELDS:
                            if ofield in parent and ofield not in entry:
                                entry[ofield] = parent[ofield]
            if incremental:
                return []
            for key, entry in list(tabs.items()):
                if added and key in added and key not in live:
                    continue
                if entry["profile_id"] not in profiles:
                    last_seen = entry.get("last_seen_at", entry.get("last_used_at") or entry.get("opened_at", cur))
                    if cur - last_seen >= DISCONNECTED_PROFILE_TTL:
                        del tabs[key]
                    continue
                row = live.get(key)
                if row is None:
                    # A complete profile query, even an empty one, rules out the old identity.
                    # Incremental records from the same instant can arrive one tab at a time.
                    if swept_profiles is None and cur <= entry.get("opened_at", 0):
                        continue
                    since = float(entry.setdefault("missing_since", cur))
                    if swept_profiles is not None or cur - since >= MISSING_DROP_SEC:
                        tabs.pop(key, None)
                    continue
                entry["last_seen_at"] = cur
                if row.get("opened"):
                    continue
                if (
                    "missing_since" not in entry
                    and _has_open_proof(entry)
                    and not row.get("userTouched")
                    and (not row.get("claimed") or (row.get("owner") and row.get("owner") == entry.get("owner")))
                    and entry.get("url_origin")
                    and url_origin(row.get("url")) == entry.get("url_origin")
                    and (entry.get("window_id") is None or row.get("windowId") == entry.get("window_id"))
                ):
                    used = float(row.get("lastUsedAt") or 0) / 1000.0
                    if used > entry.get("last_used_at", 0):
                        entry["last_used_at"] = used
                    restore.append(dict(entry))
                else:
                    # A later navigation back to the old origin cannot undo a contradiction.
                    del tabs[key]
        return restore

    def classify(
        self,
        now: float | None = None,
        *,
        idle_sec: float,
        orphan_grace_sec: float,
        session_end_grace_sec: float,
        card_close_grace_sec: float = 15.0,
        manual: bool = False,
        alive_fn: Callable[[int, int], bool | None] = owner_alive,
        orca_card_fn: Callable[[list[dict[str, Any]]], dict[str, OrcaCardState]] = lookup_orca_card_states,
    ) -> list[dict[str, Any]]:
        """Label every ledger row active / idle / orphan-* and mark which rows are due for an orphan reap."""
        cur = time.time() if now is None else float(now)
        out: list[dict[str, Any]] = []
        with self._edit() as data:
            ended = data["endedHosts"]
            alive_cache: dict[str, bool | None] = {}
            card_states = orca_card_fn(list(data["tabs"].values()))
            for tkey, entry in data["tabs"].items():
                pid = int(entry.get("owner_pid") or 0)
                start = _parse_start(entry.get("owner_pid_start_time"))
                key = _host_key(pid, start)
                if key not in alive_cache:
                    alive_cache[key] = alive_fn(pid, start)
                alive = alive_cache[key]
                last_used = float(entry.get("last_used_at") or entry.get("opened_at") or cur)
                idle = max(0.0, cur - last_used)
                due = False
                release_touch = False
                card = card_states.get(tkey)
                if card is not None:
                    if card.item_number > 0 and not entry.get("orca_item"):
                        entry["orca_item"] = card.item_number
                    if card.dispatch_id and not entry.get("orca_dispatch_id"):
                        entry["orca_dispatch_id"] = card.dispatch_id
                if card is not None and card.is_closed:
                    closed_at = card.closed_at if card.closed_at > 0 else float(entry.setdefault("orca_card_closed_since", cur))
                    status = "orphan-orca-card-closed"
                    due = manual or cur - closed_at >= card_close_grace_sec
                    if alive is False:
                        entry.setdefault("owner_dead_since", cur)
                    else:
                        entry.pop("owner_dead_since", None)
                elif alive is False:
                    entry.pop("orca_card_closed_since", None)
                    since = float(entry.setdefault("owner_dead_since", cur))
                    status = "orphan-dead-owner"
                    due = manual or cur - since >= orphan_grace_sec
                    expires = float(entry.get("keep_expires_at") or 0)
                    release_touch = bool(
                        entry.get("user_touched") and entry.get("touch_kind") == "captcha-handoff"
                        and int(entry.get("user_touched_at") or 0) > 0 and expires > 0
                        and cur >= max(since, expires) + orphan_grace_sec
                    )
                else:
                    entry.pop("orca_card_closed_since", None)
                    entry.pop("owner_dead_since", None)
                    ended_at = ended.get(key)
                    if ended_at is not None and last_used <= float(ended_at):
                        status = "orphan-session-ended"
                        due = manual or cur - float(ended_at) >= session_end_grace_sec
                    elif alive is None and idle >= idle_sec:
                        status = "orphan-unowned"
                        due = True
                    elif idle >= idle_sec:
                        status = "idle"
                    else:
                        status = "active"
                keep_state = keep_status(entry, cur)
                out.append(
                    {
                        **entry,
                        "status": status,
                        "idle_sec": int(idle),
                        "owner_alive": alive,
                        "orphan_due": due,
                        "keep_state": keep_state,
                        "keep_effective": keep_state == "held",
                        "release_touch": release_touch,
                        "release_keep": keep_state == "expired",
                        "orca_card_status": card.status if card is not None else "",
                    }
                )
            live_keys = {k for k, v in alive_cache.items() if v}
            for key in list(ended):
                if key not in live_keys:
                    ended.pop(key, None)
        return out
