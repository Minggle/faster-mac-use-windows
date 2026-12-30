# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Outbound MV3 Chrome extension WebSocket bridge, CDP/Page adapters, and upload/download streaming helpers."""

from __future__ import annotations

import base64
from collections import Counter
from contextvars import ContextVar
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import sys
import threading
import time
from typing import Any, Callable

from fmu.autofill_broker import Reflections
from fmu.browser_cdp import (
    _BROWSER_OPS_ERRORS,
    _preview_enabled,
    _url_matches_target,
    normalize_step_dict,
)
from fmu.browser_runtime_js import IN_PAGE_RUNTIME_JS, _FMU_RUNTIME_VERSION
from fmu.cli import DEFAULT_RUNTIME_SOCK, SHARED_RUNTIME_SOCK
from fmu.platform import get_platform_backend
from fmu.platform.base import RuntimeNotConnectedError
from fmu.prefs import get_profile_prefs
from fmu.request import has_form_steps, upload_paths
from fmu.sessions import peer_pid
from fmu.mac_engine import USER_STOPPED_ERROR, is_user_stopped

SHARED_BRIDGE_PORT = 19222
MAX_INLINE_UPLOAD_BYTES = 25 * 1024 * 1024

MAX_CHUNKED_UPLOAD_BYTES: int | None = None
UPLOAD_CHUNK_BYTES = 2 * 1024 * 1024
UPLOAD_STREAM_CHUNK_BYTES = 256 * 1024

# Also crosses the existing daemon's text error channel.
CREATE_OUTCOME_UNKNOWN = "Tab creation interrupted: outcome unknown after dispatch"


def _build_inline_files_payload(
    file_list: list[str],
    max_total_bytes: int = MAX_INLINE_UPLOAD_BYTES,
) -> tuple[list[dict[str, str]], str]:
    """Read local files into base64 File payloads; return (items, skip_reason) where skip_reason explains an empty result."""
    paths = [Path(str(f)).expanduser() for f in file_list]
    try:
        missing = next((p for p in paths if not p.is_file()), None)
        if missing is not None:
            return [], f"file not found: {missing}"
        total_bytes = sum(p.stat().st_size for p in paths)
        if total_bytes > max_total_bytes:
            return [], (
                f"{total_bytes / 1048576:.1f} MB across {len(paths)} file(s) exceeds the "
                f"{max_total_bytes / 1048576:.0f} MB inline cap; upload in smaller batches"
            )
        return [
            {
                "name": p.name,
                "type": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                "dataB64": base64.b64encode(p.read_bytes()).decode("ascii"),
            }
            for p in paths
        ], ""
    except OSError as exc:
        return [], f"cannot read upload file: {exc}"


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_DEFAULT_COLD_WAIT_S = 20.0


