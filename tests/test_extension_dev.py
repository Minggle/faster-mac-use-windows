# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Tests for on-demand Chrome CDP extension lifecycle (install, reload, triggerAction)."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402
from fmu.extension_dev import (  # noqa: E402
    install_unpacked_extension,
    reload_unpacked_extension,
    resolve_chrome_cdp_ws_url,
    trigger_extension_action,
)
from fmu.mac_engine import USER_STOPPED_ERROR  # noqa: E402

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("closed")
        buf.extend(chunk)
    return bytes(buf)


def _send_server_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    header = bytearray([0x81])
    if len(payload) < 126:
        header.append(len(payload))
    else:
        header.append(126)
        header.extend(struct.pack("!H", len(payload)))
    sock.sendall(bytes(header) + payload)


class _MockCdpServer:
    """Minimal loopback RFC 6455 mock Chrome CDP server for unit tests."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict]] = []
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        self._srv.listen(8)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/devtools/browser/test-id"

    def _serve(self) -> None:
        self._srv.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(5.0)
            req = bytearray()
            while b"\r\n\r\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req.extend(chunk)
            headers: dict[str, str] = {}
            for line in bytes(req).split(b"\r\n")[1:]:
                if b":" in line:
                    k, v = line.split(b":", 1)
                    headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()
            key = headers["sec-websocket-key"]
            accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            )
            conn.sendall(resp.encode("ascii"))
            while True:
                b0, b1 = _recv_exact(conn, 2)
                opcode = b0 & 0x0F
                masked = bool(b1 & 0x80)
                length = b1 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", _recv_exact(conn, 2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", _recv_exact(conn, 8))[0]
                mask = _recv_exact(conn, 4) if masked else b""
                payload = _recv_exact(conn, length) if length else b""
                if masked:
                    payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                if opcode == 0x8:
                    return
                if opcode != 0x1:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                method = msg["method"]
                params = msg.get("params") or {}
                self.calls.append((method, params))
                result, err = self._handler(method, params)
                if err is not None:
                    _send_server_text(conn, json.dumps({"id": msg["id"], "error": {"message": err}}))
                else:
                    _send_server_text(conn, json.dumps({"id": msg["id"], "result": result}))
        except (EOFError, OSError, KeyError, json.JSONDecodeError):
            return
        finally:
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._srv.close()


class TestExtensionDevLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.ext_dir = self.tmp_dir / "my-ext"
        self.ext_dir.mkdir()
        (self.ext_dir / "manifest.json").write_text('{"manifest_version": 3, "name": "My Ext", "version": "1.2.0"}')
        self.ext_id = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

        def handler(method: str, params: dict):
            if method == "Extensions.loadUnpacked":
                return {"id": self.ext_id}, None
            if method == "Extensions.getExtensions":
                return {
                    "extensions": [
                        {
                            "id": self.ext_id,
                            "name": "My Ext",
                            "version": "1.2.0",
                            "path": str(self.ext_dir.resolve()),
                            "enabled": True,
                        },
                        {
                            "id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                            "name": "Store Ext",
                            "version": "2.0.0",
                            "path": "",
                            "enabled": True,
                        },
                    ]
                }, None
            if method == "Target.getTargets":
                return {
                    "targetInfos": [
                        {"targetId": "T_CHROME", "type": "page", "url": "chrome://extensions/"},
                        {"targetId": "T_APP", "type": "page", "url": "https://example.com/dashboard"},
                    ]
                }, None
            if method == "Extensions.triggerAction":
                return {}, None
            return {}, f"unknown method {method}"

        self.server = _MockCdpServer(handler)
        self.profile_dir = self.tmp_dir / "ChromeProfile"
        self.profile_dir.mkdir()
        (self.profile_dir / "DevToolsActivePort").write_text(
            f"{self.server.port}\n/devtools/browser/test-id\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()

    def test_resolve_devtools_active_port_and_reject_non_loopback(self) -> None:
        ws = resolve_chrome_cdp_ws_url(user_data_dir=str(self.profile_dir))
        self.assertEqual(ws, self.server.ws_url)
        with self.assertRaises(RuntimeError):
            resolve_chrome_cdp_ws_url(ws_endpoint="ws://10.0.0.5:9222/devtools/browser/x")

    def test_install_validates_manifest_and_calls_load_unpacked(self) -> None:
        empty_dir = self.tmp_dir / "empty"
        empty_dir.mkdir()
        with self.assertRaises(ValueError):
            install_unpacked_extension(str(empty_dir), ws_endpoint=self.server.ws_url)

        res = install_unpacked_extension(str(self.ext_dir), user_data_dir=str(self.profile_dir))
        self.assertEqual(res["id"], self.ext_id)
        self.assertEqual(res["name"], "My Ext")
        self.assertEqual(res["path"], str(self.ext_dir.resolve()))
        self.assertEqual(self.server.calls[0], ("Extensions.loadUnpacked", {"path": str(self.ext_dir.resolve())}))

    def test_reload_unpacked_by_name_preserves_id_and_rejects_store_ext(self) -> None:
        res = reload_unpacked_extension("My Ext", user_data_dir=str(self.profile_dir))
        self.assertTrue(res["reloaded"])
        self.assertEqual(res["id"], self.ext_id)
        self.assertIn(("Extensions.loadUnpacked", {"path": str(self.ext_dir.resolve())}), self.server.calls)

        with self.assertRaises(RuntimeError):
            reload_unpacked_extension("Store Ext", user_data_dir=str(self.profile_dir))

    def test_trigger_extension_action_resolves_page_target(self) -> None:
        res = trigger_extension_action("My Ext", user_data_dir=str(self.profile_dir))
        self.assertTrue(res["triggered"])
        self.assertEqual(res["targetId"], "T_APP")
        self.assertEqual(
            self.server.calls[-1],
            ("Extensions.triggerAction", {"id": self.ext_id, "targetId": "T_APP"}),
        )

    def test_cua_runtime_install_reload_trigger_and_stop_latch(self) -> None:
        rt = FasterMacUseRuntime()
        fake_bridge = MagicMock()
        fake_bridge.call_rpc.return_value = {"reloading": True}

        # 1. Self-reload (boolean True / no args) stays on zero-modal MV3 bridge
        with patch.object(type(rt.browser), "_ext_bridge", new_callable=PropertyMock, return_value=fake_bridge):
            out_self = rt.execute({"code": "await cua.reloadExtension();"})
        self.assertIn("# fmu-web extension reloading", out_self)
        fake_bridge.call_rpc.assert_called_once_with("reloadExtension", {}, timeout=3.0, check_stopped=False)

        # 2. Install, third-party reload, and triggerAction via cua code mode
        out_inst = rt.execute(
            {"code": f'await cua.installExtension({json.dumps(str(self.ext_dir))}, {{"wsEndpoint": {json.dumps(self.server.ws_url)}}});'}
        )
        self.assertIn(f"# extension installed id={self.ext_id}", out_inst)

        out_rel = rt.execute(
            {"code": f'await cua.reloadExtension("My Ext", {{"wsEndpoint": {json.dumps(self.server.ws_url)}}});'}
        )
        self.assertIn(f"# extension reloaded id={self.ext_id}", out_rel)

        out_trig = rt.execute(
            {"code": f'await cua.triggerExtensionAction("My Ext", {{"wsEndpoint": {json.dumps(self.server.ws_url)}}});'}
        )
        self.assertIn(f"# extension action triggered id={self.ext_id}", out_trig)
        self.assertIn("targetId=T_APP", out_trig)

        # 3. User-stop latch blocks mutating extension lifecycle ops
        with (
            patch("fmu.cua_runtime.is_user_stopped", return_value=True),
            patch("fmu.browser_engine.is_user_stopped", return_value=True),
        ):
            self.assertIn(USER_STOPPED_ERROR, rt.execute({"installExtension": str(self.ext_dir)}))
            self.assertIn(USER_STOPPED_ERROR, rt.execute({"reloadExtension": "My Ext"}))
            self.assertIn(USER_STOPPED_ERROR, rt.execute({"triggerExtensionAction": "My Ext"}))


if __name__ == "__main__":
    unittest.main()
