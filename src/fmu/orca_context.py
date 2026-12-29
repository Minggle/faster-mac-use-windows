# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Read-only Orca context and card-closure lookup for automatic agent-tab reaping."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import ctypes.util
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any, Iterable, Mapping

CLOSED_ITEM_STATUSES = frozenset(("done", "canceled"))
_CTL_KERN = 1
_KERN_PROCARGS2 = 49
_ORCA_ENV_KEYS = frozenset(
    (
        "ORCA_AGENT_SESSION_ID",
        "ORCA_TERMINAL_HANDLE",
        "ORCA_DISPATCH_ID",
        "ORCA_ITEM_NUMBER",
        "ORCA_ITEM_ID",
        "ORCA_USER_DATA_PATH",
    )
)
_libc: Any = None
_PROC_ENV_CACHE: dict[tuple[int, int], dict[str, Any]] = {}


def _get_libc() -> Any:
    global _libc
    if _libc is None and sys.platform == "darwin":
        _libc = ctypes.CDLL(ctypes.util.find_library("c") or "/usr/lib/libSystem.B.dylib")
    return _libc


def _read_proc_orca_env(pid: int) -> dict[str, str]:
    """Read ORCA_* env vars from a macOS process via sysctl KERN_PROCARGS2 (zero-subprocess, exact NUL parsing)."""
    if sys.platform != "darwin" or pid <= 1:
        return {}
    libc = _get_libc()
    if libc is None:
        return {}
    mib = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, int(pid))
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value <= 4:
        return {}
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return {}
    raw = buf.raw[: size.value]
    argc = int.from_bytes(raw[:4], "little")
    nul = raw.find(b"\0", 4)
    if nul < 0:
        return {}
    pos = nul
    while pos < len(raw) and raw[pos] == 0:
        pos += 1
    for _ in range(argc):
        nul = raw.find(b"\0", pos)
        if nul < 0:
            return {}
        pos = nul + 1
    found: dict[str, str] = {}
    while pos < len(raw):
        if raw[pos] == 0:
            pos += 1
            continue
        nul = raw.find(b"\0", pos)
        if nul < 0:
            break
        if raw[pos : pos + 5] == b"ORCA_":
            item = raw[pos:nul].decode("utf-8", "replace")
            if "=" in item:
                k, v = item.split("=", 1)
                if k in _ORCA_ENV_KEYS and v:
                    found[k] = v
        pos = nul + 1
    return found


def _extract_orca_env(src: Mapping[str, str]) -> dict[str, Any]:
    session_id = str(src.get("ORCA_AGENT_SESSION_ID") or "").strip()
    terminal_handle = str(src.get("ORCA_TERMINAL_HANDLE") or "").strip()
    dispatch_id = str(src.get("ORCA_DISPATCH_ID") or "").strip()
    item_number = _parse_int(src.get("ORCA_ITEM_NUMBER") or src.get("ORCA_ITEM_ID"))
    if not (session_id or terminal_handle or dispatch_id or item_number):
        return {}
    out: dict[str, Any] = {}
    if item_number:
        out["itemNumber"] = item_number
    if session_id:
        out["sessionId"] = session_id
    if terminal_handle:
        out["terminalHandle"] = terminal_handle
    if dispatch_id:
        out["dispatchId"] = dispatch_id
    data_dir = str(src.get("ORCA_USER_DATA_PATH") or "").strip()
    if data_dir:
        out["dataDir"] = data_dir
    return out


def collect_orca_env_from_pid(start_pid: int, *, max_hops: int = 12) -> dict[str, Any]:
    """Walk ancestor processes from `start_pid` to recover ORCA_* env stripped by MCP hosts like Codex."""
    if sys.platform != "darwin" or start_pid <= 1:
        return {}
    from fmu.sessions import proc_info

    cur = proc_info(int(start_pid))
    if cur is None:
        return {}
    cache_key = (cur.pid, cur.start)
    cached = _PROC_ENV_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    result: dict[str, Any] = {}
    seen: set[int] = set()
    node = cur
    for _ in range(max_hops):
        if node is None or node.pid <= 1 or node.pid in seen:
            break
        seen.add(node.pid)
        extracted = _extract_orca_env(_read_proc_orca_env(node.pid))
        if extracted:
            result = extracted
            break
        if node.ppid <= 1:
            break
        node = proc_info(node.ppid)
    if len(_PROC_ENV_CACHE) >= 256:
        _PROC_ENV_CACHE.clear()
    _PROC_ENV_CACHE[cache_key] = dict(result)
    return result