def _is_chrome_process_running() -> bool:
    """Fast, zero-focus check whether a Chrome browser process is currently running."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes as wt

            class _PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wt.DWORD),
                    ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", wt.LONG),
                    ("dwFlags", wt.DWORD),
                    ("szExeFile", wt.WCHAR * wt.MAX_PATH),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=False)
            k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
            k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
            k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            k32.Process32FirstW.restype = wt.BOOL
            k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
            k32.Process32NextW.restype = wt.BOOL
            k32.CloseHandle.argtypes = [wt.HANDLE]
            k32.CloseHandle.restype = wt.BOOL

            snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
            invalid = ctypes.c_void_p(-1).value
            if not snap or snap == invalid:
                return True
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                ok = bool(k32.Process32FirstW(snap, ctypes.byref(entry)))
                while ok:
                    name = str(entry.szExeFile or "").lower()
                    if name in ("chrome.exe", "chromium.exe", "chrome-beta.exe"):
                        return True
                    entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                    ok = bool(k32.Process32NextW(snap, ctypes.byref(entry)))
                return False
            finally:
                k32.CloseHandle(snap)
        if sys.platform == "darwin":
            import subprocess

            for proc_name in ("Google Chrome", "Google Chrome Canary", "Chromium"):
                res = subprocess.run(
                    ["pgrep", "-x", proc_name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                    check=False,
                )
                if res.returncode == 0:
                    return True
            return False
    except Exception:
        return True
    return True


def _call_build_inline_files_payload(file_list: list[str]) -> tuple[list[dict[str, str]], str]:
    be_mod = sys.modules.get("fmu.browser_engine")
    fn = getattr(be_mod, "_build_inline_files_payload", None) if be_mod is not None else None
    if callable(fn) and fn is not _build_inline_files_payload:
        return fn(file_list)
    return _build_inline_files_payload(file_list)


def _call_is_user_stopped() -> bool:
    be_mod = sys.modules.get("fmu.browser_engine")
    fn = getattr(be_mod, "is_user_stopped", None) if be_mod is not None else None
    if callable(fn) and fn is not is_user_stopped:
        return bool(fn())
    return bool(is_user_stopped())


def _prepare_extension_batch(
    request: dict[str, Any], page: _ExtensionPageAdapter | None = None,
) -> tuple[dict[str, Any], float]:
    """Normalize fused and standalone batches with the same wait budget."""
    batch = dict(request)
    if not _preview_enabled():
        batch["skipPreview"] = True
    from fmu.request import expect_wait_s

    wait_s = expect_wait_s(batch)
    steps: list[Any] = []
    for raw in batch.get("steps") or []:
        if not isinstance(raw, dict):
            steps.append(raw)
            continue
        step = normalize_step_dict(raw)
        op = str(step.get("op") or step.get("action") or "").lower()
        if op in ("waitfor", "wait_for", "waituntil"):
            ms = step.get("timeoutMs") or step.get("timeout") or step.get("ms") or 5000
            wait_s += max(0.2, float(ms) / 1000.0)
        elif op in ("wait", "sleep", "delay", "settle"):
            wait_s += max(0.0, float(step.get("ms") or 30) / 1000.0)
        files = upload_paths(step) if op == "upload" else step.get("files")
        if (
            page is not None and files and "inlineFiles" not in step and not batch.get("skipSnapshot")
            and page._bridge.allow_file_scheme_access_for_tab(page.chrome_tab_id) is not True
        ):
            paths = [files] if isinstance(files, (str, Path)) else files
            inline, skipped = _call_build_inline_files_payload([os.path.abspath(os.path.expanduser(str(f))) for f in paths])
            if inline:
                step = {**step, "inlineFiles": inline}
            elif skipped:
                step = {**step, "inlineSkipped": skipped}
        steps.append(step)
    if steps:
        batch["steps"] = steps
    return batch, wait_s


def _skip_summary(skipped: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "skipped": skipped,
        "skippedCount": len(skipped),
        "skippedCounts": dict(Counter(row["reason"] for row in skipped)),
    }


class _BridgeClient:
    """One connected MV3 Chrome extension WebSocket client (one Chrome profile)."""

    def __init__(self, client_id: str, sock: socket.socket) -> None:
        self.client_id = client_id
        self.sock = sock
        self.send_lock = threading.Lock()
        self.hello_info: dict[str, Any] = {}
        self.extension_origin = False
        self.autofills: dict[int, Reflections] = {}
        self.profile_id: str = ""
        self.sent_runtime_version: str = ""
        self.closed = False


_TAB_TARGETED_METHODS = frozenset(
    {
        "navigate",
        "goto",
        "evaluate",
        "executeBatch",
        "setInputFiles",
        "uploadFilesStream",
        "uploadFileChunk",
        "capturePreview",
        "captureClip",
        "setTabKeep",
        "setTabMuted",
        "startNetworkCapture",
        "stopNetworkCapture",
        "getCapturedNetwork",
        "cdpSubscribe",
        "cdpUnsubscribe",
        "humanizedClick",
        "recaptchaFrame",
        "cdp",
        "getTabInfo",
    }
)


class ExtensionWebSocketBridge:
    """RFC 6455 localhost WebSocket server for outbound MV3 extension bridges (multi-profile, 0 Chrome 144 modal popups)."""

    def __init__(
        self,
        preferred_port: int | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if preferred_port is None:
            shared = os.environ.get("FMU_RUNTIME_SOCK", SHARED_RUNTIME_SOCK) == SHARED_RUNTIME_SOCK
            preferred_port = int(os.environ.get("FMU_BRIDGE_PORT", SHARED_BRIDGE_PORT if shared else 0))
        self.preferred_port = preferred_port
        self.port: int = 0
        self.port_fallback_reason: str | None = None
        self.on_event = on_event
        self._srv_sock: socket.socket | None = None
        self._clients: dict[str, _BridgeClient] = {}
        self._next_client_seq = 1
        self._client_lock = threading.Lock()
        self._clients_cond = threading.Condition(self._client_lock)
        self._seen_profile_ids: set[str] = set()
        self._started_mono: float = time.monotonic()
        self._first_connect_mono: float = 0.0
        self._last_connected_mono: float = 0.0
        self._cold_wait_exhausted: bool = False
        self._last_cold_wait_s: float = 0.0
        self._route_lock = threading.Lock()
        self._tab_to_client: dict[int, str] = {}
        self._window_to_client: dict[int, str] = {}
        self._fallback_send_lock = threading.Lock()
        self._ready_event = threading.Event()
        self.recent_downloads: list[dict[str, Any]] = []
        self.recent_download_failures: list[dict[str, Any]] = []
        self._downloads_lock = threading.Lock()
        self._download_transfers: dict[str, dict[str, Any]] = {}
        self._upload_tokens_lock = threading.Lock()
        self._upload_tokens: dict[str, dict[str, Any]] = {}
        self._next_transfer_id = 1
        self._next_req_id = 1
        self._pending: dict[int, tuple[threading.Event, list[Any], str]] = {}
        self._pending_lock = threading.Lock()
        self._cdp_listeners: dict[int, list[Callable[[str, dict[str, Any]], None]]] = {}
        self._cdp_listeners_lock = threading.Lock()
        self._stopped = False
        self._start_server()

    def _start_server(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        get_platform_backend().browser_paths.configure_exclusive_tcp_socket(srv)
        bound = False
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                srv.bind(("127.0.0.1", self.preferred_port))
                bound = True
                break
            except OSError as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(0.04)
        if not bound:
            self.port_fallback_reason = str(last_err) if last_err else "address in use"
            srv.bind(("127.0.0.1", 0))
            srv.settimeout(1.0)
        srv.listen(8)
        self.port = int(srv.getsockname()[1])
        self._srv_sock = srv
        t = threading.Thread(target=self._accept_loop, name="fmu-ext-ws-bridge", daemon=True)
        t.start()

    def ensure_preferred_port(self) -> None:
        if not self.port_fallback_reason:
            return
        with self._client_lock:
            if self._stopped or self._clients or not self.port_fallback_reason:
                return
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                get_platform_backend().browser_paths.configure_exclusive_tcp_socket(srv)
                srv.bind(("127.0.0.1", self.preferred_port))
                srv.listen(8)
            except OSError:
                srv.close()
                return
            old_srv = self._srv_sock
            self._srv_sock = srv
            self.port = self.preferred_port
            self.port_fallback_reason = None
            if old_srv is not None:
                old_srv.close()
            threading.Thread(target=self._accept_loop, name="fmu-ext-ws-bridge", daemon=True).start()

    def _daemon_request(self, request: dict[str, Any], timeout: float) -> str:
        if sys.platform == "win32":
            ipc = get_platform_backend().make_runtime_ipc()
            if hasattr(ipc, "_read_endpoint"):
                if getattr(ipc, "discovery_file", None) is not None:
                    try:
                        disc = json.loads(ipc.discovery_file.read_text(encoding="utf-8"))
                        if isinstance(disc, dict) and int(disc.get("pid") or 0) == os.getpid():
                            raise ConnectionError("Local runtime owns this socket")
                    except (OSError, ValueError, TypeError):
                        pass
                try:
                    resp = ipc.request(request, timeout=timeout)
                    return str(resp.get("text") or "").strip()
                except (OSError, UnicodeError, RuntimeNotConnectedError) as exc:
                    if request.get("_bridgeRpc", {}).get("method") == "createBrowserTab":
                        raise RuntimeError(CREATE_OUTCOME_UNKNOWN) from exc
                    raise
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(timeout)
            conn.connect(os.environ.get("FMU_RUNTIME_SOCK", DEFAULT_RUNTIME_SOCK))
            if peer_pid(conn) == os.getpid():
                raise ConnectionError("Local runtime owns this socket")
            try:
                conn.sendall((json.dumps(request) + "\n").encode())
                try:
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                with conn.makefile("r", encoding="utf-8") as response:
                    return response.read().strip()
            except (OSError, UnicodeError) as exc:
                if request.get("_bridgeRpc", {}).get("method") == "createBrowserTab":
                    raise RuntimeError(CREATE_OUTCOME_UNKNOWN) from exc
                raise

    def daemon_bridge_status(self) -> bool | None:
        """Only a runtime reporting the actual bound port can own this bridge."""
        if not self.port_fallback_reason or self._stopped or self._ready_event.is_set():
            return None
        try:
            reply = self._daemon_request({"bridgeStatus": True}, 0.5)
        except (OSError, UnicodeError):
            return None
        match = re.match(r"# fmu-web bridge connected=(true|false) port=(\d+) ", reply)
        if not match or int(match[2]) != self.preferred_port:
            return None
        return match[1] == "true"

    def is_connected(self) -> bool:
        return self._ready_event.is_set() or self.daemon_bridge_status() is True

    def had_recent_connection(self, window_s: float = 30.0) -> bool:
        with self._client_lock:
            if self._clients:
                return True
            return self._last_connected_mono > 0.0 and (time.monotonic() - self._last_connected_mono) <= float(window_s)

    def connected_client_count(self) -> int:
        with self._client_lock:
            return len(self._clients)

    def _snapshot_clients(self) -> list[_BridgeClient]:
        with self._client_lock:
            return list(self._clients.values())

    def _get_client(self, client_id: str | None) -> _BridgeClient | None:
        if not client_id:
            return None
        with self._client_lock:
            return self._clients.get(client_id)

    def wait_connected(self, timeout: float = 2.0) -> bool:
        self.ensure_preferred_port()
        return self._ready_event.wait(timeout=timeout) or self.daemon_bridge_status() is True

    def _cold_wait_limit_s(self) -> float:
        raw = os.environ.get("FMU_BRIDGE_COLD_WAIT_S", "").strip()
        if not raw:
            return _DEFAULT_COLD_WAIT_S
        try:
            return max(0.0, float(raw))
        except ValueError:
            return _DEFAULT_COLD_WAIT_S

    def cold_wait_budget(
        self,
        *,
        fallback_timeout: float = 0.35,
        max_wait: float | None = None,
    ) -> tuple[float, bool]:
        """Return (timeout_s, is_cold_wait) for waiting on MV3 extension reconnection.

        During daemon cold start on the preferred port (e.g. 19222) while Chrome is
        running, an idle MV3 service worker may take up to one chrome.alarms cycle
        (~15-20s) to wake and reconnect. Wait up to the cold-start budget once instead
        of immediately failing as disconnected; wake instantaneously as soon as the
        extension connects.
        """
        if self.is_connected():
            return 0.0, False
        cap = None if max_wait is None else max(0.0, float(max_wait))
        cold_limit = self._cold_wait_limit_s()
        if (
            cold_limit > 0.0
            and self.preferred_port > 0
            and self.port == self.preferred_port
            and self._first_connect_mono == 0.0
            and not self._cold_wait_exhausted
        ):
            elapsed = max(0.0, time.monotonic() - self._started_mono)
            if elapsed < cold_limit + 5.0 and _is_chrome_process_running():
                remaining = max(min(cold_limit, 3.0), cold_limit - elapsed)
                if cap is not None:
                    remaining = min(remaining, cap)
                return remaining, True
        timeout_s = max(0.0, float(fallback_timeout))
        if cap is not None:
            timeout_s = min(timeout_s, cap)
        return timeout_s, False

    def wait_connected_if_cold(
        self,
        *,
        fallback_timeout: float = 0.35,
        max_wait: float | None = None,
    ) -> bool:
        self.ensure_preferred_port()
        if self.is_connected():
            return True
        timeout_s, is_cold = self.cold_wait_budget(
            fallback_timeout=fallback_timeout,
            max_wait=max_wait,
        )
        if timeout_s <= 0.0:
            return False
        t0 = time.monotonic()
        ok = self._ready_event.wait(timeout=timeout_s) and self.is_connected()
        if is_cold:
            self._last_cold_wait_s = round(time.monotonic() - t0, 2)
            if not ok and max_wait is None:
                self._cold_wait_exhausted = True
        return ok

    def _window_ids_by_client(self) -> dict[str, list[int]]:
        by_cid: dict[str, list[int]] = {}
        with self._route_lock:
            for wid, cid in self._window_to_client.items():
                by_cid.setdefault(cid, []).append(wid)
        for wids in by_cid.values():
            wids.sort()
        return by_cid

    @staticmethod
    def _profile_matches(client: _BridgeClient, selector: str, labels: dict[str, str]) -> bool:
        sel = str(selector or "").strip().lower()
        if not sel:
            return False
        pid = str(client.profile_id or "").strip().lower()
        cid = str(client.client_id or "").strip().lower()
        lbl = str(labels.get(client.profile_id, "") or "").strip().lower()
        if sel in (pid, cid) or (lbl and sel == lbl):
            return True
        if pid and len(sel) >= 6 and pid.startswith(sel):
            return True
        return False

    def _order_clients_default_first(
        self, clients: list[_BridgeClient]
    ) -> tuple[list[_BridgeClient], _BridgeClient | None, dict[str, str]]:
        if not clients:
            return [], None, {}
        default_sel, labels = get_profile_prefs()
        wids_by_cid = self._window_ids_by_client()

        def _sort_key(c: _BridgeClient) -> tuple[int, int, int, str]:
            is_cfg_default = 0 if (default_sel and self._profile_matches(c, default_sel, labels)) else 1
            wids = wids_by_cid.get(c.client_id) or []
            if not wids and isinstance(c.hello_info.get("windowIds"), list):
                wids = [int(w) for w in c.hello_info["windowIds"] if isinstance(w, int) and not isinstance(w, bool)]
            has_win = 0 if wids else 1
            min_wid = min(wids) if wids else 10**18
            return (is_cfg_default, has_win, min_wid, c.profile_id or c.client_id)

        ordered = sorted(clients, key=_sort_key)
        return ordered, ordered[0], labels

    def _should_wait_for_reconnect(self, clients: list[_BridgeClient], *, allow_cold_window: bool = True) -> bool:
        with self._client_lock:
            if len(self._seen_profile_ids) > len(clients):
                return True
            if (
                allow_cold_window
                and len(clients) == 1
                and self._first_connect_mono > 0
                and (time.monotonic() - self._first_connect_mono) < 2.5
            ):
                return True
            return False

    def _pick_default_client(
        self,
        clients: list[_BridgeClient],
        *,
        wait_for_configured_s: float = 0.0,
    ) -> _BridgeClient:
        default_sel, labels = get_profile_prefs()
        if wait_for_configured_s > 0 and default_sel:
            if not any(self._profile_matches(c, default_sel, labels) for c in clients) and self._should_wait_for_reconnect(clients):
                deadline = time.monotonic() + wait_for_configured_s
                while time.monotonic() < deadline and not self._stopped:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    with self._clients_cond:
                        self._clients_cond.wait(timeout=min(0.25, rem))
                    clients = self._snapshot_clients()
                    if any(self._profile_matches(c, default_sel, labels) for c in clients):
                        break
        _, default_client, _ = self._order_clients_default_first(clients)
        if default_client is None:
            raise ConnectionError("No MV3 extension connected to WebSocket bridge")
        return default_client

    def _resolve_client_for_profile(
        self,
        profile_sel: str,
        *,
        wait_reconnect_s: float = 2.0,
    ) -> _BridgeClient | None:
        sel = str(profile_sel or "").strip()
        if not sel:
            return None
        clients = self._snapshot_clients()
        if not clients:
            return None
        if sel.lower() == "default":
            return self._pick_default_client(clients, wait_for_configured_s=wait_reconnect_s)
        _, labels = get_profile_prefs()
        for c in clients:
            if self._profile_matches(c, sel, labels):
                return c
        if wait_reconnect_s > 0 and self._should_wait_for_reconnect(clients):
            deadline = time.monotonic() + wait_reconnect_s
            while time.monotonic() < deadline and not self._stopped:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                with self._clients_cond:
                    self._clients_cond.wait(timeout=min(0.25, rem))
                cur = self._snapshot_clients()
                _, labels = get_profile_prefs()
                for c in cur:
                    if self._profile_matches(c, sel, labels):
                        return c
        return None

    def get_status(self) -> dict[str, Any]:
        self.ensure_preferred_port()
        clients = self._snapshot_clients()
        connected = bool(clients) and self._ready_event.is_set()
        ordered, default_client, labels = self._order_clients_default_first(clients)
        wids_by_cid = self._window_ids_by_client()
        clients_info = []
        for c in ordered:
            info = {
                "clientId": c.client_id,
                **dict(c.hello_info),
                "windowIds": wids_by_cid.get(c.client_id, []),
                "isDefault": c is default_client,
            }
            lbl = labels.get(c.profile_id, "")
            if lbl:
                info["profileLabel"] = lbl
            clients_info.append(info)
        primary_hello = dict(default_client.hello_info) if default_client else {}
        return {
            "connected": connected,
            "port": self.port,
            "preferredPort": self.preferred_port,
            "wsUrl": f"ws://127.0.0.1:{self.preferred_port or self.port}/ext",
            "portFallbackReason": self.port_fallback_reason,
            "coldWaitedS": self._last_cold_wait_s if (not connected and self._last_cold_wait_s > 0) else 0.0,
            "client": primary_hello,
            "extensionBuild": primary_hello.get("extensionBuild", ""),
            "clientCount": len(ordered),
            "clients": clients_info,
        }

    def _accept_loop(self) -> None:
        listener = self._srv_sock
        while listener is not None and not self._stopped and listener is self._srv_sock:
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                self.ensure_preferred_port()
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client, args=(conn,), name="fmu-ext-ws-client", daemon=True
            ).start()

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("WebSocket closed")
            buf.extend(chunk)
        return bytes(buf)

    MAX_WS_FRAME_BYTES: int = 128 * 1024 * 1024

    @staticmethod
    def _unmask_ws_payload(raw_payload: bytes | bytearray, mask_key: bytes) -> bytes:
        n = len(raw_payload)
        if n == 0 or not mask_key:
            return bytes(raw_payload)
        buf = bytearray(raw_payload)
        mv = memoryview(buf)
        step = 65536
        if n >= step:
            mask_block_int = int.from_bytes(mask_key * (step // 4), "little")
            full_end = n - (n % step)
            for off in range(0, full_end, step):
                mv[off : off + step] = (
                    int.from_bytes(mv[off : off + step], "little") ^ mask_block_int
                ).to_bytes(step, "little")
        else:
            full_end = 0
        rem = n - full_end
        if rem > 0:
            rem_mask = (mask_key * ((rem + 3) // 4))[:rem]
            mv[full_end:n] = (
                int.from_bytes(mv[full_end:n], "little") ^ int.from_bytes(rem_mask, "little")
            ).to_bytes(rem, "little")
        return bytes(buf)

    def _read_ws_frame_raw(self, sock: socket.socket) -> tuple[bool, int, bytes]:
        hdr = self._recv_exact(sock, 2)
        fin = (hdr[0] & 0x80) != 0
        opcode = hdr[0] & 0x0F
        masked = (hdr[1] & 0x80) != 0
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(sock, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(sock, 8))[0]
        if length > self.MAX_WS_FRAME_BYTES:
            raise ValueError(
                f"WebSocket frame too large: {length} bytes (max {self.MAX_WS_FRAME_BYTES})"
            )
        mask_key = self._recv_exact(sock, 4) if masked else b""
        raw_payload = self._recv_exact(sock, length) if length > 0 else b""
        if masked and mask_key and length > 0:
            raw_payload = self._unmask_ws_payload(raw_payload, mask_key)
        return fin, opcode, raw_payload

    def _read_ws_message(
        self, sock: socket.socket, *, send_lock: threading.Lock | None = None
    ) -> tuple[int, bytes]:
        msg_opcode: int | None = None
        fragments: list[bytes] = []
        total_len = 0
        while True:
            fin, opcode, payload = self._read_ws_frame_raw(sock)
            if opcode >= 0x8:
                if opcode == 0x8:
                    return 0x8, b""
                if opcode == 0x9:
                    self._send_ws_frame(sock, payload, opcode=0xA, send_lock=send_lock)
                continue
            if opcode in (0x1, 0x2):
                if fin and not fragments:
                    return opcode, payload
                msg_opcode = opcode
                fragments = [payload]
                total_len = len(payload)
                if total_len > self.MAX_WS_FRAME_BYTES:
                    raise ValueError(
                        f"WebSocket message too large: {total_len} bytes (max {self.MAX_WS_FRAME_BYTES})"
                    )
                if fin:
                    return msg_opcode, b"".join(fragments)
            elif opcode == 0x0:
                total_len += len(payload)
                if total_len > self.MAX_WS_FRAME_BYTES:
                    raise ValueError(
                        f"WebSocket message too large: {total_len} bytes (max {self.MAX_WS_FRAME_BYTES})"
                    )
                fragments.append(payload)
                if fin:
                    return (msg_opcode if msg_opcode is not None else 0x1), b"".join(fragments)

    def _send_ws_frame(
        self,
        sock: socket.socket,
        payload: bytes,
        opcode: int = 0x1,
        *,
        send_lock: threading.Lock | None = None,
    ) -> None:
        header = bytearray([0x80 | (opcode & 0x0F)])
        n = len(payload)
        if n < 126:
            header.append(n)
        elif n <= 65535:
            header.append(126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", n))
        lock = send_lock if send_lock is not None else self._fallback_send_lock
        with lock:
            sock.sendall(bytes(header) + payload)

    @property
    def _sent_runtime_version(self) -> str:
        clients = self._snapshot_clients()
        if not clients:
            return ""
        first = clients[0].sent_runtime_version
        if not first:
            return ""
        if all(c.sent_runtime_version == first for c in clients):
            return first
        return ""

    @_sent_runtime_version.setter
    def _sent_runtime_version(self, value: str) -> None:
        val = str(value or "")
        for c in self._snapshot_clients():
            c.sent_runtime_version = val

    def needs_runtime_js(
        self,
        *,
        tab_id: int | None = None,
        window_id: int | None = None,
        runtime_version: str = _FMU_RUNTIME_VERSION,
    ) -> bool:
        target: _BridgeClient | None = None
        if tab_id is not None:
            with self._route_lock:
                cid = self._tab_to_client.get(int(tab_id))
            target = self._get_client(cid)
        if target is None and window_id is not None:
            with self._route_lock:
                cid = self._window_to_client.get(int(window_id))
            target = self._get_client(cid)
        if target is None:
            clients = self._snapshot_clients()
            if len(clients) == 1:
                target = clients[0]
            else:
                return True
        return target.sent_runtime_version != str(runtime_version)

    def invalidate_runtime_js(self, *, tab_id: int | None = None) -> None:
        if tab_id is not None:
            with self._route_lock:
                cid = self._tab_to_client.get(int(tab_id))
            target = self._get_client(cid)
            if target is not None:
                target.sent_runtime_version = ""
                return
        self._sent_runtime_version = ""

    @property
    def allow_file_scheme_access(self) -> bool | None:
        clients = self._snapshot_clients()
        for c in clients:
            val = c.hello_info.get("allowFileSchemeAccess")
            if isinstance(val, bool):
                return val
        return None

    def allow_file_scheme_access_for_tab(self, tab_id: int | None) -> bool | None:
        if tab_id is not None:
            with self._route_lock:
                cid = self._tab_to_client.get(int(tab_id))
            client = self._get_client(cid)
            if client is not None:
                val = client.hello_info.get("allowFileSchemeAccess")
                return val if isinstance(val, bool) else None
        return self.allow_file_scheme_access

    def register_upload_stream(self, path: Path, mime: str, ttl_s: float = 300.0) -> tuple[str, str]:
        now = time.monotonic()
        token = secrets.token_urlsafe(24)
        size = path.stat().st_size
        with self._upload_tokens_lock:
            expired = [k for k, v in self._upload_tokens.items() if float(v.get("expires", 0.0)) < now]
            for k in expired:
                self._upload_tokens.pop(k, None)
            self._upload_tokens[token] = {
                "path": path,
                "mime": mime or "application/octet-stream",
                "size": size,
                "expires": now + ttl_s,
            }
        return token, f"http://127.0.0.1:{self.port}/fmu-upload/{token}"

    def unregister_upload_stream(self, token: str) -> None:
        with self._upload_tokens_lock:
            self._upload_tokens.pop(token, None)

    def _handle_upload_stream_http(self, conn: socket.socket, method: str, path_only: str) -> None:
        try:
            token = path_only[len("/fmu-upload/") :]
            if not token or "/" in token or ".." in token:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            now = time.monotonic()
            if method == "OPTIONS":
                with self._upload_tokens_lock:
                    entry = self._upload_tokens.get(token)
                    valid = entry is not None and float(entry.get("expires", 0.0)) >= now
                if not valid:
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    return
                conn.sendall(
                    (
                        "HTTP/1.1 204 No Content\r\n"
                        "Access-Control-Allow-Origin: *\r\n"
                        "Access-Control-Allow-Methods: GET, OPTIONS\r\n"
                        "Access-Control-Allow-Headers: *\r\n"
                        "Access-Control-Allow-Private-Network: true\r\n"
                        "Content-Length: 0\r\n"
                        "Connection: close\r\n\r\n"
                    ).encode("ascii")
                )
                return
            if method != "GET":
                conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            with self._upload_tokens_lock:
                entry = self._upload_tokens.pop(token, None)
            if entry is None or float(entry.get("expires", 0.0)) < now:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            file_path = Path(entry["path"])
            if not file_path.is_file():
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            size = file_path.stat().st_size
            mime = str(entry.get("mime") or "application/octet-stream").replace("\r", "").replace("\n", "")
            conn.settimeout(60.0)
            hdr = (
                "HTTP/1.1 200 OK\r\n"
                f"Content-Type: {mime}\r\n"
                f"Content-Length: {size}\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                "Access-Control-Allow-Private-Network: true\r\n"
                "Cache-Control: no-store\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            conn.sendall(hdr)
            with file_path.open("rb") as fp:
                while True:
                    chunk = fp.read(UPLOAD_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    conn.sendall(chunk)
        except _BROWSER_OPS_ERRORS:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _record_routes(self, client_id: str, *, tab_id: Any = None, window_id: Any = None) -> None:
        tid_i: int | None = None
        wid_i: int | None = None
        if tab_id is not None and not isinstance(tab_id, bool):
            try:
                tid_i = int(tab_id)
            except (TypeError, ValueError):
                tid_i = None
        if window_id is not None and not isinstance(window_id, bool):
            try:
                wid_i = int(window_id)
            except (TypeError, ValueError):
                wid_i = None
        if tid_i is None and wid_i is None:
            return
        with self._route_lock:
            if tid_i is not None:
                self._tab_to_client[tid_i] = client_id
            if wid_i is not None:
                self._window_to_client[wid_i] = client_id

    def _record_tabs_routes(self, client_id: str, tabs: list[Any]) -> None:
        with self._route_lock:
            for t in tabs:
                if not isinstance(t, dict):
                    continue
                raw_tid = t.get("tabId")
                if raw_tid is not None and not isinstance(raw_tid, bool):
                    try:
                        self._tab_to_client[int(raw_tid)] = client_id
                    except (TypeError, ValueError):
                        pass
                raw_wid = t.get("windowId")
                if raw_wid is not None and not isinstance(raw_wid, bool):
                    try:
                        self._window_to_client[int(raw_wid)] = client_id
                    except (TypeError, ValueError):
                        pass

    def _drop_tab_route(self, tab_id: Any, *, only_client_id: str | None = None) -> None:
        if tab_id is None or isinstance(tab_id, bool):
            return
        try:
            tid_i = int(tab_id)
        except (TypeError, ValueError):
            return
        with self._route_lock:
            if only_client_id is None or self._tab_to_client.get(tid_i) == only_client_id:
                self._tab_to_client.pop(tid_i, None)

    def _handle_client(self, conn: socket.socket) -> None:
        client: _BridgeClient | None = None
        try:
            conn.settimeout(10.0)
            req_bytes = b""
            while b"\r\n\r\n" not in req_bytes and len(req_bytes) < 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    conn.close()
                    return
                req_bytes += chunk
            header_text = req_bytes.decode("utf-8", errors="replace")
            first_line = header_text.split("\r\n", 1)[0]
            req_parts = first_line.split(" ", 2)
            if len(req_parts) >= 2:
                req_method = req_parts[0].upper()
                req_path = req_parts[1].split("?", 1)[0]
                if req_path.startswith("/fmu-upload/"):
                    self._handle_upload_stream_http(conn, req_method, req_path)
                    return
            key_match = re.search(r"(?i)^Sec-WebSocket-Key:\s*(.+?)\s*$", header_text, re.M)
            if not key_match:
                conn.close()
                return
            ws_key = key_match.group(1).strip()
            accept_val = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept_val}\r\n\r\n"
            )
            conn.sendall(resp.encode("ascii"))

            with self._client_lock:
                client_id = f"c{self._next_client_seq}"
                self._next_client_seq += 1
            client = _BridgeClient(client_id, conn)
            client.extension_origin = bool(re.search(
                r"^Origin:[ \t]*chrome-extension://[a-p]{32}\r?$", header_text, re.I | re.M
            ))

            while not self._stopped:
                opcode, data = self._read_ws_message(conn, send_lock=client.send_lock)
                if opcode == 0x8:  # Close
                    break
                if opcode == 0x1:  # Text
                    try:
                        msg = json.loads(data.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    msg_type = msg.get("type")
                    if msg_type == "hello":
                        conn.settimeout(None)
                        client.hello_info = msg
                        client.profile_id = str(msg.get("profileId") or "").strip()
                        raw_wids = msg.get("windowIds")
                        if isinstance(raw_wids, list):
                            with self._route_lock:
                                for raw_w in raw_wids:
                                    if raw_w is not None and not isinstance(raw_w, bool):
                                        try:
                                            self._window_to_client[int(raw_w)] = client.client_id
                                        except (TypeError, ValueError):
                                            pass
                        # Publish only after the profile and its routes are known.
                        stale_dups: list[_BridgeClient] = []
                        with self._client_lock:
                            if self._stopped or client.closed:
                                break
                            if not self._clients:
                                self._first_connect_mono = time.monotonic()
                            if client.profile_id:
                                self._seen_profile_ids.add(client.profile_id)
                                for other_id, other in list(self._clients.items()):
                                    if other is not client and other.profile_id == client.profile_id:
                                        stale_dups.append(other)
                                        self._clients.pop(other_id)
                                        other.closed = True
                            self._clients[client_id] = client
                            self._last_connected_mono = time.monotonic()
                            self._ready_event.set()
                            self._clients_cond.notify_all()
                        for dup in stale_dups:
                            try:
                                dup.sock.close()
                            except OSError:
                                pass
                        if msg.get("wantsBridgeConfig"):
                            cfg = {
                                "type": "bridgeConfig",
                                "promptForDownload": self._is_prompt_for_download_enabled(),
                            }
                            try:
                                self._send_ws_frame(
                                    conn,
                                    json.dumps(cfg).encode("utf-8"),
                                    opcode=0x1,
                                    send_lock=client.send_lock,
                                )
                            except OSError:
                                pass
                        continue
                    mask = client.autofills.get(msg.get("tabId"))
                    if mask:
                        msg = mask.mask(msg)
                        if msg_type == "tabRemoved":
                            client.autofills.pop(msg["tabId"], None)
                    if msg_type == "agentDownloadFailed":
                        rec = {
                            "filename": str(msg.get("filename") or ""),
                            "url": str(msg.get("url") or ""),
                            "tabId": msg.get("tabId"),
                            "reason": str(msg.get("reason") or "capture_failed"),
                            "failedAt": time.time(),
                        }
                        with self._downloads_lock:
                            self.recent_download_failures.append(rec)
                            if len(self.recent_download_failures) > 20:
                                del self.recent_download_failures[:-20]
                        continue
                    if msg_type == "saveAgentDownload":
                        self._handle_save_agent_download(conn, msg, send_lock=client.send_lock)
                        continue
                    if msg_type == "saveAgentDownloadStart":
                        self._handle_save_agent_download_start(conn, msg, send_lock=client.send_lock)
                        continue
                    if msg_type == "saveAgentDownloadChunk":
                        self._handle_save_agent_download_chunk(conn, msg, send_lock=client.send_lock)
                        continue
                    if msg_type == "saveAgentDownloadEnd":
                        self._handle_save_agent_download_end(conn, msg, send_lock=client.send_lock)
                        continue
                    if msg_type == "cdpEvent":
                        tid_raw = msg.get("tabId")
                        cdp_method = msg.get("method")
                        if tid_raw is not None and isinstance(cdp_method, str):
                            with self._cdp_listeners_lock:
                                listeners = list(self._cdp_listeners.get(int(tid_raw), ()))
                            ev_params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                            for cb in listeners:
                                try:
                                    cb(cdp_method, ev_params)
                                except OSError:
                                    pass
                        continue
                    if msg_type == "tabRemoved":
                        self._drop_tab_route(msg.get("tabId"), only_client_id=client.client_id)
                    elif msg_type == "tabReplaced":
                        old_id, new_id = msg["oldTabId"], msg["newTabId"]
                        with self._route_lock:
                            if self._tab_to_client.get(old_id) == client.client_id:
                                del self._tab_to_client[old_id]
                            self._tab_to_client[new_id] = client.client_id
                    elif msg_type == "tabClaimed":
                        self._record_routes(client.client_id, tab_id=msg["tabId"], window_id=msg.get("windowId"))
                    elif msg_type == "tabsReaped" and isinstance(msg.get("tabs"), list):
                        for t_rec in msg["tabs"]:
                            if isinstance(t_rec, dict):
                                t_rec["profileId"] = client.profile_id
                                self._drop_tab_route(t_rec.get("tabId"), only_client_id=client.client_id)
                    if msg_type and self.on_event is not None:
                        try:
                            self.on_event({**msg, "profileId": client.profile_id})
                        except _BROWSER_OPS_ERRORS:
                            pass
                        continue
                    req_id = msg.get("id")
                    if req_id is not None:
                        with self._pending_lock:
                            waiter = self._pending.get(int(req_id))
                            if not waiter or waiter[2] != client.client_id:
                                continue
                            self._pending.pop(int(req_id))
                        ev, box, _target_cid = waiter
                        box.append(msg.get("result"))
                        box.append(msg.get("error"))
                        ev.set()
        except _BROWSER_OPS_ERRORS:
            pass
        finally:
            self._cleanup_abandoned_download_transfers(conn)
            if client is not None:
                cid = client.client_id
                client.closed = True
                with self._client_lock:
                    if self._clients.get(cid) is client:
                        self._clients.pop(cid, None)
                    self._last_connected_mono = time.monotonic()
                    if not self._clients:
                        self._ready_event.clear()
                    self._clients_cond.notify_all()
                with self._route_lock:
                    stale_tabs = [tid for tid, owner in self._tab_to_client.items() if owner == cid]
                    for tid in stale_tabs:
                        self._tab_to_client.pop(tid, None)
                    stale_wins = [wid for wid, owner in self._window_to_client.items() if owner == cid]
                    for wid in stale_wins:
                        self._window_to_client.pop(wid, None)
                with self._pending_lock:
                    for req_k, (ev, box, target_cid) in list(self._pending.items()):
                        if target_cid == cid:
                            if not box:
                                box.extend([None, "Extension WebSocket disconnected"])
                            ev.set()
                            self._pending.pop(req_k, None)
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _is_prompt_for_download_enabled() -> bool:
        env_flag = os.environ.get("FMU_PROMPT_FOR_DOWNLOAD", "").strip().lower()
        if env_flag in ("1", "true", "yes", "on"):
            return True
        if env_flag in ("0", "false", "no", "off"):
            return False
        if os.environ.get("FMU_DOWNLOAD_DIR", "").strip():
            return False
        chrome_dir = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
        candidates = [chrome_dir / "Default" / "Preferences"]
        try:
            if chrome_dir.is_dir():
                for child in sorted(chrome_dir.iterdir()):
                    if child.is_dir() and child.name.startswith("Profile "):
                        candidates.append(child / "Preferences")
        except OSError:
            pass
        for prefs_path in candidates:
            try:
                if prefs_path.is_file():
                    prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                    if bool(((prefs.get("download") or {}).get("prompt_for_download"))):
                        return True
            except (OSError, json.JSONDecodeError):
                continue
        return False

    @staticmethod
    def _resolve_download_dir() -> Path:
        env_dir = os.environ.get("FMU_DOWNLOAD_DIR", "").strip()
        if env_dir:
            p = Path(env_dir).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            return p
        paths = get_platform_backend().browser_paths
        for browser_name in ("chrome", "edge"):
            prefs_path = paths.find_browser_preferences(browser_name)
            try:
                if prefs_path and prefs_path.is_file():
                    prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
                    default_dir = str(((prefs.get("download") or {}).get("default_directory")) or "").strip()
                    if default_dir:
                        cand = Path(default_dir).expanduser()
                        if cand.is_dir():
                            return cand
            except (OSError, json.JSONDecodeError):
                continue
        fallback = Path.home() / "Downloads"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    @staticmethod
    def _sanitize_download_filename(raw_name: str) -> str:
        return get_platform_backend().browser_paths.sanitize_download_filename(raw_name)

    def _handle_save_agent_download(
        self, conn: socket.socket, msg: dict[str, Any], *, send_lock: threading.Lock | None = None
    ) -> None:
        req_id = msg.get("reqId")
        max_bytes = 50 * 1024 * 1024
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        try:
            b64 = msg.get("dataBase64")
            if not isinstance(b64, str):
                raise ValueError("missing dataBase64")
            raw = base64.b64decode(b64.encode("ascii"), validate=False)
            if len(raw) > max_bytes:
                raise ValueError(f"download exceeds {max_bytes} byte limit")
            dl_dir = self._resolve_download_dir()
            name = self._sanitize_download_filename(str(msg.get("filename") or "download"))
            stem, suffix = os.path.splitext(name)
            dest: Path | None = None
            for idx in range(1000):
                cand_name = name if idx == 0 else f"{stem} ({idx}){suffix}"
                cand = dl_dir / cand_name
                try:
                    fd = os.open(str(cand), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    try:
                        self._write_all(fd, raw)
                    finally:
                        os.close(fd)
                    dest = cand
                    break
                except FileExistsError:
                    continue
            if dest is None:
                raise OSError("could not allocate unique download filename")
            rec = {
                "path": str(dest),
                "filename": dest.name,
                "url": str(msg.get("url") or ""),
                "tabId": msg.get("tabId"),
                "bytes": len(raw),
                "savedAt": time.time(),
            }
            with self._downloads_lock:
                self.recent_downloads.append(rec)
                if len(self.recent_downloads) > 20:
                    del self.recent_downloads[:-20]
            ack = {
                "type": "saveAgentDownloadAck",
                "reqId": req_id,
                "ok": True,
                "path": str(dest),
                "filename": dest.name,
                "bytes": len(raw),
            }
        except (OSError, ValueError) as exc:
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1, send_lock=send_lock)
        except OSError:
            pass

    @staticmethod
    def _write_all(fd: int, data: bytes) -> None:
        view = memoryview(data)
        total = 0
        while total < len(view):
            written = os.write(fd, view[total:])
            if written <= 0:
                raise OSError("short write while saving download")
            total += written

    def _cleanup_abandoned_download_transfers(self, conn: socket.socket) -> None:
        with self._downloads_lock:
            stale = [tid for tid, tr in self._download_transfers.items() if tr.get("conn") is conn]
            dropped = [self._download_transfers.pop(tid) for tid in stale]
        for tr in dropped:
            fd = tr.get("fd")
            if isinstance(fd, int):
                try:
                    os.close(fd)
                except OSError:
                    pass
            tmp_path = tr.get("tmp_path")
            if isinstance(tmp_path, Path):
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _handle_save_agent_download_start(
        self, conn: socket.socket, msg: dict[str, Any], *, send_lock: threading.Lock | None = None
    ) -> None:
        req_id = msg.get("reqId")
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        try:
            dl_dir = self._resolve_download_dir()
            name = self._sanitize_download_filename(str(msg.get("filename") or "download"))
            with self._downloads_lock:
                tid = f"dl-{self._next_transfer_id}"
                self._next_transfer_id += 1
            tmp_path = dl_dir / f".fmu-{os.getpid()}-{tid}-{int(time.time() * 1000)}.part"
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            tr = {
                "conn": conn,
                "fd": fd,
                "tmp_path": tmp_path,
                "dl_dir": dl_dir,
                "filename": name,
                "url": str(msg.get("url") or ""),
                "tabId": msg.get("tabId"),
                "bytes": 0,
                "max_bytes": 2 * 1024 * 1024 * 1024,
            }
            with self._downloads_lock:
                self._download_transfers[tid] = tr
            ack = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": True, "transferId": tid}
        except (OSError, ValueError) as exc:
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1, send_lock=send_lock)
        except OSError:
            pass

    def _handle_save_agent_download_chunk(
        self, conn: socket.socket, msg: dict[str, Any], *, send_lock: threading.Lock | None = None
    ) -> None:
        req_id = msg.get("reqId")
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        tid = str(msg.get("transferId") or "")
        try:
            with self._downloads_lock:
                tr = self._download_transfers.get(tid)
            if not tr:
                raise ValueError(f"unknown download transferId: {tid}")
            b64 = msg.get("dataBase64")
            if not isinstance(b64, str):
                raise ValueError("missing dataBase64")
            raw = base64.b64decode(b64.encode("ascii"), validate=False) if b64 else b""
            if tr["bytes"] + len(raw) > tr["max_bytes"]:
                raise ValueError(f"download exceeds {tr['max_bytes']} byte limit")
            if raw:
                self._write_all(tr["fd"], raw)
                tr["bytes"] += len(raw)
            ack = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": True, "bytes": tr["bytes"]}
        except (OSError, ValueError) as exc:
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1, send_lock=send_lock)
        except OSError:
            pass

    def _handle_save_agent_download_end(
        self, conn: socket.socket, msg: dict[str, Any], *, send_lock: threading.Lock | None = None
    ) -> None:
        req_id = msg.get("reqId")
        ack: dict[str, Any] = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": False}
        tid = str(msg.get("transferId") or "")
        abort = bool(msg.get("abort"))
        with self._downloads_lock:
            tr = self._download_transfers.pop(tid, None)
        try:
            if not tr:
                raise ValueError(f"unknown download transferId: {tid}")
            fd = tr.get("fd")
            tmp_path: Path = tr["tmp_path"]
            try:
                if isinstance(fd, int):
                    os.close(fd)
            finally:
                tr["fd"] = None
            if abort:
                tmp_path.unlink(missing_ok=True)
                ack = {"type": "saveAgentDownloadAck", "reqId": req_id, "ok": True, "aborted": True}
            else:
                dl_dir: Path = tr["dl_dir"]
                name: str = tr["filename"]
                stem, suffix = os.path.splitext(name)
                dest: Path | None = None
                for idx in range(1000):
                    cand_name = name if idx == 0 else f"{stem} ({idx}){suffix}"
                    cand = dl_dir / cand_name
                    try:
                        os.link(str(tmp_path), str(cand))
                        tmp_path.unlink(missing_ok=True)
                        dest = cand
                        break
                    except FileExistsError:
                        continue
                if dest is None:
                    tmp_path.unlink(missing_ok=True)
                    raise OSError("could not allocate unique download filename")
                rec = {
                    "path": str(dest),
                    "filename": dest.name,
                    "url": tr["url"],
                    "tabId": tr["tabId"],
                    "bytes": tr["bytes"],
                    "savedAt": time.time(),
                }
                with self._downloads_lock:
                    self.recent_downloads.append(rec)
                    if len(self.recent_downloads) > 20:
                        del self.recent_downloads[:-20]
                ack = {
                    "type": "saveAgentDownloadAck",
                    "reqId": req_id,
                    "ok": True,
                    "path": str(dest),
                    "filename": dest.name,
                    "bytes": tr["bytes"],
                }
        except (OSError, ValueError) as exc:
            if tr and isinstance(tr.get("tmp_path"), Path):
                try:
                    tr["tmp_path"].unlink(missing_ok=True)
                except OSError:
                    pass
            ack["error"] = str(exc)
        try:
            self._send_ws_frame(conn, json.dumps(ack).encode("utf-8"), opcode=0x1, send_lock=send_lock)
        except OSError:
            pass

    @staticmethod
    def _as_int_or_none(val: Any) -> int | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    def _call_rpc_on_client(
        self,
        client: _BridgeClient,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 10.0,
        *,
        check_stopped: bool = True,
    ) -> Any:
        if client.closed:
            raise ConnectionError("Extension WebSocket disconnected")
        send_params = dict(params) if params else {}
        tab_id = send_params.get("tabId")
        if method == "autofill" and send_params.get("values"):
            mask = client.autofills.setdefault(tab_id, Reflections())
            values = send_params["values"]
            mask.add(values)
            digits = [v for v, t in zip(values, send_params["targets"]) if t["field"] == "code"]
            if len(digits) > 1:
                mask.add(["".join(digits)])
        mask = client.autofills.get(tab_id)
        if mask and method == "executeBatch":
            send_params["skipPreview"] = True
        if "ledgerClaims" in send_params:
            send_params["ledgerClaims"] = [
                row for row in send_params["ledgerClaims"] if (row.get("profileId") or "") == client.profile_id
            ]
        if method in ("executeBatch", "createBrowserTab"):
            batch = send_params if method == "executeBatch" else send_params.get("batchReq") or {}
            steps = batch.get("guardedSteps") or batch.get("steps") or []
            if (batch.get("formTarget") or has_form_steps(steps)) and not client.hello_info.get("formTargets"):
                raise RuntimeError("Extension lacks form target binding. Refresh and reload when idle.")
        rt_ver = str(send_params.get("runtimeVersion") or "")
        wants_rt = (
            bool(rt_ver)
            and (method == "executeBatch" or (method == "createBrowserTab" and isinstance(send_params.get("batchReq"), dict)))
        )
        if wants_rt and client.sent_runtime_version != rt_ver and "runtimeJs" not in send_params:
            send_params["runtimeJs"] = IN_PAGE_RUNTIME_JS
        with self._pending_lock:
            req_id = self._next_req_id
            self._next_req_id += 1
            ev = threading.Event()
            box: list[Any] = []
            self._pending[req_id] = (ev, box, client.client_id)
        payload = json.dumps({"id": req_id, "method": method, "params": send_params}).encode("utf-8")
        try:
            self._send_ws_frame(client.sock, payload, opcode=0x1, send_lock=client.send_lock)
        except OSError as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            if method == "createBrowserTab":
                # sendall cannot tell us whether the peer received the frame.
                raise RuntimeError(CREATE_OUTCOME_UNKNOWN) from exc
            raise ConnectionError(f"Failed sending to extension bridge: {exc}") from exc
        deadline = time.monotonic() + timeout
        while True:
            if check_stopped and _call_is_user_stopped():
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                raise RuntimeError(USER_STOPPED_ERROR)
            rem = deadline - time.monotonic()
            if rem <= 0:
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                if method == "createBrowserTab":
                    raise RuntimeError(f"{CREATE_OUTCOME_UNKNOWN} (timed out after {timeout}s)")
                raise TimeoutError(f"Extension bridge RPC '{method}' timed out after {timeout}s")
            if ev.wait(timeout=min(0.05, rem)):
                break
        if mask and method != "autofill":
            box = mask.mask(box)
        if len(box) >= 2 and box[1]:
            err_str = str(box[1])
            if method == "createBrowserTab" and err_str == "Extension WebSocket disconnected":
                raise RuntimeError(f"{CREATE_OUTCOME_UNKNOWN} ({err_str})")
            if wants_rt and "No runtimeJs available" in err_str:
                client.sent_runtime_version = ""
            raise RuntimeError(err_str)
        res = box[0] if box else None
        if method == "autofill" and isinstance(res, dict):
            res["clientId"] = client.client_id
        if wants_rt:
            if method == "executeBatch":
                client.sent_runtime_version = rt_ver
            elif isinstance(res, dict):
                if "batchResult" in res:
                    client.sent_runtime_version = rt_ver
                elif isinstance(res.get("batchError"), str) and "No runtimeJs available" in res["batchError"]:
                    client.sent_runtime_version = ""
        if method == "sweepTabs" and isinstance(res, dict) and isinstance(res.get("tabs"), list):
            # A successful empty query is evidence too. Failed profiles never enter this list.
            res["sweptProfiles"] = [client.profile_id]
        if method == "closeTab" and isinstance(res, dict) and res.get("closed") and "tabId" in send_params:
            # The close reply is authoritative even if onRemoved was lost during reconnect.
            self._drop_tab_route(send_params["tabId"], only_client_id=client.client_id)
            if self.on_event is not None:
                self.on_event({"type": "tabRemoved", "profileId": client.profile_id, "tabId": send_params["tabId"]})
        if method == "createBrowserTab" and isinstance(res, dict) and (res.get("recycleToken") or res.get("recycleGuard")):
            # Finish the handoff on this connection, even when profiles share tab IDs.
            res["recycleClient"] = client.client_id
        if isinstance(res, dict) and client.profile_id:
            if method in ("createBrowserTab", "getTab", "getTabInfo", "reopenTab"):
                res["profileId"] = client.profile_id
            if method in ("sweepTabs", "reapAgentTabs", "restoreTabClaims", "listTabs", "closeAgentTabs"):
                for field in ("tabs", "reapedTabs", "closedTabs", "skipped", "protectedTabs"):
                    for row in res.get(field) or []:
                        row["profileId"] = client.profile_id
        return res

    def _record_result_routes(self, client_id: str, method: str, res: Any) -> None:
        if not isinstance(res, dict):
            return
        if method in ("listTabs", "sweepTabs") and isinstance(res.get("tabs"), list):
            self._record_tabs_routes(client_id, res["tabs"])
        if method in ("sweepTabs", "reapAgentTabs") and not res.get("dryRun") and isinstance(res.get("reapedTabs"), list):
            for rec in res["reapedTabs"]:
                if isinstance(rec, dict):
                    self._drop_tab_route(rec.get("tabId"), only_client_id=client_id)
        if method in ("createBrowserTab", "getTab", "getTabInfo", "reopenTab"):
            if res.get("found") is False:
                return
            self._record_routes(client_id, tab_id=res.get("tabId"), window_id=res.get("windowId"))
        if method == "closeAgentTabs" and isinstance(res.get("tabIds"), list):
            for tid in res["tabIds"]:
                self._drop_tab_route(tid, only_client_id=client_id)

    def _fan_out_clients(
        self,
        clients: list[_BridgeClient],
        method: str,
        params: dict[str, Any] | None,
        timeout: float,
        *,
        check_stopped: bool = True,
    ) -> list[tuple[_BridgeClient, Any, Exception | None]]:
        if len(clients) == 1:
            c = clients[0]
            try:
                return [(c, self._call_rpc_on_client(c, method, params, timeout, check_stopped=check_stopped), None)]
            except Exception as exc:
                return [(c, None, exc)]
        results: list[tuple[_BridgeClient, Any, Exception | None] | None] = [None] * len(clients)

        def _worker(idx: int, c: _BridgeClient) -> None:
            try:
                val = self._call_rpc_on_client(c, method, params, timeout, check_stopped=check_stopped)
                results[idx] = (c, val, None)
            except Exception as exc:
                results[idx] = (c, None, exc)

        threads: list[threading.Thread] = []
        for idx, c in enumerate(clients):
            t = threading.Thread(target=_worker, args=(idx, c), name=f"fmu-rpc-{c.client_id}", daemon=True)
            t.start()
            threads.append(t)
        deadline = time.monotonic() + timeout + 0.5
        for t in threads:
            rem = max(0.05, deadline - time.monotonic())
            t.join(timeout=rem)
        out: list[tuple[_BridgeClient, Any, Exception | None]] = []
        for idx, c in enumerate(clients):
            item = results[idx]
            if item is None:
                out.append((c, None, TimeoutError(f"Extension bridge RPC '{method}' timed out after {timeout}s")))
            else:
                out.append(item)
        return out

    def _refresh_routes(
        self,
        timeout: float = 3.0,
        *,
        check_stopped: bool = False,
    ) -> list[tuple[_BridgeClient, dict[str, Any]]]:
        clients = self._snapshot_clients()
        if not clients:
            return []
        discovered: list[tuple[_BridgeClient, dict[str, Any]]] = []
        for client, res, err in self._fan_out_clients(
            clients, "listTabs", {"includeInternal": True}, min(timeout, 3.0), check_stopped=check_stopped
        ):
            if err is not None or not isinstance(res, dict):
                continue
            tabs = res.get("tabs")
            if isinstance(tabs, list):
                self._record_tabs_routes(client.client_id, tabs)
                for t in tabs:
                    if isinstance(t, dict):
                        discovered.append((client, t))
        return discovered

    def _resolve_client_for_tab(
        self,
        tab_id: int,
        *,
        timeout: float = 3.0,
        check_stopped: bool = False,
        wait_reconnect_s: float = 2.0,
    ) -> _BridgeClient | None:
        with self._route_lock:
            cid = self._tab_to_client.get(tab_id)
        client = self._get_client(cid)
        if client is not None:
            return client
        self._refresh_routes(timeout=timeout, check_stopped=check_stopped)
        with self._route_lock:
            cid = self._tab_to_client.get(tab_id)
        client = self._get_client(cid)
        if client is not None:
            return client
        if wait_reconnect_s > 0 and self._should_wait_for_reconnect(self._snapshot_clients()):
            deadline = time.monotonic() + wait_reconnect_s
            seen_ids = {c.client_id for c in self._snapshot_clients()}
            while time.monotonic() < deadline and not self._stopped:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                with self._clients_cond:
                    self._clients_cond.wait(timeout=min(0.25, rem))
                cur_clients = self._snapshot_clients()
                cur_ids = {c.client_id for c in cur_clients}
                if cur_ids - seen_ids:
                    seen_ids = cur_ids
                    self._refresh_routes(timeout=min(timeout, 2.0), check_stopped=check_stopped)
                    with self._route_lock:
                        cid = self._tab_to_client.get(tab_id)
                    client = self._get_client(cid)
                    if client is not None:
                        return client
        return None

    def _resolve_client_for_window(
        self,
        window_id: int,
        *,
        timeout: float = 3.0,
        check_stopped: bool = False,
        wait_reconnect_s: float = 2.0,
    ) -> _BridgeClient | None:
        with self._route_lock:
            cid = self._window_to_client.get(window_id)
        client = self._get_client(cid)
        if client is not None:
            return client
        self._refresh_routes(timeout=timeout, check_stopped=check_stopped)
        with self._route_lock:
            cid = self._window_to_client.get(window_id)
        client = self._get_client(cid)
        if client is not None:
            return client
        if wait_reconnect_s > 0 and self._should_wait_for_reconnect(self._snapshot_clients()):
            deadline = time.monotonic() + wait_reconnect_s
            seen_ids = {c.client_id for c in self._snapshot_clients()}
            while time.monotonic() < deadline and not self._stopped:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                with self._clients_cond:
                    self._clients_cond.wait(timeout=min(0.25, rem))
                with self._route_lock:
                    cid = self._window_to_client.get(window_id)
                client = self._get_client(cid)
                if client is not None:
                    return client
                cur_clients = self._snapshot_clients()
                cur_ids = {c.client_id for c in cur_clients}
                if cur_ids - seen_ids:
                    seen_ids = cur_ids
                    self._refresh_routes(timeout=min(timeout, 2.0), check_stopped=check_stopped)
                    with self._route_lock:
                        cid = self._window_to_client.get(window_id)
                    client = self._get_client(cid)
                    if client is not None:
                        return client
        return None

    def _pick_client_for_create_tab(
        self,
        clients: list[_BridgeClient],
        params: dict[str, Any],
        *,
        timeout: float,
        check_stopped: bool,
    ) -> _BridgeClient:
        # Different profiles can have the same numeric Chrome tab ID.
        explicit_wid = self._as_int_or_none(params.get("windowId"))
        if explicit_wid is not None:
            found = self._resolve_client_for_window(explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
            if found is not None:
                return found
            raise RuntimeError(f"No connected Chrome profile owns windowId={explicit_wid}")

        explicit_tid = self._as_int_or_none(params.get("chromeTabId"))
        if explicit_tid is not None:
            found = self._resolve_client_for_tab(explicit_tid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
            if found is not None:
                return found
            raise RuntimeError(f"No Chrome tab found with tabId={explicit_tid}")

        ordered, default_client, _ = self._order_clients_default_first(clients)
        if default_client is None:
            raise ConnectionError("No MV3 extension connected to WebSocket bridge")
        wf = str(params.get("window") or "").strip().lower()
        reuse = bool(params.get("reuseExisting"))
        reattach = bool(params.get("reattach"))
        url = str(params.get("url") or "").strip()
        session_name = str(params.get("sessionName") or "").strip()

        if wf or reuse or reattach:
            discovered = self._refresh_routes(timeout=min(timeout, 3.0), check_stopped=check_stopped)
            rank = {c.client_id: idx for idx, c in enumerate(ordered)}
            discovered.sort(key=lambda pair: rank.get(pair[0].client_id, len(rank)))
            if wf:
                for client, t in discovered:
                    tu = str(t.get("url") or "").lower()
                    tt = str(t.get("title") or "").lower()
                    if wf in tu or wf in tt:
                        return client
            if reuse and url and url != "about:blank":
                for client, t in discovered:
                    if not t.get("discarded") and _url_matches_target(t.get("url"), url):
                        return client
            if (reattach or reuse) and session_name:
                for client, t in discovered:
                    if str(t.get("groupTitle") or "") == session_name and not t.get("discarded"):
                        return client
        return default_client

    def call_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 10.0,
        *,
        check_stopped: bool = True,
        client_id: str | None = None,
    ) -> Any:
        if self.daemon_bridge_status() is True:
            request = {"_bridgeRpc": {
                "port": self.preferred_port, "method": method, "params": params,
                "timeout": timeout, "client_id": client_id,
            }}
            reply = self._daemon_request(request, timeout)
            if reply.startswith("Error: "):
                raise RuntimeError(reply[7:])
            try:
                return json.loads(reply)
            except json.JSONDecodeError as exc:
                if method == "createBrowserTab":
                    raise RuntimeError(CREATE_OUTCOME_UNKNOWN) from exc
                raise
        p = dict(params) if params else {}
        profile_sel = str(p.pop("profile", "") or "").strip()
        if method == "autofill":
            client = next((c for c in self._snapshot_clients() if c.profile_id == profile_sel), None)
            if (not client or not client.extension_origin or not profile_sel
                    or (client_id is not None and client_id != client.client_id)):
                raise ConnectionError("Autofill needs the original Chrome extension connection")
            return self._call_rpc_on_client(client, method, p, timeout, check_stopped=check_stopped)
        if method in ("reapAgentTabs", "restoreTabClaims"):
            # Route by the full persisted ID even on the single-client fast path:
            # the intended profile may still be offline after a reconnect.
            field = "tabs" if method == "reapAgentTabs" else "claims"
            clients = self._snapshot_clients()
            by_profile = {
                c.profile_id: c for c in clients
                if (c.profile_id or len(clients) == 1) and (client_id is None or client_id == c.client_id)
            }
            batches: dict[str, list[dict[str, Any]]] = {}
            merged: dict[str, list[Any]] = {"skipped": []}
            for row in p.get(field, []):
                pid = row.get("profileId") or ""
                if pid not in by_profile:
                    merged["skipped"].append({"profileId": pid, "tabId": row["tabId"], "reason": "profile-offline"})
                else:
                    batches.setdefault(pid, []).append(row)
            for pid, batch in batches.items():
                target = by_profile[pid]
                try:
                    result = self._call_rpc_on_client(
                        target, method, {**p, field: batch}, timeout, check_stopped=check_stopped
                    )
                except (ConnectionError, TimeoutError) as exc:
                    reason = "rpc-timeout" if isinstance(exc, TimeoutError) else "profile-offline"
                    merged["skipped"].extend(
                        {"profileId": pid, "tabId": row["tabId"], "reason": reason} for row in batch
                    )
                    continue
                self._record_result_routes(target.client_id, method, result)
                for key, values in result.items():
                    if isinstance(values, list):
                        merged.setdefault(key, []).extend(values)
            return {**merged, **_skip_summary(merged["skipped"])}

        # Tab IDs can collide across profiles. A page adapter keeps its exact
        # profile even when another client's listTabs refresh changes the cache.
        pinned_profile = p.pop("targetProfileId", None)
        if pinned_profile:
            owner = next((c for c in self._snapshot_clients() if c.profile_id == pinned_profile), None)
            if owner is None or (client_id is not None and client_id != owner.client_id):
                raise RuntimeError("Target Chrome profile disconnected or changed")
            client_id = owner.client_id
        elif profile_sel and method in ("createBrowserTab", "getTab"):
            owner = self._resolve_client_for_profile(profile_sel)
            if owner is None:
                raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
            client_id = owner.client_id
        if client_id is not None:
            target = self._get_client(client_id)
            if target is None:
                raise ConnectionError(f"MV3 extension client '{client_id}' is not connected")
            res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
            self._record_result_routes(target.client_id, method, res)
            return res

        clients = self._snapshot_clients()
        if not clients and self.had_recent_connection(30.0):
            self.wait_connected(timeout=1.8)
            clients = self._snapshot_clients()
        if not clients:
            raise ConnectionError("No MV3 extension connected to WebSocket bridge")

        # Guard single-client fast path against partial reconnect & explicit profile/window/tab targeting
        if len(clients) == 1:
            c0 = clients[0]
            if profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
                res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
                self._record_result_routes(target.client_id, method, res)
                return res

            explicit_wid = self._as_int_or_none(p.get("windowId"))
            if explicit_wid is not None and method in (
                "createBrowserTab",
                "getTab",
                "listTabs",
                "listExtensions",
                "setExtensionEnabled",
                "reloadExtension",
                "bgFetch",
                "bgFetchBatch",
                "reopenTab",
                "closeTabGroup",
            ):
                known_wids = set(self._window_ids_by_client().get(c0.client_id, []))
                if not known_wids and isinstance(c0.hello_info.get("windowIds"), list):
                    known_wids = {int(w) for w in c0.hello_info["windowIds"] if isinstance(w, int) and not isinstance(w, bool)}
                if explicit_wid not in known_wids and (self._should_wait_for_reconnect(clients) or bool(known_wids)):
                    resolved = self._resolve_client_for_window(
                        explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped
                    )
                    if resolved is not None:
                        call_p = (
                            {k: v for k, v in p.items() if k != "windowId"}
                            if method in ("listExtensions", "setExtensionEnabled", "reloadExtension")
                            else p
                        )
                        res = self._call_rpc_on_client(resolved, method, call_p, timeout, check_stopped=check_stopped)
                        self._record_result_routes(resolved.client_id, method, res)
                        return res
                    if method == "getTab" and p.get("allowMissing"):
                        return {"found": False}
                    if method == "listTabs":
                        return {"tabs": []}
                    raise RuntimeError(f"No connected Chrome profile owns windowId={explicit_wid}")

            raw_tid = p.get("chromeTabId") if p.get("chromeTabId") is not None else p.get("tabId")
            explicit_tid = self._as_int_or_none(raw_tid)
            if (
                explicit_tid is not None
                and self._should_wait_for_reconnect(clients, allow_cold_window=False)
                and (method in _TAB_TARGETED_METHODS or method in ("closeTab", "getTab", "createBrowserTab", "bgFetch", "bgFetchBatch", "reopenTab"))
            ):
                with self._route_lock:
                    owner_cid = self._tab_to_client.get(explicit_tid)
                if owner_cid != c0.client_id:
                    resolved = self._resolve_client_for_tab(
                        explicit_tid, timeout=min(timeout, 3.0), check_stopped=check_stopped
                    )
                    if resolved is not None:
                        res = self._call_rpc_on_client(resolved, method, p, timeout, check_stopped=check_stopped)
                        self._record_result_routes(resolved.client_id, method, res)
                        if method == "closeTab" and isinstance(res, dict) and res.get("closed"):
                            self._drop_tab_route(explicit_tid, only_client_id=resolved.client_id)
                        return res

            if (
                method in ("createBrowserTab", "bgFetch", "bgFetchBatch")
                and explicit_wid is None
                and explicit_tid is None
                and c0.profile_id
            ):
                if self._should_wait_for_reconnect(clients, allow_cold_window=False):
                    self._pick_default_client(clients, wait_for_configured_s=1.5)
                    clients = self._snapshot_clients()
                elif self.preferred_port != 0 and self._should_wait_for_reconnect(clients, allow_cold_window=True):
                    self._pick_default_client(clients, wait_for_configured_s=0.6)
                    clients = self._snapshot_clients()

        # Single-client fast path: zero overhead and full backward compatibility
        if len(clients) == 1:
            c0 = clients[0]
            call_p = (
                {k: v for k, v in p.items() if k != "windowId"}
                if method in ("listExtensions", "setExtensionEnabled", "reloadExtension")
                else p
            )
            res = self._call_rpc_on_client(c0, method, call_p, timeout, check_stopped=check_stopped)
            self._record_result_routes(c0.client_id, method, res)
            if method == "closeTab" and isinstance(res, dict) and res.get("closed"):
                self._drop_tab_route(p.get("tabId"), only_client_id=c0.client_id)
            return res

        ordered_clients, default_client, profile_labels = self._order_clients_default_first(clients)
        if default_client is None:
            raise ConnectionError("No MV3 extension connected to WebSocket bridge")

        if method == "listTabs":
            if profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
                target_clients = [target]
            else:
                target_clients = ordered_clients
            merged_tabs: list[dict[str, Any]] = []
            seen_tids: set[int] = set()
            first_err: Exception | None = None
            any_ok = False
            for c, res, err in self._fan_out_clients(target_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict) and isinstance(res.get("tabs"), list):
                    any_ok = True
                    self._record_tabs_routes(c.client_id, res["tabs"])
                    lbl = profile_labels.get(c.profile_id, "")
                    is_def = c is default_client
                    for t in res["tabs"]:
                        if not isinstance(t, dict):
                            continue
                        tid_i = self._as_int_or_none(t.get("tabId"))
                        if tid_i is not None:
                            if tid_i in seen_tids:
                                continue
                            seen_tids.add(tid_i)
                        stamped = dict(t)
                        if c.profile_id:
                            stamped["profileId"] = c.profile_id
                        if lbl:
                            stamped["profileLabel"] = lbl
                        stamped["isDefaultProfile"] = is_def
                        merged_tabs.append(stamped)
            if not any_ok and first_err is not None:
                raise first_err
            return {"tabs": merged_tabs, "multiProfile": True}

        if method in _TAB_TARGETED_METHODS:
            raw_tid = p.get("tabId") if p.get("tabId") is not None else p.get("chromeTabId")
            tid_i = self._as_int_or_none(raw_tid)
            if tid_i is not None:
                target = self._resolve_client_for_tab(tid_i, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    if method == "getTabInfo":
                        return {"found": False}
                    if method == "executeBatch":
                        raise RuntimeError(f"No Chrome tab found with tabId={tid_i}")
                    target = default_client
                res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
                self._record_result_routes(target.client_id, method, res)
                return res
            res = self._call_rpc_on_client(default_client, method, p, timeout, check_stopped=check_stopped)
            self._record_result_routes(default_client.client_id, method, res)
            return res

        if method == "closeTab":
            tid_i = self._as_int_or_none(p.get("tabId"))
            if tid_i is not None:
                target = self._resolve_client_for_tab(tid_i, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    return {"closed": False}
                res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
                if isinstance(res, dict) and res.get("closed"):
                    self._drop_tab_route(tid_i, only_client_id=target.client_id)
                return res
            last_res: Any = {"closed": False}
            for c in ordered_clients:
                try:
                    res = self._call_rpc_on_client(c, method, p, timeout, check_stopped=check_stopped)
                    last_res = res
                    if isinstance(res, dict) and (res.get("closed") or res.get("keptUserTab")):
                        return res
                except (ConnectionError, TimeoutError, RuntimeError):
                    continue
            return last_res

        if method == "stopScreencast":
            tid_i = self._as_int_or_none(p.get("tabId"))
            if tid_i is not None:
                target = self._resolve_client_for_tab(tid_i, timeout=min(timeout, 2.0), check_stopped=check_stopped)
                if target is not None:
                    return self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
            self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped)
            return {"stopped": True}

        if method == "getTab":
            explicit_tid = self._as_int_or_none(
                p.get("chromeTabId") if p.get("chromeTabId") is not None else p.get("tabId")
            )
            explicit_wid = self._as_int_or_none(p.get("windowId"))
            if explicit_tid is not None and explicit_wid is None:
                target = self._resolve_client_for_tab(explicit_tid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    if p.get("allowMissing"):
                        return {"found": False}
                    target = default_client
                res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
                self._record_result_routes(target.client_id, method, res)
                return res
            if explicit_wid is not None:
                target = self._resolve_client_for_window(explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    if p.get("allowMissing"):
                        return {"found": False}
                    raise RuntimeError(f"No connected Chrome profile owns windowId={explicit_wid}")
                res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
                self._record_result_routes(target.client_id, method, res)
                return res
            if profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    if p.get("allowMissing"):
                        return {"found": False}
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
                res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
                self._record_result_routes(target.client_id, method, res)
                return res
            probe_params = {**p, "allowMissing": True}
            first_err = None
            for c in ordered_clients:
                try:
                    res = self._call_rpc_on_client(c, method, probe_params, timeout, check_stopped=check_stopped)
                except (ConnectionError, TimeoutError, RuntimeError, OSError) as exc:
                    if first_err is None:
                        first_err = exc
                    continue
                if isinstance(res, dict) and res.get("found"):
                    self._record_result_routes(c.client_id, method, res)
                    return res
            if p.get("allowMissing"):
                return {"found": False}
            if first_err is not None:
                raise first_err
            needle = p.get("urlPattern") or p.get("query") or p.get("window") or p.get("sessionName") or p.get("sessionId") or ""
            raise RuntimeError(f"No matching Chrome tab found for '{needle}'")

        if method == "createBrowserTab":
            target = self._pick_client_for_create_tab(
                ordered_clients, p, timeout=timeout, check_stopped=check_stopped
            )
            res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
            self._record_result_routes(target.client_id, method, res)
            return res

        if method == "listExtensions":
            explicit_wid = self._as_int_or_none(p.get("windowId"))
            if explicit_wid is not None:
                target = self._resolve_client_for_window(explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile owns windowId={explicit_wid}")
                clean_p = {k: v for k, v in p.items() if k != "windowId"}
                return self._call_rpc_on_client(target, method, clean_p, timeout, check_stopped=check_stopped)
            if profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
                return self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
            wids_by_cid = self._window_ids_by_client()
            if any(not wids_by_cid.get(c.client_id) for c in ordered_clients):
                self._refresh_routes(timeout=min(timeout, 2.0), check_stopped=check_stopped)
                wids_by_cid = self._window_ids_by_client()
            merged_exts: list[dict[str, Any]] = []
            self_id = ""
            first_err = None
            any_ok = False
            for c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict) and isinstance(res.get("extensions"), list):
                    any_ok = True
                    if not self_id and res.get("selfId"):
                        self_id = str(res["selfId"])
                    c_wids = wids_by_cid.get(c.client_id, [])
                    c_wid = c_wids[0] if c_wids else None
                    for ext in res["extensions"]:
                        if not isinstance(ext, dict):
                            continue
                        stamped = dict(ext)
                        stamped["clientId"] = c.client_id
                        if c_wid is not None:
                            stamped["windowId"] = c_wid
                        merged_exts.append(stamped)
            if not any_ok and first_err is not None:
                raise first_err
            return {"extensions": merged_exts, "selfId": self_id, "multiProfile": True}

        if method == "setExtensionEnabled":
            explicit_wid = self._as_int_or_none(p.get("windowId"))
            clean_p = {k: v for k, v in p.items() if k != "windowId"}
            if explicit_wid is not None:
                target = self._resolve_client_for_window(explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile owns windowId={explicit_wid}")
                return self._call_rpc_on_client(target, method, clean_p, timeout, check_stopped=check_stopped)
            if profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
                return self._call_rpc_on_client(target, method, clean_p, timeout, check_stopped=check_stopped)
            target_id = str(clean_p.get("id") or clean_p.get("extensionId") or "").strip()
            if target_id:
                owners: list[tuple[_BridgeClient, str]] = []
                for c, res, err in self._fan_out_clients(ordered_clients, "listExtensions", {}, min(timeout, 3.0), check_stopped=check_stopped):
                    if err is not None or not isinstance(res, dict):
                        continue
                    self_id = str(res.get("selfId") or "")
                    if target_id == self_id and clean_p.get("enabled") is False:
                        return self._call_rpc_on_client(c, method, clean_p, timeout, check_stopped=check_stopped)
                    for ext in res.get("extensions") or []:
                        if isinstance(ext, dict) and str(ext.get("id") or "") == target_id:
                            owners.append((c, self_id))
                            break
                if len(owners) == 1:
                    return self._call_rpc_on_client(owners[0][0], method, clean_p, timeout, check_stopped=check_stopped)
                if len(owners) > 1:
                    wids_by_cid = self._window_ids_by_client()
                    win_desc = ", ".join(
                        f"window={wids_by_cid[c.client_id][0]}" if wids_by_cid.get(c.client_id) else c.client_id
                        for c, _ in owners
                    )
                    raise RuntimeError(
                        f"Extension '{target_id}' is installed in multiple connected Chrome profiles ({win_desc}); pass windowId to select one"
                    )
            return self._call_rpc_on_client(default_client, method, clean_p, timeout, check_stopped=check_stopped)

        if method == "reloadExtension":
            explicit_wid = self._as_int_or_none(p.get("windowId"))
            if explicit_wid is not None:
                target = self._resolve_client_for_window(explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile owns windowId={explicit_wid}")
                return self._call_rpc_on_client(target, method, {}, timeout, check_stopped=check_stopped)
            if profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
                return self._call_rpc_on_client(target, method, {}, timeout, check_stopped=check_stopped)
            ok_count = 0
            first_err = None
            for _c, _res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is None:
                    ok_count += 1
                elif first_err is None:
                    first_err = err
            if ok_count == 0 and first_err is not None:
                raise first_err
            return {"reloading": True, "clients": ok_count}

        if method == "closeAgentTabs":
            tab_ids: list[int] = []
            closed_count = 0
            kept_count = 0
            ungrouped_count = 0
            protected_tabs: list[Any] = []
            skipped: list[dict[str, Any]] = []
            closed_tabs: list[Any] = []
            first_err = None
            any_ok = False
            for c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict):
                    any_ok = True
                    self._record_result_routes(c.client_id, method, res)
                    tab_ids.extend(res.get("tabIds") or [])
                    closed_count += int(res.get("closedCount") or 0)
                    kept_count += int(res.get("keptCount") or 0)
                    ungrouped_count += int(res.get("ungroupedCount") or 0)
                    protected_tabs.extend(res.get("protectedTabs") or [])
                    skipped.extend(res.get("skipped") or res.get("protectedTabs") or [])
                    closed_tabs.extend(res.get("closedTabs") or [])
            if not any_ok and first_err is not None:
                raise first_err
            return {
                "tabIds": tab_ids,
                "closedCount": closed_count,
                "keptCount": kept_count,
                "ungroupedCount": ungrouped_count,
                "protectedTabs": protected_tabs,
                **_skip_summary(skipped),
                "closedTabs": closed_tabs,
            }

        if method == "retireOwner":
            closed_count = 0
            collapsed = 0
            first_err = None
            any_ok = False
            for _c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict):
                    any_ok = True
                    closed_count += int(res.get("closedCount") or 0)
                    collapsed += int(res.get("collapsed") or 0)
            if not any_ok and first_err is not None:
                raise first_err
            return {"closedCount": closed_count, "collapsed": collapsed}

        if method == "sweepTabs":
            merged_counts: dict[str, int] = {}
            skipped = []
            swept_profiles: list[str] = []
            parked_ids: list[Any] = []
            collapsed_ids: list[Any] = []
            reaped_tabs: list[Any] = []
            all_tabs: list[Any] = []
            base_meta: dict[str, Any] = {}
            first_err = None
            any_ok = False
            for c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict):
                    any_ok = True
                    self._record_result_routes(c.client_id, method, res)
                    if not base_meta:
                        base_meta = {
                            "mode": res.get("mode"),
                            "dryRun": res.get("dryRun"),
                            "policy": res.get("policy"),
                        }
                    if isinstance(res.get("counts"), dict):
                        for k, v in res["counts"].items():
                            if isinstance(v, (int, float)) and not isinstance(v, bool):
                                merged_counts[k] = merged_counts.get(k, 0) + int(v)
                    skipped.extend(res.get("skipped") or [])
                    parked_ids.extend(res.get("parkedTabIds") or [])
                    collapsed_ids.extend(res.get("collapsedGroupIds") or [])
                    reaped_tabs.extend(res.get("reapedTabs") or [])
                    all_tabs.extend(res.get("tabs") or [])
                    swept_profiles.extend(res.get("sweptProfiles", []))
            if not any_ok and first_err is not None:
                raise first_err
            return {
                **base_meta,
                "counts": merged_counts,
                **_skip_summary(skipped),
                "parkedTabIds": parked_ids,
                "collapsedGroupIds": collapsed_ids,
                "reapedTabs": reaped_tabs,
                "tabs": all_tabs,
                "sweptProfiles": swept_profiles,
            }

        if method == "setCleanupPolicy":
            first_res: Any = None
            first_err = None
            for _c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is None and first_res is None:
                    first_res = res
                elif err is not None and first_err is None:
                    first_err = err
            if first_res is None and first_err is not None:
                raise first_err
            return first_res

        if method == "closeTabGroup":
            explicit_wid = self._as_int_or_none(p.get("windowId"))
            if explicit_wid is not None:
                target = self._resolve_client_for_window(explicit_wid, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is not None:
                    return self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
            closed_count = 0
            first_err = None
            any_ok = False
            for _c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict):
                    any_ok = True
                    closed_count += int(res.get("closedCount") or 0)
            if not any_ok and first_err is not None:
                raise first_err
            return {"closedCount": closed_count}

        if method == "ping":
            attached: list[Any] = []
            allow_fa: bool | None = None
            first_err = None
            any_ok = False
            for _c, res, err in self._fan_out_clients(ordered_clients, method, p, timeout, check_stopped=check_stopped):
                if err is not None:
                    if first_err is None:
                        first_err = err
                    continue
                if isinstance(res, dict):
                    any_ok = True
                    attached.extend(res.get("attachedTabs") or [])
                    if allow_fa is None and isinstance(res.get("allowFileSchemeAccess"), bool):
                        allow_fa = res["allowFileSchemeAccess"]
            if not any_ok and first_err is not None:
                raise first_err
            return {
                "pong": True,
                "attachedTabs": attached,
                "allowFileSchemeAccess": allow_fa,
                "clientCount": len(ordered_clients),
            }

        if method in ("bgFetch", "bgFetchBatch", "reopenTab"):
            tid_i = self._as_int_or_none(p.get("tabId"))
            wid_i = self._as_int_or_none(p.get("windowId"))
            target = None
            if tid_i is not None:
                target = self._resolve_client_for_tab(tid_i, timeout=min(timeout, 3.0), check_stopped=check_stopped)
            elif wid_i is not None:
                target = self._resolve_client_for_window(wid_i, timeout=min(timeout, 3.0), check_stopped=check_stopped)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile owns windowId={wid_i}")
            elif profile_sel:
                target = self._resolve_client_for_profile(profile_sel)
                if target is None:
                    raise RuntimeError(f"No connected Chrome profile matches profile={profile_sel!r}")
            if target is None:
                target = default_client
            res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
            self._record_result_routes(target.client_id, method, res)
            return res

        # Default fallback for any future RPC method
        target = default_client
        raw_tid = p.get("tabId") if p.get("tabId") is not None else p.get("chromeTabId")
        tid_i = self._as_int_or_none(raw_tid)
        if tid_i is not None:
            resolved = self._resolve_client_for_tab(tid_i, timeout=min(timeout, 3.0), check_stopped=check_stopped)
            if resolved is not None:
                target = resolved
        elif self._as_int_or_none(p.get("windowId")) is not None:
            wid_i = self._as_int_or_none(p.get("windowId"))
            assert wid_i is not None
            resolved = self._resolve_client_for_window(wid_i, timeout=min(timeout, 3.0), check_stopped=check_stopped)
            if resolved is not None:
                target = resolved
        elif profile_sel:
            resolved = self._resolve_client_for_profile(profile_sel)
            if resolved is not None:
                target = resolved
        res = self._call_rpc_on_client(target, method, p, timeout, check_stopped=check_stopped)
        self._record_result_routes(target.client_id, method, res)
        return res

    def subscribe_cdp_events(
        self, tab_id: int, callback: Callable[[str, dict[str, Any]], None]
    ) -> None:
        tid = int(tab_id)
        with self._cdp_listeners_lock:
            lst = self._cdp_listeners.setdefault(tid, [])
            if callback not in lst:
                lst.append(callback)

    def unsubscribe_cdp_events(
        self, tab_id: int, callback: Callable[[str, dict[str, Any]], None]
    ) -> None:
        tid = int(tab_id)
        with self._cdp_listeners_lock:
            lst = self._cdp_listeners.get(tid)
            if not lst:
                return
            try:
                lst.remove(callback)
            except ValueError:
                pass
            if not lst:
                self._cdp_listeners.pop(tid, None)

    def shutdown(self) -> None:
        self._stopped = True
        with self._client_lock:
            clients = list(self._clients.values())
            self._clients.clear()
            self._ready_event.clear()
        for c in clients:
            c.closed = True
            try:
                c.sock.close()
            except OSError:
                pass
        with self._route_lock:
            self._tab_to_client.clear()
            self._window_to_client.clear()
        with self._pending_lock:
            for _, (ev, box, _cid) in list(self._pending.items()):
                if not box:
                    box.extend([None, "Extension WebSocket disconnected"])
                ev.set()
            self._pending.clear()
        if self._srv_sock is not None:
            try:
                self._srv_sock.close()
            except OSError:
                pass
            self._srv_sock = None


# Each public request may use multiple adapters, including the same numeric
# tab ID in different profiles. Only the pages acquired in this request qualify.
_recycle_targets: ContextVar[dict[_ExtensionPageAdapter, tuple[str, str, str]] | None] = ContextVar(
    "recycle_targets", default=None
)


class _ExtensionCdpAdapter:
    def __init__(self, page: _ExtensionPageAdapter) -> None:
        self._page = page

    def send(self, method: str, params: dict[str, Any] | None = None) -> Any:
        cmd_params = params or {}
        rpc_timeout = 20.0 if method == "Page.captureScreenshot" else 10.0
        return self._page._rpc(
            "cdp",
            {
                "method": method,
                "cdpMethod": method,
                "commandParams": cmd_params,
                "cdpParams": cmd_params,
            },
            timeout=rpc_timeout,
        )


class _ExtensionPageAdapter:
    def __init__(
        self,
        bridge: ExtensionWebSocketBridge,
        chrome_tab_id: int,
        initial_url: str = "about:blank",
        initial_title: str = "",
        window_id: int | None = None,
        on_preview: Callable[[dict[str, Any], str], None] | None = None,
        profile_id: str = "",
    ) -> None:
        self._bridge = bridge
        self.chrome_tab_id = chrome_tab_id
        self.profile_id = profile_id
        self.url = initial_url
        self.title = initial_title
        self.window_id = window_id
        self._on_preview = on_preview
        self._closed = False
        self.reuse_error = ""

    def _rpc(self, method: str, params: dict[str, Any], *, connected_only: bool = False, **options: Any) -> Any:
        params = {**params, "tabId": self.chrome_tab_id}
        if self.profile_id:
            params["targetProfileId"] = self.profile_id
        targets = _recycle_targets.get()
        if not targets or self not in targets:
            # Disconnected handles retain local preferences. A recycled page
            # still needs confirmation from the connection that granted it.
            if connected_only and not self._bridge.is_connected():
                return None
            return self._bridge.call_rpc(method, params, **options)
        if self.reuse_error:
            raise RuntimeError(self.reuse_error)
        _, client, guard = targets[self]
        params["recycleGuard"] = guard
        try:
            return self._bridge.call_rpc(method, params, client_id=client, **options)
        except (RuntimeError, OSError) as exc:
            if isinstance(exc, OSError) or "disconnected" in str(exc) or "Tab reuse interrupted" in str(exc):
                self.reuse_error = f"Tab reuse interrupted: {exc}" if not str(exc).startswith("Tab reuse interrupted") else str(exc)
                raise RuntimeError(self.reuse_error) from exc
            raise

    def is_closed(self) -> bool:
        return self._closed or not self._bridge.is_connected()

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 15000) -> dict[str, Any]:
        res = self._rpc(
            "navigate",
            {
                "url": url,
                "timeoutMs": timeout,
                "skipPreview": not _preview_enabled(),
            },
            timeout=max(5.0, timeout / 1000.0 + 2.0),
        )
        if isinstance(res, dict) and res.get("url"):
            self.url = str(res["url"])
        else:
            self.url = url
        if isinstance(res, dict) and "title" in res:
            self.title = str(res.get("title") or "")
        if isinstance(res, dict) and isinstance(res.get("preview"), dict) and self._on_preview is not None:
            try:
                self._on_preview(res["preview"], self.url)
            except _BROWSER_OPS_ERRORS:
                pass
        return res or {"url": self.url}

    def _upload_files_http_stream(
        self,
        selector: str,
        file_list: list[str],
    ) -> dict[str, Any] | None:
        """Stream local files via one-time loopback HTTP directly into Chromium BlobStorage (zero base64)."""
        paths = [Path(str(f)).expanduser() for f in file_list]
        missing = next((p for p in paths if not p.is_file()), None)
        if missing is not None:
            raise RuntimeError(f"upload failed: file not found: {missing}")
        tokens: list[str] = []
        specs: list[dict[str, Any]] = []
        total_bytes = 0
        try:
            for p in paths:
                size = p.stat().st_size
                total_bytes += size
                mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                tok, url = self._bridge.register_upload_stream(p, mime)
                tokens.append(tok)
                specs.append({"url": url, "name": p.name, "type": mime, "size": size})
            stream_timeout = max(15.0, (total_bytes / (20 * 1024 * 1024)) + 15.0)
            try:
                res = self._rpc(
                    "uploadFilesStream",
                    {
                        "selector": selector,
                        "files": specs,
                    },
                    timeout=stream_timeout,
                )
            except (TimeoutError, RuntimeError) as exc:
                msg = str(exc)
                if "No <input type=\"file\">" in msg or "refusing to fall back" in msg:
                    raise
                return None
            if isinstance(res, dict) and res.get("ok"):
                return res
            if isinstance(res, dict) and res.get("unsupported"):
                return None
            raise RuntimeError(f"Streaming upload failed for {selector}: {(res or {}).get('error') or res}")
        finally:
            for tok in tokens:
                self._bridge.unregister_upload_stream(tok)

    def _upload_files_chunked(
        self,
        selector: str,
        file_list: list[str],
        max_total_bytes: int | None = None,
    ) -> dict[str, Any]:
        paths = [Path(str(f)).expanduser() for f in file_list]
        missing = next((p for p in paths if not p.is_file()), None)
        if missing is not None:
            raise RuntimeError(f"upload failed: file not found: {missing}")
        total_bytes = sum(p.stat().st_size for p in paths)
        max_chunked = MAX_CHUNKED_UPLOAD_BYTES if max_total_bytes is None else max_total_bytes
        if max_chunked is None:
            env_cap = os.environ.get("FMU_MAX_CHUNKED_UPLOAD_BYTES", "").strip()
            if env_cap:
                try:
                    parsed_cap = int(env_cap)
                    if parsed_cap > 0:
                        max_chunked = parsed_cap
                except ValueError:
                    pass
        if max_chunked is not None and total_bytes > max_chunked:
            raise RuntimeError(
                f"upload failed: {total_bytes / 1048576:.1f} MB across {len(paths)} file(s) exceeds the "
                f"{max_chunked / 1048576:.0f} MB chunked cap; upload in smaller batches or "
                'enable "Allow access to file URLs" for the fmu extension in chrome://extensions'
            )
        upload_id = f"up-{int(time.time() * 1000)}-{id(paths) & 0xFFFF:x}"
        chunk_size = UPLOAD_CHUNK_BYTES
        self._rpc(
            "uploadFileChunk",
            {"uploadId": upload_id, "stage": "begin"},
            timeout=10.0,
        )
        try:
            for p in paths:
                mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                self._rpc(
                    "uploadFileChunk",
                    {
                        "uploadId": upload_id,
                        "stage": "fileStart",
                        "name": p.name,
                        "type": mime,
                    },
                    timeout=10.0,
                )
                with p.open("rb") as fp:
                    while True:
                        raw_chunk = fp.read(chunk_size)
                        if not raw_chunk:
                            break
                        self._rpc(
                            "uploadFileChunk",
                            {
                                "uploadId": upload_id,
                                "stage": "chunk",
                                "dataB64": base64.b64encode(raw_chunk).decode("ascii"),
                            },
                            timeout=20.0,
                        )
            res = self._rpc(
                "uploadFileChunk",
                {
                    "uploadId": upload_id,
                    "stage": "commit",
                    "selector": selector,
                },
                timeout=max(20.0, (total_bytes / (30 * 1024 * 1024)) + 20.0),
            )
            return res if isinstance(res, dict) else {"ok": True}
        except Exception:
            try:
                self._rpc(
                    "uploadFileChunk",
                    {"uploadId": upload_id, "stage": "abort"},
                    timeout=5.0,
                    check_stopped=False,
                )
            except (ConnectionError, TimeoutError, RuntimeError):
                pass
            raise

    def set_input_files(self, selector: str, files: str | list[str]) -> dict[str, Any]:
        file_list = [
            os.path.abspath(os.path.expanduser(str(f)))
            for f in ([files] if isinstance(files, (str, Path)) else list(files))
        ]
        bridge_file_access = self._bridge.allow_file_scheme_access_for_tab(self.chrome_tab_id)
        inline_files: list[dict[str, str]] = []
        inline_skipped = ""
        if bridge_file_access is not True:
            inline_files, inline_skipped = _call_build_inline_files_payload(file_list)
        rpc_params: dict[str, Any] = {
            "selector": selector,
            "files": file_list,
        }
        if inline_files:
            rpc_params["inlineFiles"] = inline_files
        if inline_skipped:
            rpc_params["inlineSkipped"] = inline_skipped
        try:
            res = self._rpc(
                "setInputFiles",
                rpc_params,
                timeout=30.0,
            )
            return res if isinstance(res, dict) else {"ok": True}
        except (ConnectionError, TimeoutError, RuntimeError, OSError) as exc:
            err_msg = str(exc)
            if "Allow access to file URLs" in err_msg:
                paths = [Path(f) for f in file_list]
                missing = next((p for p in paths if not p.is_file()), None)
                if missing is not None:
                    if "file not found:" not in err_msg:
                        raise RuntimeError(
                            f"{err_msg}, or fix the inline fallback: file not found: {missing}"
                        ) from exc
                    raise
                if not inline_files:
                    stream_res = self._upload_files_http_stream(selector, file_list)
                    if stream_res is not None:
                        return stream_res
                    return self._upload_files_chunked(selector, file_list)
            raise

    def evaluate(self, expression: str, arg: Any = None) -> Any:
        expr_str = expression.strip()
        if expr_str == IN_PAGE_RUNTIME_JS.strip():
            return self._rpc(
                "evaluate",
                {"expression": expr_str, "runtimeInit": True},
            )
        if "window.__fmu.executeBatch" in expr_str and isinstance(arg, dict):
            batch_arg, step_wait_s = _prepare_extension_batch(arg, self)
            rpc_timeout = max(18.0, step_wait_s + 12.0)
            rpc_payload: dict[str, Any] = {
                **batch_arg,
                "runtimeVersion": _FMU_RUNTIME_VERSION,
            }
            # A stale extension must receive no executable steps. Only a peer
            # that disables replay can unwrap and acknowledge this batch.
            guarded = rpc_payload.pop("guarded", False) or bool(rpc_payload.get("formTarget"))
            if guarded:
                rpc_payload["guardedSteps"] = rpc_payload.pop("steps", [])
            if self._bridge.needs_runtime_js(tab_id=self.chrome_tab_id, runtime_version=_FMU_RUNTIME_VERSION):
                rpc_payload["runtimeJs"] = IN_PAGE_RUNTIME_JS
            try:
                res = self._rpc("executeBatch", rpc_payload, timeout=rpc_timeout)
            except (ConnectionError, TimeoutError, RuntimeError, OSError) as exc:
                if not guarded and "No runtimeJs available" in str(exc):
                    self._bridge.invalidate_runtime_js(tab_id=self.chrome_tab_id)
                    rpc_payload["runtimeJs"] = IN_PAGE_RUNTIME_JS
                    res = self._rpc("executeBatch", rpc_payload, timeout=rpc_timeout)
                else:
                    raise
            if guarded and (not isinstance(res, dict) or res.get("guarded") is not True):
                if batch_arg.get("formTarget"):
                    raise RuntimeError("Extension lacks form target binding. Refresh and reload when idle.")
                raise RuntimeError("Extension lacks condition waits. Refresh and reload when idle.")
            if isinstance(res, dict):
                if not batch_arg.get("skipSnapshot"):
                    escs = res.get("escalations")
                    if isinstance(escs, list) and escs:
                        steps_for_esc = batch_arg.get("steps") or []
                        did_host_upload = False
                        for esc in escs:
                            if (
                                not isinstance(esc, dict)
                                or esc.get("reason") != "file_input"
                                or esc.get("handled")
                                or not esc.get("needsHostUpload")
                            ):
                                continue
                            esc_uid = str(esc.get("uid") or "").strip()
                            step_idx = int(esc.get("step") or 1) - 1
                            step_obj = (
                                steps_for_esc[step_idx]
                                if 0 <= step_idx < len(steps_for_esc) and isinstance(steps_for_esc[step_idx], dict)
                                else {}
                            )
                            raw_files = upload_paths(step_obj)
                            if not esc_uid or not raw_files:
                                raise RuntimeError("File operation failed: missing input or file path")
                            flist = [
                                os.path.abspath(os.path.expanduser(str(f)))
                                for f in ([raw_files] if isinstance(raw_files, (str, Path)) else list(raw_files))
                            ]
                            sel = f'[data-fmu-upload-uid="{esc_uid}"]'
                            try:
                                self.set_input_files(sel, flist)
                                esc["handled"] = True
                                did_host_upload = True
                            except (OSError, RuntimeError, TimeoutError, ValueError) as up_exc:
                                esc["handled"] = True
                                errs_list = list(res.get("errors") or [])
                                errs_list.append(str(up_exc))
                                res["errors"] = errs_list
                                break
                        if did_host_upload:
                            try:
                                refresh_opts = {
                                    "agent": batch_arg.get("agent") or "default",
                                    "query": batch_arg.get("query") or "",
                                    "fullTable": bool(batch_arg.get("fullTable")),
                                    "fullPage": bool(batch_arg.get("fullPage")),
                                    "useDiff": bool(res.get("useDiff")),
                                }
                                refreshed = self._rpc(
                                    "evaluate",
                                    {
                                        "expression": "opts => window.__fmu && window.__fmu.refreshAfterOcr ? window.__fmu.refreshAfterOcr(opts) : null",
                                        "arg": refresh_opts,
                                    },
                                    timeout=10.0,
                                )
                                if isinstance(refreshed, dict):
                                    for k in ("crc", "seq", "count", "lines"):
                                        if k in refreshed and refreshed[k] is not None:
                                            res[k] = refreshed[k]
                            except _BROWSER_OPS_ERRORS:
                                pass
                if res.get("url"):
                    self.url = str(res["url"])
                if "title" in res:
                    self.title = str(res.get("title") or "")
                if isinstance(res.get("preview"), dict) and self._on_preview is not None:
                    try:
                        self._on_preview(res["preview"], self.url)
                    except _BROWSER_OPS_ERRORS:
                        pass
            return res
        return self._rpc(
            "evaluate",
            {"expression": expr_str, "arg": arg},
        )

    def close(self, *, force: bool = False, ledger_claims: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        if not self._closed:
            self._closed = True
            try:
                params: dict[str, Any] = {}
                if force:
                    params["force"] = True
                if ledger_claims:
                    params["ledgerClaims"] = ledger_claims
                res = self._rpc("closeTab", params, timeout=4.0)
                return res if isinstance(res, dict) else {"closed": True}
            except _BROWSER_OPS_ERRORS:
                pass
        return {"closed": False}
