# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for multi-profile MV3 WebSocket bridge multiplexing and per-profile routing."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS_DIR = ROOT / "tests"
for p in (SRC, TESTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from _bg_harness import spawn_bg_node, stop_bg_node  # noqa: E402
from fmu.browser_engine import BrowserEngine  # noqa: E402
from fmu.browser_runtime_js import IN_PAGE_RUNTIME_JS  # noqa: E402
from fmu.cli import can_connect_runtime_daemon  # noqa: E402
from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402
from fmu.ext_bridge import ExtensionWebSocketBridge  # noqa: E402


def _send_masked_frame(sock: socket.socket, fin: int, opcode: int, payload: bytes) -> None:
    mask = b"\x37\xfa\x21\x3d"
    hdr = bytearray([(0x80 if fin else 0) | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        hdr.append(0x80 | n)
    elif n <= 65535:
        hdr.append(0x80 | 126)
        hdr.extend(struct.pack("!H", n))
    else:
        hdr.append(0x80 | 127)
        hdr.extend(struct.pack("!Q", n))
    hdr.extend(mask)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(hdr) + masked)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf.extend(chunk)
    return bytes(buf)


def _recv_server_text(sock: socket.socket) -> str:
    while True:
        hdr = _recv_exact(sock, 2)
        opcode = hdr[0] & 0x0F
        ln = hdr[1] & 0x7F
        if ln == 126:
            ln = struct.unpack("!H", _recv_exact(sock, 2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", _recv_exact(sock, 8))[0]
        data = _recv_exact(sock, ln) if ln else b""
        if opcode == 0x8:
            raise ConnectionError("close frame")
        if opcode == 0x9:
            _send_masked_frame(sock, 1, 0xA, data)
            continue
        if opcode == 0x1:
            return data.decode("utf-8")


class _MockMv3ProfileClient:
    """In-process RFC 6455 mock Chrome profile MV3 extension client."""

    def __init__(
        self,
        port: int,
        *,
        name: str,
        window_id: int,
        tabs: list[dict[str, Any]],
        extensions: list[dict[str, Any]] | None = None,
        self_id: str = "nhacnonhgmkanllaelalfcgokogcbokj",
        profile_id: str = "",
        allow_file_access: bool = True,
        send_window_ids_in_hello: bool = False,
    ) -> None:
        self.port = port
        self.name = name
        self.window_id = window_id
        self.tabs: list[dict[str, Any]] = [dict(t) for t in tabs]
        self.extensions: list[dict[str, Any]] = [dict(e) for e in (extensions or [])]
        self.self_id = self_id
        self.profile_id = profile_id
        self.allow_file_access = allow_file_access
        self.send_window_ids_in_hello = send_window_ids_in_hello
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.next_tab_id = max([int(t["tabId"]) for t in self.tabs], default=window_id + 10) + 1
        self.sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.closed = threading.Event()
        self.delay_methods: dict[str, float] = {}

    def connect(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect(("127.0.0.1", self.port))
        ws_key = base64.b64encode(f"fmu-mp-{self.name}-{time.time_ns()}".encode("utf-8")[:16]).decode("ascii")
        sock.sendall(
            (
                f"GET /ext HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode("ascii")
        )
        hs = sock.recv(1024).decode("latin1")
        expected = base64.b64encode(
            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected not in hs:
            raise AssertionError(f"Bad WS handshake: {hs!r}")
        hello: dict[str, Any] = {
            "type": "hello",
            "client": "fmu-mv3-extension",
            "version": "0.9.2",
            "allowFileSchemeAccess": self.allow_file_access,
        }
        if self.profile_id:
            hello["profileId"] = self.profile_id
        if self.send_window_ids_in_hello:
            hello["windowIds"] = [self.window_id]
        _send_masked_frame(sock, 1, 0x1, json.dumps(hello).encode("utf-8"))
        self.sock = sock
        self._thread = threading.Thread(target=self._loop, name=f"mock-{self.name}", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        assert self.sock is not None
        try:
            while not self._stop.is_set():
                raw = _recv_server_text(self.sock)
                msg = json.loads(raw)
                req_id = msg.get("id")
                method = str(msg.get("method") or "")
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                self.calls.append((method, params))
                delay = self.delay_methods.get(method, 0.0)
                if delay > 0:
                    time.sleep(delay)
                try:
                    res = self._dispatch(method, params)
                    resp = {"id": req_id, "result": res}
                except Exception as exc:
                    resp = {"id": req_id, "error": str(exc)}
                _send_masked_frame(self.sock, 1, 0x1, json.dumps(resp).encode("utf-8"))
        except Exception:
            pass
        finally:
            self.closed.set()

    def _find_tab(self, tid: int) -> dict[str, Any] | None:
        for t in self.tabs:
            if int(t["tabId"]) == int(tid):
                return t
        return None

    def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "sweepTabs":
            return {"tabs": self.tabs, "reapedTabs": []}
        if method == "reapAgentTabs":
            return {"reapedTabs": [{"tabId": t["tabId"]} for t in params["tabs"]]}
        if method == "restoreTabClaims":
            return {"restored": [t["tabId"] for t in params["claims"]]}
        if method == "listTabs":
            wid = params.get("windowId")
            q = str(params.get("query") or params.get("window") or "").strip().lower()
            out = []
            for t in self.tabs:
                if wid is not None and int(t["windowId"]) != int(wid):
                    continue
                if q and q not in str(t.get("url", "")).lower() and q not in str(t.get("title", "")).lower():
                    continue
                out.append(dict(t))
            return {"tabs": out}
        if method == "getTab":
            explicit = params.get("chromeTabId") if params.get("chromeTabId") is not None else params.get("tabId")
            if explicit is not None:
                t = self._find_tab(int(explicit))
                if t is None:
                    if params.get("allowMissing"):
                        return {"found": False}
                    raise RuntimeError(f"No tab with id {explicit} in {self.name}")
                return {"found": True, **t}
            wid = params.get("windowId")
            pat = str(params.get("urlPattern") or params.get("query") or params.get("window") or "").strip().lower()
            for t in self.tabs:
                if wid is not None and int(t["windowId"]) != int(wid):
                    continue
                if pat and pat not in str(t.get("url", "")).lower() and pat not in str(t.get("title", "")).lower():
                    continue
                return {"found": True, **t}
            if params.get("allowMissing"):
                return {"found": False}
            raise RuntimeError(f"No matching tab in {self.name}")
        if method == "getTabInfo":
            t = self._find_tab(int(params["tabId"]))
            if t is None:
                return {"found": False}
            return {"found": True, **t}
        if method == "evaluate":
            t = self._find_tab(int(params["tabId"]))
            if t is None:
                raise RuntimeError(f"No tab with id {params['tabId']} in {self.name}")
            return {"profile": self.name, "tabId": t["tabId"], "title": t["title"], "expr": params.get("expression")}
        if method == "executeBatch":
            t = self._find_tab(int(params["tabId"]))
            if t is None:
                raise RuntimeError(f"No tab with id {params['tabId']} in {self.name}")
            return {
                "ok": True,
                "profile": self.name,
                "tabId": t["tabId"],
                "hadRuntimeJs": "runtimeJs" in params,
                "guarded": bool(params.get("formTarget")),
                "url": t["url"],
                "title": t["title"],
            }
        if method == "createBrowserTab":
            if "chromeTabId" in params:
                tab = self._find_tab(params["chromeTabId"])
                if tab is None:
                    raise RuntimeError("No Chrome tab found")
                return {**tab, "reused": True}
            url = str(params.get("url") or "about:blank")
            new_tid = self.next_tab_id
            self.next_tab_id += 1
            rec = {
                "tabId": new_tid,
                "windowId": self.window_id,
                "groupId": -1,
                "groupTitle": str(params.get("sessionName") or "Agent"),
                "active": False,
                "discarded": False,
                "status": "complete",
                "url": url,
                "title": f"{self.name}:{url}",
            }
            self.tabs.append(rec)
            return rec
        if method == "closeTab":
            tid = int(params["tabId"])
            before = len(self.tabs)
            self.tabs = [t for t in self.tabs if int(t["tabId"]) != tid]
            return {"closed": len(self.tabs) < before}
        if method == "listExtensions":
            return {"extensions": [dict(e) for e in self.extensions], "selfId": self.self_id}
        if method == "setExtensionEnabled":
            eid = str(params.get("id") or "")
            enabled = bool(params.get("enabled"))
            if not enabled and eid == self.self_id:
                raise RuntimeError(f"Refusing to disable the active Faster Mac Use bridge extension ({self.self_id})")
            for e in self.extensions:
                if e["id"] == eid:
                    e["enabled"] = enabled
                    return dict(e)
            raise RuntimeError(f"Extension {eid} not found in {self.name}")
        if method == "reloadExtension":
            return {"reloading": True, "profile": self.name}
        if method == "bgFetch":
            return {"ok": True, "status": 200, "url": str(params.get("url") or ""), "profile": self.name, "windowId": self.window_id}
        if method == "ping":
            return {"pong": True, "attachedTabs": [t["tabId"] for t in self.tabs], "allowFileSchemeAccess": self.allow_file_access}
        raise RuntimeError(f"Unknown method {method}")


class TestBridgePortConflict(unittest.TestCase):
    def test_isolated_socket_defaults_to_ephemeral_bridge(self) -> None:
        with mock.patch.dict(os.environ, {"FMU_RUNTIME_SOCK": "/tmp/fmu-ephemeral-test.sock"}):
            os.environ.pop("FMU_BRIDGE_PORT", None)
            bridge = ExtensionWebSocketBridge()
            self.addCleanup(bridge.shutdown)
            self.assertEqual(bridge.preferred_port, 0)
            self.assertNotIn(bridge.port, (0, 19222))
            self.assertIsNone(bridge.port_fallback_reason)

    def test_isolated_socket_honors_explicit_bridge_port(self) -> None:
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
        with mock.patch.dict(os.environ, {"FMU_RUNTIME_SOCK": "/tmp/other.sock", "FMU_BRIDGE_PORT": str(port)}):
            bridge = ExtensionWebSocketBridge()
            self.addCleanup(bridge.shutdown)
            self.assertEqual(bridge.port, port)

    def test_shared_bridge_reclaims_port_only_after_last_client_disconnects(self) -> None:
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            reserved.listen()
            port = reserved.getsockname()[1]
            with mock.patch.dict(os.environ, {"FMU_RUNTIME_SOCK": "/tmp/fmu-runtime.sock"}), \
                    mock.patch("fmu.ext_bridge.SHARED_BRIDGE_PORT", port):
                os.environ.pop("FMU_BRIDGE_PORT", None)
                bridge = ExtensionWebSocketBridge()
                self.addCleanup(bridge.shutdown)
            self.assertNotEqual(bridge.port, port)
            self.assertIsNotNone(bridge.port_fallback_reason)
            client = _MockMv3ProfileClient(bridge.port, name="Test", profile_id="fixture", window_id=2, tabs=[])
            client.connect()
            self.addCleanup(client.close)
            self.assertTrue(bridge.wait_connected(timeout=2))
        bridge.ensure_preferred_port()
        self.assertNotEqual(bridge.port, port)
        client.close()
        deadline = time.monotonic() + 4
        while bridge.port != port and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(bridge.port, port)
        self.assertIsNone(bridge.port_fallback_reason)
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass

    def test_unidentified_listener_is_not_reported_as_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            with mock.patch.dict(os.environ, {"FMU_RUNTIME_SOCK": f"{tmp}/absent.sock"}):
                engine = BrowserEngine()
                self.addCleanup(engine.shutdown)
                engine._ext_bridge_inst = ExtensionWebSocketBridge(preferred_port=port)
                self.assertNotEqual(engine.bridge_port, port)
                with self.assertRaises(RuntimeError) as error:
                    engine._should_use_extension_bridge("extension")
                self.assertIn(f"port {port} held by an unidentified listener", str(error.exception))
                self.assertNotIn("daemon", str(error.exception))

    def test_route_to_runtime_only_when_it_owns_the_conflicting_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            with socket.socket() as reserved:
                reserved.bind(("127.0.0.1", 0))
                port = reserved.getsockname()[1]
            path = f"{tmp}/runtime.sock"
            env = {
                "FMU_RUNTIME_SOCK": path,
                "FMU_BRIDGE_PORT": str(port),
                "FMU_BRIDGE_COLD_WAIT_S": "0",
                "FMU_LOG_DIR": tmp,
            }
            with mock.patch.dict(os.environ, env), subprocess.Popen(
                [sys.executable, str(ROOT / "bin/fmu"), "--daemon", path]
            ) as daemon:
                try:
                    deadline = time.monotonic() + 10
                    while not can_connect_runtime_daemon(path) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    # The daemon listens on its Unix socket before binding the bridge.
                    # A status response confirms it has acquired the intended TCP port.
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                        probe.settimeout(5)
                        probe.connect(path)
                        probe.sendall(b'{"bridgeStatus":true}\n')
                        with probe.makefile("r", encoding="utf-8") as reply:
                            self.assertIn(f"connected=false port={port} ", reply.readline())
                    engine = BrowserEngine()
                    self.addCleanup(engine.shutdown)
                    bridge = engine.ensure_bridge()
                    self.assertNotEqual(bridge.port, port)
                    self.assertIs(bridge.daemon_bridge_status(), False)
                    self.assertIn("FMU runtime daemon", engine._extension_diagnostic_error())
                    client = _MockMv3ProfileClient(port, name="Live", profile_id="live", window_id=15, tabs=[])
                    client.connect()
                    self.addCleanup(client.close)
                    self.assertTrue(engine._should_use_extension_bridge("extension"))
                    response = engine.bg_fetch("https://example.test/data", {"profile": "live"})
                    self.assertEqual(response["profile"], "Live", response)
                    self.assertEqual([method for method, params in client.calls], ["bgFetch"])
                    unrelated = ExtensionWebSocketBridge(preferred_port=other.getsockname()[1])
                    self.addCleanup(unrelated.shutdown)
                    self.assertIsNone(unrelated.daemon_bridge_status())
                    self.assertFalse(unrelated.is_connected())
                finally:
                    daemon.terminate()


class TestMultiProfileBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = ExtensionWebSocketBridge(preferred_port=0)
        self.clients: list[_MockMv3ProfileClient] = []

    def tearDown(self) -> None:
        for c in self.clients:
            c.close()
        self.bridge.shutdown()

    def _make_two_profiles(self) -> tuple[_MockMv3ProfileClient, _MockMv3ProfileClient]:
        default_prof = _MockMv3ProfileClient(
            self.bridge.port,
            name="Default",
            window_id=563991005,
            profile_id="prof-default",
            allow_file_access=True,
            send_window_ids_in_hello=True,
            tabs=[
                {
                    "tabId": 101,
                    "windowId": 563991005,
                    "groupId": -1,
                    "groupTitle": "",
                    "active": True,
                    "discarded": False,
                    "status": "complete",
                    "url": "https://github.com/lifan-builds",
                    "title": "GitHub Default",
                },
                {
                    "tabId": 102,
                    "windowId": 563991005,
                    "groupId": -1,
                    "groupTitle": "",
                    "active": False,
                    "discarded": False,
                    "status": "complete",
                    "url": "https://mail.google.com/",
                    "title": "Gmail Default",
                },
            ],
            extensions=[
                {"id": "nhacnonhgmkanllaelalfcgokogcbokj", "name": "Faster Mac Use — Agent Bridge", "enabled": True, "type": "extension", "version": "0.9.2"},
                {"id": "offerlove00000000000000000000000", "name": "Offer.love", "enabled": True, "type": "extension", "version": "1.0.0"},
                {"id": "sharedext00000000000000000000000", "name": "Shared Helper", "enabled": True, "type": "extension", "version": "2.0.0"},
            ],
        )
        profile5 = _MockMv3ProfileClient(
            self.bridge.port,
            name="Profile 5",
            window_id=563994152,
            profile_id="prof-5",
            allow_file_access=False,
            send_window_ids_in_hello=True,
            tabs=[
                {
                    "tabId": 201,
                    "windowId": 563994152,
                    "groupId": -1,
                    "groupTitle": "",
                    "active": True,
                    "discarded": False,
                    "status": "complete",
                    "url": "https://x.com/settings/profile",
                    "title": "Home / X",
                },
                {
                    "tabId": 202,
                    "windowId": 563994152,
                    "groupId": -1,
                    "groupTitle": "",
                    "active": False,
                    "discarded": False,
                    "status": "complete",
                    "url": "https://app.unifans.io/pagesetting/profile",
                    "title": "Page Setting - UniFans",
                },
            ],
            extensions=[
                {"id": "nhacnonhgmkanllaelalfcgokogcbokj", "name": "Faster Mac Use — Agent Bridge", "enabled": True, "type": "extension", "version": "0.9.2"},
                {"id": "rabbywallet000000000000000000000", "name": "Rabby Wallet", "enabled": True, "type": "extension", "version": "0.93.0"},
                {"id": "sharedext00000000000000000000000", "name": "Shared Helper", "enabled": True, "type": "extension", "version": "2.0.0"},
            ],
        )
        self.clients.extend([default_prof, profile5])
        default_prof.connect()
        profile5.connect()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.bridge.connected_client_count() == 2:
                st = self.bridge.get_status()
                if all(c.get("profileId") for c in st.get("clients", [])):
                    break
            time.sleep(0.02)
        self.assertEqual(self.bridge.connected_client_count(), 2)
        return default_prof, profile5

    def test_reap_and_restore_stay_with_matching_profile_even_on_partial_reconnect(self) -> None:
        first, second = self._make_two_profiles()
        second.tabs[0]["tabId"] = 101
        sweep = self.bridge.call_rpc("sweepTabs", {"dryRun": True})
        shared = [r for r in sweep["tabs"] if r["tabId"] == 101]
        self.assertEqual({r["profileId"] for r in shared}, {"prof-default", "prof-5"})
        a, b = sorted(shared, key=lambda r: r["profileId"], reverse=True)
        self.bridge.call_rpc("restoreTabClaims", {"claims": [a]})
        self.assertEqual(first.calls[-1], ("restoreTabClaims", {"claims": [a]}))
        self.assertFalse(any(m == "restoreTabClaims" for m, _ in second.calls))
        res = self.bridge.call_rpc("reapAgentTabs", {"tabs": [a, b]})
        self.assertEqual(first.calls[-1][1]["tabs"], [a])
        self.assertEqual(second.calls[-1][1]["tabs"], [b])
        self.assertEqual({r["profileId"] for r in res["reapedTabs"]}, {"prof-default", "prof-5"})
        second.close()
        deadline = time.monotonic() + 3
        while self.bridge.connected_client_count() != 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.bridge.connected_client_count(), 1)
        count = len(first.calls)
        skipped = self.bridge.call_rpc("reapAgentTabs", {"tabs": [b]})
        self.assertEqual(skipped["skipped"][0]["profileId"], "prof-5")
        self.assertEqual(len(first.calls), count)

    def test_empty_profile_is_reported_but_failed_sweep_is_not(self) -> None:
        first, second = self._make_two_profiles()
        first.tabs.clear()
        call = self.bridge._call_rpc_on_client

        def fail_second(client, method, *args, **kwargs):
            if client.profile_id == second.profile_id and method == "sweepTabs":
                raise ConnectionError("fixture disconnected")
            return call(client, method, *args, **kwargs)

        with mock.patch.object(self.bridge, "_call_rpc_on_client", side_effect=fail_second):
            result = self.bridge.call_rpc("sweepTabs", {"dryRun": True})
        self.assertEqual(result["tabs"], [])
        self.assertEqual(result["sweptProfiles"], [first.profile_id])

    def test_explicit_close_ack_retires_only_the_receiving_profiles_id(self) -> None:
        first, _ = self._make_two_profiles()
        events = []
        self.bridge.on_event = events.append
        self.bridge.call_rpc("listTabs", {})
        self.bridge.call_rpc("closeTab", {"tabId": 102})
        removed = [(e["profileId"], e["tabId"]) for e in events if e["type"] == "tabRemoved"]
        self.assertEqual(removed, [(first.profile_id, 102)])

    def test_guarded_fills_never_reach_stale_or_fallback_clients(self) -> None:
        clients = self._make_two_profiles()
        self.bridge.call_rpc("listTabs", {})
        for tid, error in ((201, "lacks form target binding"), (999, "No Chrome tab")):
            with self.assertRaisesRegex(RuntimeError, error):
                self.bridge.call_rpc("executeBatch", {
                    "tabId": tid, "formTarget": {"tabId": tid, "origin": "http://127.0.0.1:8011"},
                    "guardedSteps": [{"op": "fill", "selector": "#fn", "value": "dummy"}],
                })
        batch = {"steps": [{"op": "fill", "selector": "#fn", "value": "dummy"}]}
        with self.assertRaisesRegex(RuntimeError, "lacks form target binding"):
            self.bridge.call_rpc("executeBatch", {"tabId": 201, **batch})
        with self.assertRaisesRegex(RuntimeError, "lacks form target binding"):
            self.bridge.call_rpc("createBrowserTab", {"url": "http://127.0.0.1:8011", "batchReq": batch})
        for client in clients:
            self.assertNotIn("executeBatch", [m for m, _ in client.calls])
            self.assertNotIn("createBrowserTab", [m for m, _ in client.calls])

    def test_profile_precedes_tab_cache_and_stays_bound_on_reuse(self) -> None:
        from fmu.ext_bridge import _ExtensionPageAdapter

        first, second = self._make_two_profiles()
        first.tabs.append(dict(first.tabs[0], tabId=201))
        self.bridge.call_rpc("listTabs", {"profile": first.profile_id})
        self.bridge.call_rpc("listTabs", {"profile": second.profile_id})
        selected = {"chromeTabId": 201, "profile": first.profile_id}
        self.assertEqual(self.bridge.call_rpc("getTab", selected)["profileId"], first.profile_id)
        self.bridge.call_rpc("listTabs", {"profile": second.profile_id})
        self.assertEqual(self.bridge.call_rpc("createBrowserTab", selected)["profileId"], first.profile_id)
        page = _ExtensionPageAdapter(self.bridge, 201, profile_id=first.profile_id)
        self.bridge.call_rpc("listTabs", {"profile": second.profile_id})
        self.assertEqual(page._rpc("executeBatch", {"steps": []})["profile"], first.name)

    def test_tab_reuse_and_lookup_honor_profile_and_window(self) -> None:
        first, second = self._make_two_profiles()
        url = "http://127.0.0.1:8011/fixture"
        first.tabs[0]["url"] = second.tabs[0]["url"] = url
        rt = FasterMacUseRuntime()
        rt.browser._ext_bridge_inst = self.bridge
        self.addCleanup(rt.shutdown)
        cua = rt.cua
        tab = cua.getTab({"chromeTabId": 101, "profile": first.profile_id})
        reuse = {"mode": "extension", "reuseExisting": True}
        for conflict in ({"profile": second.profile_id}, {"windowId": second.window_id}):
            with self.assertRaises((ValueError, RuntimeError)):
                cua.createBrowserTab({**reuse, "chromeTabId": 101, **conflict})
            for selector in ({"chromeTabId": 101}, {"session": "101"}, {"session": tab.tab_id}):
                with self.assertRaises((ValueError, RuntimeError)):
                    cua.getTab({**selector, **conflict})
            with self.assertRaises((ValueError, RuntimeError)):
                cua.getTab(tab.tab_id, **conflict)

        same = {"profile": first.profile_id, "windowId": first.window_id}
        for criteria, kwargs in (
            (101, {"chromeTabId": 201}),
            ({"profile": first.profile_id, "url": url}, {"profile": second.profile_id}),
            ({"chromeTabId": 101}, {"chromeTabId": 201}),
            ({"chromeTabId": 101, **same}, {"windowId": second.window_id}),
        ):
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                cua.getTab(criteria, **kwargs)
        self.assertIs(cua.getTab(101, chromeTabId=101, **same), tab)
        self.assertIs(cua.getTab({"chromeTabId": 101, **same}, chromeTabId=101, windowId=first.window_id), tab)
        self.assertIs(cua.getTab({"session": "101", **same}), tab)
        self.assertIs(cua.createBrowserTab({**reuse, "chromeTabId": 101, **same}), tab)
        target = {**reuse, "chromeTabId": 101, **same}
        for direct in (False, True):
            opts = {**target, "reuseExisting": not direct}
            for conflicting in ({"chromeTabId": 201}, {"windowId": second.window_id},
                                {"profile": second.profile_id}, {"mode": "headless"}):
                with self.assertRaisesRegex(ValueError, "Conflicting"):
                    cua.createBrowserTab(opts, **conflicting)
        self.assertIs(cua.createBrowserTab(target, chromeTabId=101, windowId=first.window_id), tab)
        with self.assertRaisesRegex(ValueError, "path"):
            cua.getTab({"session": tab.tab_id, "url": url + "/other"})
        other = cua.getTab({"url": url, "profile": second.profile_id})
        self.assertEqual(other.chromeTabId, 201)
        self.assertIs(cua.createBrowserTab({**reuse, "url": url, **same}), tab)
        self.assertIs(cua.createBrowserTab({**reuse, "url": url, "profile": second.profile_id}), other)
        for target in ("http://127.0.0.1:8012", "https://127.0.0.1:8011"):
            opts = {**reuse, "url": target, **same}
            with self.assertRaisesRegex(ValueError, "origin"):
                cua.createBrowserTab({**opts, "chromeTabId": 101})
            with self.assertRaisesRegex(ValueError, "origin"):
                cua.getTab({**opts, "chromeTabId": 101})
            with self.assertRaisesRegex(ValueError, "origin"):
                cua.createBrowserTab({**opts, "chromeTabId": 101, "session": tab.tab_id})
            new = cua.createBrowserTab(opts)
            self.assertNotEqual(new.chromeTabId, tab.chromeTabId)
            self.assertEqual(new.url(), target)

    def test_replaced_tab_rebinds_without_retargeting_old_handles(self) -> None:
        first, second = self._make_two_profiles()
        rt = FasterMacUseRuntime()
        rt.browser._ext_bridge_inst = self.bridge
        self.addCleanup(rt.shutdown)
        origin = "https://fixture.invalid"
        first.tabs[0]["url"] = origin + "/form"
        dispatch = first._dispatch

        def mv3(method, params):
            result = dispatch(method, params)
            if method == "executeBatch" and params.get("returnRawEval"):
                result["rawEvalValues"] = [origin]
            return result

        first._dispatch = mv3
        tab = rt.cua.getTab(101, profile=first.profile_id)
        for new_id in (302, 303):
            old, old_id = tab, tab.chromeTabId
            self.assertIs(rt.cua.getTab(old_id), old)
            plan = {"chromeTabId": old_id, "formDocument": "old", "documentToken": "old"}
            if old_id == 101:
                old.fill("#field", "pending")
            first.tabs[0]["tabId"] = new_id
            rt.browser._on_extension_event({
                "type": "tabReplaced", "profileId": first.profile_id, "oldTabId": old_id, "newTabId": new_id,
            })
            # A replacement can arrive after lookup but before binding.
            with mock.patch.object(rt.browser, "attach_existing_tab", return_value=rt.browser._tabs[old.tab_id]):
                with self.assertRaisesRegex(ValueError, "chromeTabId"):
                    rt.cua.getTab(old_id)
            tab = rt.cua.getTab(new_id)
            self.assertIsNot(tab, old)
            self.assertEqual((tab.tab_id, tab.chromeTabId, tab.profile), (old.tab_id, new_id, first.profile_id))
            self.assertFalse(tab.has_pending())
            self.assertEqual(tab.evalValue("location.origin"), origin)
            self.assertIs(rt.cua.getTab(str(new_id)), tab)
            self.assertIs(rt.cua.createBrowserTab("extension", chromeTabId=new_id, reuseExisting=True), tab)
            self.assertEqual(old.chromeTabId, old_id)
            with self.assertRaisesRegex(ValueError, "chromeTabId"):
                old.evalValue("location.origin")
            with self.assertRaisesRegex(ValueError, "chromeTabId"):
                old.keep()
            with self.assertRaisesRegex(ValueError, "chromeTabId"):
                old.close()
            with mock.patch.object(rt.browser, "close_agent_tabs") as close:
                with self.assertRaisesRegex(ValueError, "chromeTabId"):
                    rt.cua.closeMyTabs(tabs=[old])
                close.assert_not_called()
            with mock.patch.object(tab, "prepareAutofill") as prepare:
                with self.assertRaisesRegex(ValueError, "chromeTabId"):
                    rt.cua.prepareAutofill(old, {"profile": first.profile_id})
                prepare.assert_not_called()
            with self.assertRaisesRegex(ValueError, "tab mismatch"):
                tab.applyAutofill(plan, {})
            with self.assertRaisesRegex(ValueError, "document changed"):
                tab.applyAutofill(dict(plan, chromeTabId=new_id, documentToken="other"), {})
            with self.assertRaises(RuntimeError):
                rt.cua.getTab(new_id, profile=second.profile_id)
            self.assertIs(rt.cua.getTab(new_id, profile=first.profile_id, windowId=first.window_id), tab)

    def test_new_extension_handle_is_pinned_before_first_id_read(self) -> None:
        first, _ = self._make_two_profiles()
        rt = FasterMacUseRuntime()
        rt.browser._ext_bridge_inst = self.bridge
        self.addCleanup(rt.shutdown)
        url = "https://fixture.invalid/"
        old = rt.cua.createBrowserTab("extension", url, profile=first.profile_id)
        for new_id, selector in enumerate((old.tab_id, None, url, "fixture.invalid"), 305):
            original = first.tabs[-1]["tabId"]
            first.tabs[-1]["tabId"] = new_id
            rt.browser._on_extension_event({
                "type": "tabReplaced", "profileId": first.profile_id, "oldTabId": original, "newTabId": new_id,
            })
            self.assertEqual(old.chromeTabId, original)
            with self.assertRaisesRegex(ValueError, "chromeTabId"):
                old.evalValue("location.origin")
            fresh = rt.cua.getTab(selector)
            self.assertIsNot(fresh, old)
            self.assertIs(fresh, rt.cua.getTab(new_id))
            old = fresh

    def test_implicit_sessions_distinguish_same_tab_id_across_profiles(self) -> None:
        first, second = self._make_two_profiles()
        second.tabs[0]["tabId"] = 101
        for client in self.bridge._snapshot_clients():
            client.hello_info["formTargets"] = True
        self.bridge.call_rpc("listTabs", {})
        rt = FasterMacUseRuntime()
        rt.browser._ext_bridge_inst = self.bridge
        self.addCleanup(rt.shutdown)
        fill = {"op": "fill", "selector": "#field", "value": "blue"}
        request = {"chromeTabId": 101, "steps": [fill], "ocr": False}
        for client, filters in (
            (first, {"profile": first.profile_id}),
            (second, {"profile": second.profile_id, "windowId": second.window_id}),
            (first, {"windowId": first.window_id}),
            (second, {"profile": second.profile_id}),
        ):
            first.calls.clear()
            second.calls.clear()
            rt.execute({**request, **filters})
            self.assertEqual(
                [(c.name, p["tabId"]) for c in (first, second)
                 for method, p in c.calls if method == "executeBatch" and p.get("guardedSteps")],
                [(client.name, 101)],
            )
        by_window = rt.cua.getTab({"chromeTabId": 101, "windowId": second.window_id})
        self.assertEqual(by_window.profile, second.profile_id)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            rt.cua.getTab(101)
        other = rt.cua.getTab(101, profile=first.profile_id)
        with mock.patch.dict(rt.browser._tabs, {by_window.tab_id: rt.browser._tabs[other.tab_id]}):
            with self.assertRaisesRegex(ValueError, "profile"):
                by_window.evalValue("location.origin")
        self.bridge.call_rpc("listTabs", {"profile": first.profile_id})
        self.assertIs(rt.cua.getTab({"session": by_window.tab_id, "url": second.tabs[0]["url"]}), by_window)
        with self.assertRaisesRegex(ValueError, "origin"):
            rt.cua.getTab({"session": by_window.tab_id, "url": "https://unrelated.example/"})
        with self.assertRaisesRegex(ValueError, "profile"):
            rt.execute({**request, "profile": first.profile_id, "steps": [{**fill, "profile": second.profile_id}]})

    def test_chrome_form_batch_pins_origin_and_document_across_spa_steps(self) -> None:
        first, second = self._make_two_profiles()
        url = "http://127.0.0.1:8011"
        first.tabs[0]["url"] = url
        second.tabs[0]["url"] = url
        for client in self.bridge._snapshot_clients():
            client.hello_info["formTargets"] = True
        self.bridge.call_rpc("listTabs", {})
        rt = FasterMacUseRuntime()
        rt.browser._ext_bridge_inst = self.bridge
        self.addCleanup(rt.shutdown)
        rt.execute({"session": "t1", "chromeTabId": 101, "ocr": False})
        fill = {"op": "fill", "selector": "#field", "value": "blue"}
        request = {"mode": "extension", "steps": [fill], "ocr": False, "chromeTabId": 101}
        first.calls.clear()
        with self.assertRaisesRegex(ValueError, "origin"):
            rt.execute({**request, "url": "http://127.0.0.1:8012/checkout", "reuseExisting": True})
        self.assertFalse(any(m == "executeBatch" for m, _ in first.calls))

        first.tabs[0]["url"] = url + "/address?step=2#city"
        for client, extra in (
            (first, {}), (first, {"session": "t1", "reuseExisting": True}),
            (second, {"chromeTabId": 201, "reuseExisting": True}),
        ):
            client.calls.clear()
            rt.execute({**request, "url": url + "/checkout", "formDocument": "doc", **extra})
            sent = [p for m, p in client.calls if m == "executeBatch" and p.get("guardedSteps")]
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["formTarget"], {
                "tabId": extra.get("chromeTabId", 101), "origin": url, "document": "doc",
            })

    def test_simultaneous_clients_list_tabs_and_route_rpcs(self) -> None:
        default_prof, profile5 = self._make_two_profiles()

        # Both remain connected (neither evicted the other)
        time.sleep(0.05)
        self.assertFalse(default_prof.closed.is_set())
        self.assertFalse(profile5.closed.is_set())
        st = self.bridge.get_status()
        self.assertTrue(st["connected"])
        self.assertEqual(st["clientCount"], 2)
        self.assertEqual(len(st["clients"]), 2)

        # listTabs merges tabs from both profiles
        listed = self.bridge.call_rpc("listTabs", {}, timeout=3.0)
        tab_ids = [t["tabId"] for t in listed["tabs"]]
        win_ids = {t["windowId"] for t in listed["tabs"]}
        self.assertEqual(tab_ids, [101, 102, 201, 202])
        self.assertEqual(win_ids, {563991005, 563994152})

        # Tab-targeted evaluate routes strictly to the owning profile
        default_prof.calls.clear()
        profile5.calls.clear()
        res_a = self.bridge.call_rpc("evaluate", {"tabId": 101, "expression": "document.title"}, timeout=3.0)
        res_b = self.bridge.call_rpc("evaluate", {"tabId": 202, "expression": "document.title"}, timeout=3.0)
        self.assertEqual(res_a["profile"], "Default")
        self.assertEqual(res_a["title"], "GitHub Default")
        self.assertEqual(res_b["profile"], "Profile 5")
        self.assertEqual(res_b["title"], "Page Setting - UniFans")
        self.assertEqual([m for m, _ in default_prof.calls], ["evaluate"])
        self.assertEqual([m for m, _ in profile5.calls], ["evaluate"])

        # Per-tab allowFileSchemeAccess reflects each owning profile
        self.assertTrue(self.bridge.allow_file_scheme_access_for_tab(101))
        self.assertFalse(self.bridge.allow_file_scheme_access_for_tab(202))

    def test_refresh_on_miss_and_per_client_runtime_js(self) -> None:
        default_prof, profile5 = self._make_two_profiles()

        # Dynamically add a newly opened tab in Profile 5 AFTER initial connect (never listed yet)
        profile5.tabs.append(
            {
                "tabId": 299,
                "windowId": 563994152,
                "groupId": -1,
                "groupTitle": "",
                "active": False,
                "discarded": False,
                "status": "complete",
                "url": "https://www.pixiv.net/users/123",
                "title": "Pixiv User",
            }
        )
        res = self.bridge.call_rpc("evaluate", {"tabId": 299, "expression": "document.title"}, timeout=3.0)
        self.assertEqual(res["profile"], "Profile 5")
        self.assertEqual(res["title"], "Pixiv User")

        # Per-client runtimeJs injection: first executeBatch on each profile sends runtimeJs; second omits it
        b1 = self.bridge.call_rpc("executeBatch", {"tabId": 101, "runtimeVersion": "v-test"}, timeout=3.0)
        b2 = self.bridge.call_rpc("executeBatch", {"tabId": 299, "runtimeVersion": "v-test"}, timeout=3.0)
        b1_again = self.bridge.call_rpc("executeBatch", {"tabId": 101, "runtimeVersion": "v-test"}, timeout=3.0)
        b2_again = self.bridge.call_rpc("executeBatch", {"tabId": 299, "runtimeVersion": "v-test"}, timeout=3.0)
        self.assertTrue(b1["hadRuntimeJs"])
        self.assertTrue(b2["hadRuntimeJs"])
        self.assertFalse(b1_again["hadRuntimeJs"])
        self.assertFalse(b2_again["hadRuntimeJs"])

    def test_fused_creation_after_failed_other_version_proxy_batch(self) -> None:
        first, second = self._make_two_profiles()
        engine = BrowserEngine()
        self.addCleanup(engine.shutdown)
        engine._ext_bridge_inst = self.bridge
        dispatch = first._dispatch
        cached = ""

        def mv3(method, params):
            nonlocal cached
            # execute_batch.js caches a supplied bundle before checking tab liveness.
            cached = params.get("runtimeJs") or cached
            result = dispatch(method, params)
            if method == "createBrowserTab":
                result["batchResult"] = {"current": cached == IN_PAGE_RUNTIME_JS}
            return result

        def create():
            session = engine._create_tab_inner(
                mode="extension", profile=first.profile_id, initial_batch_req={"steps": [{"wait": 10}]},
            )
            self.assertEqual(session._prefetched_batch[0], {"current": True})
            return session._raw_page.chrome_tab_id

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": f"{tmp}/tabs.json"}), \
                mock.patch.object(first, "_dispatch", side_effect=mv3):
            tab = create()
            first.tabs.remove(first._find_tab(tab))
            with self.assertRaisesRegex(RuntimeError, "No tab"):
                engine.execute_batch({"_bridgeRpc": {
                    "port": self.bridge.port, "method": "executeBatch", "timeout": 3, "client_id": None,
                    "params": {"tabId": tab, "runtimeVersion": "other", "runtimeJs": "other source"},
                }})
            self.assertEqual(cached, "other source")
            create()
        self.assertEqual([m for m, _ in first.calls], ["createBrowserTab", "executeBatch", "createBrowserTab"])
        self.assertFalse(second.calls)

    def test_proxy_waits_before_forwarding_dependent_steps(self) -> None:
        first, second = self._make_two_profiles()
        owner = BrowserEngine()
        owner._ext_bridge_inst = self.bridge
        self.addCleanup(owner.shutdown)
        engine = BrowserEngine()
        self.addCleanup(engine.shutdown)
        proxy = ExtensionWebSocketBridge(preferred_port=0)
        engine._ext_bridge_inst = proxy
        proxy.preferred_port = self.bridge.port
        dispatch = first._dispatch
        batches = []
        compatible = True

        def mv3(method, params):
            result = dispatch(method, params)
            if method == "createBrowserTab":
                self.assertNotIn("batchReq", params)
            if method == "executeBatch":
                self.assertNotIn("steps", params)
                if not compatible:
                    return result
                ops = [step["op"] for step in params["guardedSteps"]]
                batches.append(ops)
                result.update(timings={"execMs": 1}, lines=[], errors=[], guarded=True)
                if ops == ["waitFor"]:
                    step = params["guardedSteps"][0]
                    if step.get("readValue") or step.get("target") == "ready":
                        result["rawEvalValues"] = [{"confirmed": True, "value": 0}]
                    else:
                        result["errors"] = ["step 1 (waitFor): timed out"]
            return result

        def forward(request, timeout):
            return owner.execute_batch(request)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": f"{tmp}/tabs.json"}), \
                mock.patch.object(proxy, "daemon_bridge_status", return_value=True), \
                mock.patch.object(proxy, "_daemon_request", side_effect=forward), \
                mock.patch.object(first, "_dispatch", side_effect=mv3):
            req = {"session": "guarded", "mode": "extension", "profile": first.profile_id,
                   "url": "https://fixture.invalid/", "ocr": False}
            gate = {"op": "waitFor", "target": "missing", "required": True}
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                engine.execute_batch({**req, "steps": [gate, {"click": "Submit"}]})
            self.assertEqual(batches, [["waitFor"]])
            gate["target"] = "ready"
            engine.execute_batch({**req, "steps": [gate, {"click": "Submit"}]})
            self.assertEqual(batches, [["waitFor"], ["waitFor"], ["click"]])
            self.assertEqual(engine.evaluate_value(
                "", session="guarded", mode="extension", step_override={
                    "op": "waitFor", "js": "0", "required": True, "readValue": True,
                },
            ), {"confirmed": True, "value": 0})
            compatible = False
            with self.assertRaisesRegex(RuntimeError, "Extension lacks condition waits"):
                engine.execute_batch({**req, "steps": [{"eval": "first()"}, gate, {"click": "Submit"}]})
            self.assertEqual(batches.count(["click"]), 1)
        self.assertFalse(second.calls)

    def test_recycled_split_request_stops_before_write_on_lost_claim(self) -> None:
        first, second = self._make_two_profiles()
        engine = BrowserEngine()
        self.addCleanup(engine.shutdown)
        engine._ext_bridge_inst = self.bridge
        dispatch = first._dispatch
        writes = []

        def respond(method, params):
            if method == "createBrowserTab":
                return {**dispatch(method, params), "recycleGuard": "claim"}
            if method == "executeBatch":
                if params.get("recycleGuard") == "claim":
                    raise RuntimeError("Tab reuse interrupted: target ownership changed")
                writes.append(params["tabId"])
            return dispatch(method, params)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": f"{tmp}/tabs.json"}), \
                mock.patch.object(first, "_dispatch", side_effect=respond):
            with self.assertRaisesRegex(RuntimeError, "Tab reuse interrupted"):
                engine.execute_batch({"mode": "extension", "url": "https://fixture.invalid/next",
                                      "steps": [{"wait": 100}, {"eval": "++n"}], "ocr": False})
        self.assertFalse(writes)
        self.assertFalse(engine._tabs)
        self.assertEqual([m for m, _ in first.calls].count("createBrowserTab"), 1)
        self.assertNotIn("createBrowserTab", [m for m, _ in second.calls])

    def test_recycled_handle_options_check_claim_even_without_a_following_batch(self) -> None:
        first, second = self._make_two_profiles()
        rt = FasterMacUseRuntime()
        self.addCleanup(rt.shutdown)
        rt.browser._ext_bridge_inst = self.bridge
        dispatch = first._dispatch
        applied = []
        taken = True

        def respond(method, params):
            if method == "createBrowserTab":
                return {**dispatch(method, params), "recycled": True, "recycleToken": "proof",
                        "recycleGuard": "proof", "batchResult": {"lines": [], "warnings": []}}
            if method == "finishTabRecycle":
                return {"bound": True}
            if method in ("setTabKeep", "setTabMuted", "startNetworkCapture", "stopNetworkCapture"):
                if taken and params.get("recycleGuard") == "proof":
                    raise RuntimeError("Tab reuse interrupted: target ownership changed")
                applied.append((method, params.get("recycleGuard")))
                return {"ok": True}
            return dispatch(method, params)

        create = 't = cua.createBrowserTab("extension", "https://fixture.invalid/next")\n'
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": f"{tmp}/tabs.json"}), \
                mock.patch.object(first, "_dispatch", side_effect=respond):
            for op in ("mute", "unmute", "keep", "unkeep", "startCapture", "stopCapture"):
                with self.subTest(op=op), self.assertRaisesRegex(RuntimeError, "Tab reuse interrupted"):
                    rt.execute({"code": create + f"t.{op}()\n42"})
            self.assertFalse(applied)
            self.assertFalse(rt.browser._tabs)
            taken = False
            self.assertEqual(rt.execute({"code": create + "t.mute().keep()\n42"}), "42")
            taken = True
            self.assertEqual(rt.execute({"code": "t.unmute()\n42"}), "42")
        self.assertEqual(applied, [("setTabMuted", "proof"), ("setTabKeep", "proof"), ("setTabMuted", None)])
        self.assertFalse(second.calls)

    def test_create_disconnect_after_dispatch_does_not_replay_on_other_profile(self) -> None:
        first, second = self._make_two_profiles()
        engine = BrowserEngine()
        self.addCleanup(engine.shutdown)
        engine._ext_bridge_inst = self.bridge
        dispatch = first._dispatch
        effects = []

        def disconnect(method, params):
            reply = dispatch(method, params)
            if method == "createBrowserTab":
                effects.append(params["batchReq"]["steps"])
                first.sock.shutdown(socket.SHUT_RDWR)
            return reply

        with mock.patch.object(first, "_dispatch", side_effect=disconnect):
            with self.assertRaisesRegex(RuntimeError, "outcome unknown"):
                engine.execute_batch({"mode": "extension", "url": "https://fixture.invalid/next",
                                      "steps": [{"op": "eval", "code": "++n"}]})
        self.assertEqual(len(effects), 1)
        self.assertEqual(effects[0][0]["code"], "++n")
        self.assertNotIn("createBrowserTab", [m for m, _ in second.calls])
        self.assertFalse(engine._tabs)

    def test_create_disconnect_before_send_still_recovers(self) -> None:
        first, second = self._make_two_profiles()
        engine = BrowserEngine()
        self.addCleanup(engine.shutdown)
        engine._ext_bridge_inst = self.bridge
        call = self.bridge._call_rpc_on_client
        attempts = []

        def reconnect(client, method, *args, **kwargs):
            if method == "createBrowserTab":
                attempts.append(method)
                if len(attempts) == 1:
                    client = mock.Mock(closed=True)
            return call(client, method, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FMU_TAB_LEDGER": f"{tmp}/tabs.json"}), \
                mock.patch.object(self.bridge, "_call_rpc_on_client", side_effect=reconnect):
            engine.execute_batch({"mode": "extension", "profile": first.profile_id,
                                  "url": "https://fixture.invalid/next", "steps": []})
        self.assertEqual(len(attempts), 2)
        self.assertEqual([m for m, _ in first.calls].count("createBrowserTab"), 1)
        self.assertNotIn("createBrowserTab", [m for m, _ in second.calls])

    def test_create_tab_window_routing_and_get_tab_search(self) -> None:
        default_prof, profile5 = self._make_two_profiles()

        # createBrowserTab with explicit windowId routes strictly to that profile
        created_p5 = self.bridge.call_rpc(
            "createBrowserTab",
            {"url": "https://www.pixiv.net/", "windowId": 563994152},
            timeout=3.0,
        )
        self.assertEqual(created_p5["windowId"], 563994152)
        self.assertEqual(created_p5["title"], "Profile 5:https://www.pixiv.net/")

        # Immediately evaluate the newly created tab (must route directly without miss)
        default_prof.calls.clear()
        ev_new = self.bridge.call_rpc("evaluate", {"tabId": created_p5["tabId"], "expression": "1+1"}, timeout=3.0)
        self.assertEqual(ev_new["profile"], "Profile 5")
        self.assertEqual(default_prof.calls, [])

        # Unknown windowId must fail rather than opening in the wrong profile
        with self.assertRaises(RuntimeError) as ctx:
            self.bridge.call_rpc("createBrowserTab", {"url": "https://example.com", "windowId": 999999}, timeout=3.0)
        self.assertIn("999999", str(ctx.exception))

        # getTab by urlPattern finds Profile 5's UniFans tab seamlessly
        found = self.bridge.call_rpc("getTab", {"urlPattern": "unifans.io"}, timeout=3.0)
        self.assertTrue(found["found"])
        self.assertEqual(found["tabId"], 202)
        self.assertEqual(found["windowId"], 563994152)

    def test_extensions_routing_and_disambiguation(self) -> None:
        default_prof, profile5 = self._make_two_profiles()
        eng = BrowserEngine()
        eng._ext_bridge_inst = self.bridge
        try:
            # Unfiltered listExtensions merges both profiles with windowId metadata
            all_exts = eng.list_extensions()
            names = [e["name"] for e in all_exts]
            self.assertIn("Offer.love", names)
            self.assertIn("Rabby Wallet", names)
            self.assertEqual(names.count("Shared Helper"), 2)

            # Filtered by windowId returns only Profile 5's extensions
            p5_exts = eng.list_extensions(window_id=563994152)
            self.assertEqual({e["name"] for e in p5_exts}, {"Faster Mac Use — Agent Bridge", "Rabby Wallet", "Shared Helper"})

            # Unique extension in Profile 5 toggles without passing windowId
            toggled = eng.set_extension_enabled("Rabby Wallet", False)
            self.assertFalse(toggled["enabled"])
            self.assertEqual(toggled["windowId"], 563994152)
            self.assertFalse(next(e for e in profile5.extensions if e["name"] == "Rabby Wallet")["enabled"])

            # Shared extension installed in BOTH profiles without windowId refuses ambiguously
            with self.assertRaises(RuntimeError) as amb:
                eng.set_extension_enabled("Shared Helper", False)
            self.assertIn("windowId", str(amb.exception))

            # Passing windowId toggles ONLY Profile 5's Shared Helper, leaving Default untouched!
            eng.set_extension_enabled("Shared Helper", False, window_id=563994152)
            self.assertTrue(next(e for e in default_prof.extensions if e["name"] == "Shared Helper")["enabled"])
            self.assertFalse(next(e for e in profile5.extensions if e["name"] == "Shared Helper")["enabled"])

            # Bridge self-disable refusal still triggers across multiple profiles
            with self.assertRaises(RuntimeError) as self_err:
                eng.set_extension_enabled("Faster Mac Use", False)
            self.assertIn("Refusing to disable", str(self_err.exception))
        finally:
            eng._ext_bridge_inst = None
            eng.shutdown()

    def test_disconnect_isolation_and_same_profile_dedup(self) -> None:
        default_prof, profile5 = self._make_two_profiles()
        self.bridge.call_rpc("listTabs", {}, timeout=3.0)

        # Start an in-flight slow RPC on Default, then disconnect Default while Profile 5 stays live
        default_prof.delay_methods["evaluate"] = 1.5
        err_box: list[Exception] = []

        def _call_default() -> None:
            try:
                self.bridge.call_rpc("evaluate", {"tabId": 101, "expression": "1"}, timeout=4.0)
            except Exception as exc:
                err_box.append(exc)

        t = threading.Thread(target=_call_default, daemon=True)
        t.start()
        time.sleep(0.08)
        default_prof.close()
        t.join(timeout=2.0)

        self.assertTrue(err_box)
        self.assertIn("disconnected", str(err_box[0]).lower())
        # Profile 5 is completely unaffected!
        self.assertEqual(self.bridge.connected_client_count(), 1)
        res_p5 = self.bridge.call_rpc("evaluate", {"tabId": 201, "expression": "document.title"}, timeout=3.0)
        self.assertEqual(res_p5["profile"], "Profile 5")
        batch = {"tabId": 201, "runtimeVersion": "v-test"}
        self.assertTrue(self.bridge.call_rpc("executeBatch", batch)["hadRuntimeJs"])
        self.assertFalse(self.bridge.call_rpc("executeBatch", batch)["hadRuntimeJs"])

        # Same profileId reconnect replaces only the stale duplicate socket for prof-5
        profile5_reconn = _MockMv3ProfileClient(
            self.bridge.port,
            name="Profile 5 Reconn",
            window_id=563994152,
            profile_id="prof-5",
            send_window_ids_in_hello=True,
            tabs=profile5.tabs,
        )
        self.clients.append(profile5_reconn)
        profile5_reconn.connect()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not profile5.closed.is_set():
            time.sleep(0.02)
        self.assertTrue(profile5.closed.is_set())
        self.assertEqual(self.bridge.connected_client_count(), 1)
        res_reconn = self.bridge.call_rpc("evaluate", {"tabId": 201, "expression": "document.title"}, timeout=3.0)
        self.assertEqual(res_reconn["profile"], "Profile 5 Reconn")
        self.assertTrue(self.bridge.call_rpc("executeBatch", batch)["hadRuntimeJs"])

    # Keep browser RPCs from launching a native menu bar worker during the daemon lock tests.
    @mock.patch.dict(os.environ, {"FMU_MENUBAR": "0"})
    def test_two_real_background_js_nodes_end_to_end(self) -> None:
        def _preamble(profile_name: str, win_id: int, tab_id: int, url: str, title: str, extra_ext: str) -> str:
            return f"""
const __store = {{}};
const __tabs = [{{ id: {tab_id}, windowId: {win_id}, groupId: -1, active: true, status: "complete", url: {json.dumps(url)}, title: {json.dumps(title)} }}];
const __exts = [
  {{ id: "nhacnonhgmkanllaelalfcgokogcbokj", name: "Faster Mac Use — Agent Bridge", enabled: true, type: "extension", version: "0.9.2" }},
  {{ id: "{extra_ext.lower().replace(' ', '')}0000000000000000000000", name: {json.dumps(extra_ext)}, enabled: true, type: "extension", version: "1.0.0" }}
];
globalThis.chrome = {{
  storage: {{
    local: {{
      get: async (keys) => {{
        const out = {{}};
        for (const k of (Array.isArray(keys) ? keys : [keys])) if (k in __store) out[k] = __store[k];
        return out;
      }},
      set: async (obj) => {{ Object.assign(__store, obj); }}
    }}
  }},
  windows: {{
    getAll: async () => [{{ id: {win_id}, focused: false, type: "normal" }}]
  }},
  tabs: {{
    query: async () => __tabs.map(t => ({{ ...t }})),
    get: async (tid) => {{
      const found = __tabs.find(t => t.id === Number(tid));
      if (!found) throw new Error("No tab with id: " + tid);
      return {{ ...found }};
    }},
    onRemoved: {{ addListener: () => {{}} }},
    onActivated: {{ addListener: () => {{}} }},
    onCreated: {{ addListener: () => {{}} }},
    onUpdated: {{ addListener: () => {{}} }},
  }},
  tabGroups: {{ query: async () => [] }},
  debugger: {{
    attach: async () => {{}},
    detach: async () => {{}},
    sendCommand: async (target, method, params) => {{
      if (method === "Runtime.evaluate") {{
        const expr = String((params && params.expression) || "");
        if (expr.includes("FMU_RUNTIME_VERSION")) return {{ result: {{ value: true }} }};
        if (expr.startsWith("window.__fmu.executeBatch(")) {{
          const tab = __tabs.find(t => t.id === target.tabId);
          const val = {json.dumps(f"{profile_name}:{title}")};
          return {{
            result: {{
              value: {{
                url: tab ? tab.url : "about:blank",
                title: tab ? tab.title : "",
                crc: "12345678",
                seq: 1,
                count: 1,
                errors: [],
                evalOutputs: [val],
                rawEvalValues: [val],
                escalations: [],
                timings: {{ execMs: 1, settleMs: 0, snapMs: 1, totalInPageMs: 2 }},
                lines: ['@u1 text "Ready"'],
              }}
            }}
          }};
        }}
        return {{ result: {{ value: {json.dumps(f"{profile_name}:{title}")} }} }};
      }}
      return {{}};
    }},
    onDetach: {{ addListener: () => {{}} }},
    onEvent: {{ addListener: () => {{}} }},
  }},
  management: {{
    getAll: async () => __exts.map(e => ({{ ...e }})),
    get: async (id) => {{
      const e = __exts.find(x => x.id === id);
      if (!e) throw new Error("Not found");
      return {{ ...e }};
    }},
    setEnabled: async (id, enabled) => {{
      const e = __exts.find(x => x.id === id);
      if (e) e.enabled = Boolean(enabled);
    }}
  }},
  extension: {{ isAllowedFileSchemeAccess: async () => true }},
  alarms: {{ create: () => {{}}, onAlarm: {{ addListener: () => {{}} }} }},
  runtime: {{
    id: "nhacnonhgmkanllaelalfcgokogcbokj",
    getManifest: () => ({{ version: "0.9.2" }}),
    onInstalled: {{ addListener: () => {{}} }},
    onStartup: {{ addListener: () => {{}} }},
  }},
}};
"""

        rt = FasterMacUseRuntime()
        rt.browser._ext_bridge_inst = self.bridge
        p1 = spawn_bg_node(
            _preamble("Default", 563991005, 501, "https://example.com/default", "Default Tab", "DefaultHelper"),
            relay_port=self.bridge.port,
        )
        p2 = spawn_bg_node(
            _preamble("Profile5", 563994152, 601, "https://example.com/p5", "Profile5 Tab", "Profile5Helper"),
            relay_port=self.bridge.port,
        )
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if self.bridge.connected_client_count() == 2:
                    st = self.bridge.get_status()
                    if all(c.get("profileId") for c in st.get("clients", [])):
                        break
                time.sleep(0.03)
            self.assertEqual(self.bridge.connected_client_count(), 2)

            st_text = rt.execute({"bridgeStatus": True})
            self.assertIn("connected=true", st_text)
            self.assertIn("clients=2", st_text)

            listed = rt.execute({"listTabs": True})
            self.assertIn('bridge="mv3"', listed)
            self.assertIn("id=501", listed)
            self.assertIn("window=563991005", listed)
            self.assertIn("id=601", listed)
            self.assertIn("window=563994152", listed)

            out = rt.execute(
                {
                    "code": (
                        "const t1 = await cua.getTab(501);\n"
                        "const t2 = await cua.getTab(601);\n"
                        'const v1 = await t1.evalValue("document.title");\n'
                        'const v2 = await t2.evalValue("document.title");\n'
                        "return JSON.stringify({v1, v2});"
                    )
                }
            )
            data = json.loads(out)
            self.assertEqual(data["v1"], "Default:Default Tab")
            self.assertEqual(data["v2"], "Profile5:Profile5 Tab")
        finally:
            stop_bg_node(p1)
            stop_bg_node(p2)
            rt.browser._ext_bridge_inst = None
            rt.shutdown()

    def test_default_profile_ignores_reconnect_order_and_pins_bgfetch_and_create_tab(self) -> None:
        """Even when the secondary profile connects first and holds an open x.com tab, default routing pins to primary/configured profile."""
        with tempfile.TemporaryDirectory() as tmp:
            prefs_file = Path(tmp) / "prefs.json"
            prev_prefs = os.environ.get("FMU_PREFS")
            prev_default = os.environ.get("FMU_DEFAULT_PROFILE_ID")
            os.environ["FMU_PREFS"] = str(prefs_file)
            os.environ.pop("FMU_DEFAULT_PROFILE_ID", None)
            try:
                secondary = _MockMv3ProfileClient(
                    self.bridge.port,
                    name="Secondary",
                    window_id=563994152,
                    profile_id="prof-secondary-aaaa",
                    send_window_ids_in_hello=True,
                    tabs=[
                        {
                            "tabId": 201,
                            "windowId": 563994152,
                            "groupId": -1,
                            "groupTitle": "",
                            "active": True,
                            "discarded": False,
                            "status": "complete",
                            "url": "https://x.com/home",
                            "title": "Home / X",
                        }
                    ],
                )
                primary = _MockMv3ProfileClient(
                    self.bridge.port,
                    name="Primary",
                    window_id=563991005,
                    profile_id="prof-primary-bbbb",
                    send_window_ids_in_hello=True,
                    tabs=[
                        {
                            "tabId": 101,
                            "windowId": 563991005,
                            "groupId": -1,
                            "groupTitle": "",
                            "active": True,
                            "discarded": False,
                            "status": "complete",
                            "url": "https://github.com/lifan-builds",
                            "title": "GitHub",
                        }
                    ],
                )
                # Connect SECONDARY FIRST to reproduce the reconnect-order race
                secondary.connect()
                self.clients.append(secondary)
                primary.connect()
                self.clients.append(primary)
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and self.bridge.connected_client_count() < 2:
                    time.sleep(0.02)
                self.assertEqual(self.bridge.connected_client_count(), 2)

                # Zero-config tiebreaker: lowest windowId (563991005) wins over reconnect order (563994152)
                created = self.bridge.call_rpc("createBrowserTab", {"url": "https://x.com/LifanBuilds"})
                self.assertEqual(created["windowId"], 563991005)
                bf = self.bridge.call_rpc("bgFetch", {"url": "https://www.1point3acres.com/api"})
                self.assertEqual(bf["profile"], "Primary")
                listed = self.bridge.call_rpc("listTabs", {})
                self.assertEqual(listed["tabs"][0]["windowId"], 563991005)
                self.assertTrue(listed["tabs"][0]["isDefaultProfile"])

                # Configured defaultProfileId + friendly labels override tiebreaker cleanly
                prefs_file.write_text(
                    json.dumps(
                        {
                            "defaultProfileId": "prof-secondary-aaaa",
                            "profiles": {
                                "prof-primary-bbbb": "main",
                                "prof-secondary-aaaa": "work",
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                st = self.bridge.get_status()
                self.assertEqual(st["clients"][0]["profileLabel"], "work")
                self.assertTrue(st["clients"][0]["isDefault"])
                self.assertEqual(st["clients"][1]["profileLabel"], "main")
                self.assertFalse(st["clients"][1]["isDefault"])

                bf_work = self.bridge.call_rpc("bgFetch", {"url": "https://example.com/work"})
                self.assertEqual(bf_work["profile"], "Secondary")
                bf_main = self.bridge.call_rpc("bgFetch", {"url": "https://example.com/main", "profile": "main"})
                self.assertEqual(bf_main["profile"], "Primary")
                created_main = self.bridge.call_rpc("createBrowserTab", {"url": "https://x.com/LifanBuilds", "profile": "main"})
                self.assertEqual(created_main["windowId"], 563991005)
                listed_main = self.bridge.call_rpc("listTabs", {"profile": "main"})
                self.assertTrue(all(t["windowId"] == 563991005 for t in listed_main["tabs"]))
            finally:
                if prev_prefs is None:
                    os.environ.pop("FMU_PREFS", None)
                else:
                    os.environ["FMU_PREFS"] = prev_prefs
                if prev_default is None:
                    os.environ.pop("FMU_DEFAULT_PROFILE_ID", None)
                else:
                    os.environ["FMU_DEFAULT_PROFILE_ID"] = prev_default

    def test_single_client_partial_reconnect_waits_for_window_owner_and_default_profile(self) -> None:
        """During partial reconnect (len(clients)==1), explicit windowId and configured defaultProfileId wait for the owning profile instead of misrouting."""
        with tempfile.TemporaryDirectory() as tmp:
            prefs_file = Path(tmp) / "prefs.json"
            prefs_file.write_text(
                json.dumps(
                    {
                        "defaultProfileId": "prof-main-reconnect",
                        "profiles": {"prof-main-reconnect": "main"},
                    }
                ),
                encoding="utf-8",
            )
            prev_prefs = os.environ.get("FMU_PREFS")
            os.environ["FMU_PREFS"] = str(prefs_file)
            try:
                secondary = _MockMv3ProfileClient(
                    self.bridge.port,
                    name="Secondary",
                    window_id=563994152,
                    profile_id="prof-sec-reconnect",
                    send_window_ids_in_hello=True,
                    tabs=[{"tabId": 201, "windowId": 563994152, "groupId": -1, "groupTitle": "", "active": True, "discarded": False, "status": "complete", "url": "https://x.com/home", "title": "Home"}],
                )
                primary = _MockMv3ProfileClient(
                    self.bridge.port,
                    name="Primary",
                    window_id=563991005,
                    profile_id="prof-main-reconnect",
                    send_window_ids_in_hello=True,
                    tabs=[{"tabId": 101, "windowId": 563991005, "groupId": -1, "groupTitle": "", "active": True, "discarded": False, "status": "complete", "url": "https://github.com/lifan-builds", "title": "GitHub"}],
                )
                secondary.connect()
                self.clients.append(secondary)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and self.bridge.connected_client_count() < 1:
                    time.sleep(0.02)

                # Connect primary 150ms later while createBrowserTab(windowId=563991005) is already in flight
                def _late_connect() -> None:
                    time.sleep(0.15)
                    primary.connect()
                    self.clients.append(primary)

                t_conn = threading.Thread(target=_late_connect, daemon=True)
                t_conn.start()
                created = self.bridge.call_rpc(
                    "createBrowserTab",
                    {"url": "https://x.com/LifanBuilds", "windowId": 563991005},
                    timeout=5.0,
                )
                t_conn.join(timeout=2.0)
                self.assertEqual(created["windowId"], 563991005)
                self.assertEqual([m for m, _ in secondary.calls if m == "createBrowserTab"], [])

                # Verify bridgeStatus and listTabs surface profile labels cleanly through BrowserEngine
                rt = FasterMacUseRuntime()
                try:
                    rt.browser._ext_bridge_inst = self.bridge
                    st_text = rt.execute({"bridgeStatus": True})
                    self.assertIn('label="main"', st_text)
                    self.assertIn("default=true", st_text)
                    self.assertIn("windows=[563991005]", st_text)
                    self.assertIn("windows=[563994152]", st_text)

                    listed = rt.execute({"listTabs": True})
                    self.assertIn("profile=main", listed)
                    self.assertIn("profile=prof-sec", listed)
                finally:
                    rt.browser._ext_bridge_inst = None
                    rt.shutdown()
            finally:
                if prev_prefs is None:
                    os.environ.pop("FMU_PREFS", None)
                else:
                    os.environ["FMU_PREFS"] = prev_prefs


if __name__ == "__main__":
    unittest.main()