@dataclass(frozen=True)
class OrcaContext:
    item_number: int = 0
    session_id: str = ""
    terminal_handle: str = ""
    dispatch_id: str = ""
    data_dir: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.item_number > 0:
            out["itemNumber"] = self.item_number
        if self.session_id:
            out["sessionId"] = self.session_id
        if self.terminal_handle:
            out["terminalHandle"] = self.terminal_handle
        if self.dispatch_id:
            out["dispatchId"] = self.dispatch_id
        if self.data_dir:
            out["dataDir"] = self.data_dir
        return out


@dataclass(frozen=True)
class OrcaCardState:
    item_number: int
    status: str
    closed_at: float = 0.0
    dispatch_id: str = ""

    @property
    def is_closed(self) -> bool:
        return self.status in CLOSED_ITEM_STATUSES


def default_orca_data_dir(env: Mapping[str, str] | None = None) -> Path:
    src = os.environ if env is None else env
    raw = str(src.get("ORCA_USER_DATA_PATH") or "").strip()
    if raw:
        return Path(raw)
    return Path.home() / "Library" / "Application Support" / "orca"


def _parse_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    s = str(value).strip()
    return int(s) if s.isdigit() and int(s) > 0 else 0


def collect_orca_env(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Capture caller-side Orca env vars once at the CLI/MCP request boundary."""
    src = os.environ if env is None else env
    out = _extract_orca_env(src)
    if out or env is not None:
        return out
    return collect_orca_env_from_pid(os.getppid())


def _open_ro_sqlite(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5)
    except (sqlite3.Error, OSError):
        return None


def _query_first_str(con: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> str:
    try:
        row = con.execute(sql, params).fetchone()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row and row[0] else ""


def _resolve_dispatch_id(con: sqlite3.Connection, terminal_handle: str, session_id: str) -> str:
    if terminal_handle:
        for sql in (
            "SELECT dispatch_id FROM worker_dispatches WHERE agent_terminal_handle = ? ORDER BY rowid DESC LIMIT 1",
            "SELECT owner_dispatch_id FROM worker_terminal_resources WHERE terminal_handle = ? ORDER BY rowid DESC LIMIT 1",
            "SELECT id FROM dispatch_contexts WHERE assignee_handle = ? ORDER BY rowid DESC LIMIT 1",
        ):
            hit = _query_first_str(con, sql, (terminal_handle,))
            if hit:
                return hit
    if session_id:
        inc = f"structured:{session_id}"
        for sql, params in (
            (
                "SELECT owner_dispatch_id FROM worker_terminal_resources WHERE process_incarnation = ? ORDER BY rowid DESC LIMIT 1",
                (inc,),
            ),
            (
                "SELECT id FROM dispatch_contexts WHERE assignee_orca_session_id = ? OR process_incarnation = ? ORDER BY rowid DESC LIMIT 1",
                (session_id, inc),
            ),
        ):
            hit = _query_first_str(con, sql, params)
            if hit:
                return hit
    return ""


def _dispatch_ancestry(orch_con: sqlite3.Connection | None, dispatch_id: str, *, limit: int = 16) -> list[str]:
    """Return `[dispatch_id, ...ancestors]` walking retry/follow-up/creator links in `dispatch_contexts`."""
    ordered = [dispatch_id]
    if orch_con is None or not dispatch_id:
        return ordered
    seen = {dispatch_id}
    queue = [dispatch_id]
    while queue and len(ordered) < limit:
        cur = queue.pop(0)
        try:
            row = orch_con.execute(
                "SELECT retry_of_dispatch_id, follow_up_of_dispatch_id, creator_dispatch_id "
                "FROM dispatch_contexts WHERE id = ? LIMIT 1",
                (cur,),
            ).fetchone()
        except sqlite3.Error:
            break
        if not row:
            continue
        for parent in row:
            p = str(parent or "").strip()
            if p and p not in seen:
                seen.add(p)
                ordered.append(p)
                queue.append(p)
                if len(ordered) >= limit:
                    break
    return ordered


def _resolve_item_for_dispatch(
    con: sqlite3.Connection,
    dispatch_id: str,
    orch_con: sqlite3.Connection | None = None,
) -> tuple[int, str, float] | None:
    if not dispatch_id:
        return None
    for cand in _dispatch_ancestry(orch_con, dispatch_id):
        try:
            row = con.execute(
                "SELECT i.number, i.status, COALESCE(i.closed_at, i.updated_at, 0) "
                "FROM item_links l JOIN items i ON i.uid = l.item_uid "
                "WHERE l.kind = 'dispatch' AND l.ref = ? ORDER BY i.number DESC LIMIT 1",
                (cand,),
            ).fetchone()
        except sqlite3.Error:
            return None
        if row:
            return int(row[0]), str(row[1]), float(row[2] or 0) / 1000.0
    return None


def _resolve_dedicated_chat_item(con: sqlite3.Connection, session_id: str, *, open_only: bool) -> tuple[int, str, float] | None:
    """Resolve an item only when `session_id` is a dedicated single-item chat, never a multi-item Home chat."""
    if not session_id:
        return None
    try:
        rows = con.execute(
            "SELECT number, status, COALESCE(closed_at, updated_at, 0) FROM items WHERE chat_id = ? LIMIT 2",
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return None
    if len(rows) != 1:
        return None
    num, status, ts_ms = int(rows[0][0]), str(rows[0][1]), float(rows[0][2] or 0)
    if open_only and status in CLOSED_ITEM_STATUSES:
        return None
    return num, status, ts_ms / 1000.0


def resolve_orca_context(
    req: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    host_pid: int | None = None,
) -> dict[str, Any] | None:
    """Resolve Orca item/session/dispatch metadata from request payload + local Orca DBs."""
    raw = req.get("_orca") if isinstance(req, Mapping) and isinstance(req.get("_orca"), Mapping) else {}
    env_ctx = collect_orca_env(env) if not raw and env is not None else {}
    if not raw and not env_ctx and host_pid:
        env_ctx = collect_orca_env_from_pid(host_pid)
    req_map = req if isinstance(req, Mapping) else {}
    item_number = _parse_int(
        req_map.get("orcaItem")
        or req_map.get("orca_item")
        or raw.get("itemNumber")
        or raw.get("orca_item")
        or env_ctx.get("itemNumber")
    )
    session_id = str(
        req_map.get("orcaSession")
        or req_map.get("orca_session")
        or raw.get("sessionId")
        or raw.get("orca_session_id")
        or env_ctx.get("sessionId")
        or ""
    ).strip()
    terminal_handle = str(
        raw.get("terminalHandle") or raw.get("orca_terminal_handle") or env_ctx.get("terminalHandle") or ""
    ).strip()
    dispatch_id = str(
        req_map.get("orcaDispatch")
        or req_map.get("orca_dispatch")
        or raw.get("dispatchId")
        or raw.get("orca_dispatch_id")
        or env_ctx.get("dispatchId")
        or ""
    ).strip()
    raw_dir = str(raw.get("dataDir") or raw.get("orca_data_dir") or env_ctx.get("dataDir") or "").strip()
    if not (item_number or session_id or terminal_handle or dispatch_id):
        return None

    data_path = Path(raw_dir) if raw_dir else default_orca_data_dir(env)
    orch_con: sqlite3.Connection | None = None
    if (not dispatch_id and (terminal_handle or session_id)) or (not item_number and dispatch_id):
        orch_con = _open_ro_sqlite(data_path / "orchestration.db")
    try:
        if not dispatch_id and orch_con is not None and (terminal_handle or session_id):
            dispatch_id = _resolve_dispatch_id(orch_con, terminal_handle, session_id)

        if not item_number and (dispatch_id or session_id):
            items_con = _open_ro_sqlite(data_path / "bot-items.sqlite")
            if items_con is not None:
                try:
                    found = _resolve_item_for_dispatch(items_con, dispatch_id, orch_con) if dispatch_id else None
                    if found is None and session_id:
                        found = _resolve_dedicated_chat_item(items_con, session_id, open_only=True)
                    if found is not None:
                        item_number = found[0]
                finally:
                    items_con.close()
    finally:
        if orch_con is not None:
            orch_con.close()

    return OrcaContext(
        item_number=item_number,
        session_id=session_id,
        terminal_handle=terminal_handle,
        dispatch_id=dispatch_id,
        data_dir=raw_dir,
    ).to_dict()


def ledger_orca_fields(orca: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize OrcaContext/request dict into ledger entry fields (omits empty values)."""
    if not isinstance(orca, Mapping):
        return {}
    out: dict[str, Any] = {}
    item_num = _parse_int(orca.get("itemNumber") or orca.get("orca_item"))
    if item_num:
        out["orca_item"] = item_num
    session_id = str(orca.get("sessionId") or orca.get("orca_session_id") or "").strip()
    if session_id:
        out["orca_session_id"] = session_id
    terminal_handle = str(orca.get("terminalHandle") or orca.get("orca_terminal_handle") or "").strip()
    if terminal_handle:
        out["orca_terminal_handle"] = terminal_handle
    dispatch_id = str(orca.get("dispatchId") or orca.get("orca_dispatch_id") or "").strip()
    if dispatch_id:
        out["orca_dispatch_id"] = dispatch_id
    data_dir = str(orca.get("dataDir") or orca.get("orca_data_dir") or "").strip()
    if data_dir and Path(data_dir) != default_orca_data_dir():
        out["orca_data_dir"] = data_dir
    return out


def lookup_orca_card_states(entries: Iterable[Mapping[str, Any]]) -> dict[str, OrcaCardState]:
    """Batch-resolve Orca card status for all ledger entries with Orca metadata (at most 1 DB open per data dir)."""
    by_dir: dict[Path, list[tuple[str, Mapping[str, Any]]]] = {}
    for entry in entries:
        if not (
            entry.get("orca_item")
            or entry.get("orca_dispatch_id")
            or entry.get("orca_terminal_handle")
            or entry.get("orca_session_id")
        ):
            continue
        profile = str(entry.get("profile_id") or "")
        tid = entry.get("tab_id")
        if tid is None:
            continue
        key = f"{profile}:{int(tid)}"
        raw_dir = str(entry.get("orca_data_dir") or "").strip()
        data_path = Path(raw_dir) if raw_dir else default_orca_data_dir()
        by_dir.setdefault(data_path, []).append((key, entry))

    results: dict[str, OrcaCardState] = {}
    for data_path, items in by_dir.items():
        items_con = _open_ro_sqlite(data_path / "bot-items.sqlite")
        if items_con is None:
            continue
        orch_con: sqlite3.Connection | None = None
        need_orch = any(
            not e.get("orca_item")
            and (e.get("orca_dispatch_id") or e.get("orca_terminal_handle") or e.get("orca_session_id"))
            for _, e in items
        )
        if need_orch:
            orch_con = _open_ro_sqlite(data_path / "orchestration.db")
        try:
            item_cache: dict[int, tuple[str, float] | None] = {}
            dispatch_cache: dict[str, tuple[int, str, float] | None] = {}
            chat_cache: dict[str, tuple[int, str, float] | None] = {}
            for key, entry in items:
                item_num = _parse_int(entry.get("orca_item"))
                dispatch_id = str(entry.get("orca_dispatch_id") or "").strip()
                if item_num:
                    if item_num not in item_cache:
                        try:
                            row = items_con.execute(
                                "SELECT status, COALESCE(closed_at, updated_at, 0) FROM items WHERE number = ?",
                                (item_num,),
                            ).fetchone()
                        except sqlite3.Error:
                            row = None
                        item_cache[item_num] = (str(row[0]), float(row[1] or 0) / 1000.0) if row else None
                    hit = item_cache[item_num]
                    if hit is not None:
                        status, closed_at = hit
                        results[key] = OrcaCardState(
                            item_number=item_num,
                            status=status,
                            closed_at=closed_at if status in CLOSED_ITEM_STATUSES else 0.0,
                            dispatch_id=dispatch_id,
                        )
                    continue

                if not dispatch_id and orch_con is not None:
                    dispatch_id = _resolve_dispatch_id(
                        orch_con,
                        str(entry.get("orca_terminal_handle") or "").strip(),
                        str(entry.get("orca_session_id") or "").strip(),
                    )
                if dispatch_id:
                    if dispatch_id not in dispatch_cache:
                        dispatch_cache[dispatch_id] = _resolve_item_for_dispatch(items_con, dispatch_id, orch_con)
                    hit_d = dispatch_cache[dispatch_id]
                    if hit_d is not None:
                        num, status, closed_at = hit_d
                        results[key] = OrcaCardState(
                            item_number=num,
                            status=status,
                            closed_at=closed_at if status in CLOSED_ITEM_STATUSES else 0.0,
                            dispatch_id=dispatch_id,
                        )
                        continue

                session_id = str(entry.get("orca_session_id") or "").strip()
                if session_id:
                    if session_id not in chat_cache:
                        chat_cache[session_id] = _resolve_dedicated_chat_item(items_con, session_id, open_only=False)
                    hit_c = chat_cache[session_id]
                    if hit_c is not None:
                        num, status, closed_at = hit_c
                        results[key] = OrcaCardState(
                            item_number=num,
                            status=status,
                            closed_at=closed_at if status in CLOSED_ITEM_STATUSES else 0.0,
                        )
        finally:
            items_con.close()
            if orch_con is not None:
                orch_con.close()
    return results


def _expand_descendant_dispatches(orch_con: sqlite3.Connection, seeds: set[str], *, max_rounds: int = 8) -> set[str]:
    all_ids = set(seeds)
    frontier = set(seeds)
    for _ in range(max_rounds):
        if not frontier:
            break
        placeholders = ",".join("?" for _ in frontier)
        params = tuple(frontier) * 3
        try:
            rows = orch_con.execute(
                f"SELECT id FROM dispatch_contexts WHERE retry_of_dispatch_id IN ({placeholders}) "
                f"OR follow_up_of_dispatch_id IN ({placeholders}) OR creator_dispatch_id IN ({placeholders})",
                params,
            ).fetchall()
        except sqlite3.Error:
            break
        nxt = {str(r[0]) for r in rows if r and r[0] and str(r[0]) not in all_ids}
        all_ids.update(nxt)
        frontier = nxt
    return all_ids


def resolve_item_match_keys(
    item_number: int,
    *,
    data_dirs: Iterable[Path] | None = None,
) -> tuple[set[str], set[str]]:
    """Return `(dispatch_ids, dedicated_chat_ids)` associated with Orca item `item_number`."""
    num = _parse_int(item_number)
    if not num:
        return set(), set()
    dirs = list(dict.fromkeys(data_dirs)) if data_dirs else [default_orca_data_dir()]
    dispatches: set[str] = set()
    chats: set[str] = set()
    for data_path in dirs:
        con = _open_ro_sqlite(data_path / "bot-items.sqlite")
        if con is None:
            continue
        local_dispatches: set[str] = set()
        try:
            row = con.execute("SELECT uid, chat_id FROM items WHERE number = ?", (num,)).fetchone()
            if not row:
                continue
            uid, chat_id = str(row[0]), str(row[1] or "")
            for (ref,) in con.execute(
                "SELECT ref FROM item_links WHERE item_uid = ? AND kind = 'dispatch'",
                (uid,),
            ):
                if ref:
                    local_dispatches.add(str(ref))
            if chat_id:
                cnt = con.execute("SELECT COUNT(*) FROM items WHERE chat_id = ?", (chat_id,)).fetchone()
                if cnt and int(cnt[0]) == 1:
                    chats.add(chat_id)
        except sqlite3.Error:
            continue
        finally:
            con.close()
        if local_dispatches:
            orch_con = _open_ro_sqlite(data_path / "orchestration.db")
            if orch_con is not None:
                try:
                    local_dispatches = _expand_descendant_dispatches(orch_con, local_dispatches)
                finally:
                    orch_con.close()
            dispatches.update(local_dispatches)
    return dispatches, chats
