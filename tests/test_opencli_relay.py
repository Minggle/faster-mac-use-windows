# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bg_harness import extension_js_files  # noqa: E402

from fmu.browser_runtime_js import IN_PAGE_RUNTIME_JS  # noqa: E402
from fmu.cdp_relay import (  # noqa: E402
    FmuCdpRelayServer,
    _should_inject_json_format,
    run_opencli,
)
from fmu.ext_bridge import ExtensionWebSocketBridge  # noqa: E402


def _ws_connect(host: str, port: int, path: str = "/cdp") -> socket.socket:
    sock = socket.create_connection((host, port), timeout=5.0)
    key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")
    sock.sendall(req)
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("EOF during WS handshake")
        buf += chunk
    if b"101 Switching Protocols" not in buf:
        raise RuntimeError(f"Unexpected handshake response: {buf!r}")
    return sock


def _ws_send_masked_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    mask = secrets.token_bytes(4)
    header = bytearray([0x81])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n <= 65535:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _ws_recv_text(sock: socket.socket) -> str:
    hdr = ExtensionWebSocketBridge._recv_exact(sock, 2)
    opcode = hdr[0] & 0x0F
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", ExtensionWebSocketBridge._recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", ExtensionWebSocketBridge._recv_exact(sock, 8))[0]
    payload = ExtensionWebSocketBridge._recv_exact(sock, length) if length else b""
    assert opcode == 0x1, f"expected text frame, got opcode={opcode}"
    return payload.decode("utf-8")


class _FakeBridge:
    def __init__(self, *, connected: bool = True) -> None:
        self._connected = connected
        self.rpcs: list[tuple[str, dict]] = []
        self._listeners: dict[int, list] = {}
        self._next_tab = 700
        self._lock = threading.Lock()

    def is_connected(self) -> bool:
        return self._connected

    def wait_connected(self, timeout: float = 2.0) -> bool:
        return self._connected

    def call_rpc(self, method: str, params: dict, timeout: float = 10.0, check_stopped: bool = True):
        with self._lock:
            self.rpcs.append((method, dict(params)))
        if method == "createBrowserTab":
            self._next_tab += 1
            return {"tabId": self._next_tab, "windowId": 1, "url": params.get("url", "about:blank")}
        if method == "cdpSubscribe":
            return {"ok": True, "tabId": params["tabId"], "subscribed": True}
        if method == "cdpUnsubscribe":
            return {"ok": True, "tabId": params["tabId"], "subscribed": False}
        if method == "closeTab":
            return {"closed": True}
        if method == "cdp":
            cdp_m = params["cdpMethod"]
            if cdp_m == "Runtime.failMe":
                raise RuntimeError("boom from debugger")
            if cdp_m == "Runtime.evaluate":
                return {"result": {"type": "number", "value": 42}}
            return {"echoMethod": cdp_m, "echoParams": params.get("cdpParams")}
        raise RuntimeError(f"unexpected rpc: {method}")

    def subscribe_cdp_events(self, tab_id: int, cb) -> None:
        with self._lock:
            self._listeners.setdefault(int(tab_id), []).append(cb)

    def unsubscribe_cdp_events(self, tab_id: int, cb) -> None:
        with self._lock:
            lst = self._listeners.get(int(tab_id), [])
            if cb in lst:
                lst.remove(cb)

    def emit_event(self, tab_id: int, method: str, params: dict) -> None:
        with self._lock:
            cbs = list(self._listeners.get(int(tab_id), ()))
        for cb in cbs:
            cb(method, params)


class TestOpenCliCdpRelay(unittest.TestCase):
    def test_lazy_zero_tab_when_unused(self) -> None:
        bridge = _FakeBridge()
        with FmuCdpRelayServer(bridge) as relay:
            self.assertTrue(relay.ws_url.startswith("ws://127.0.0.1:"))
            # HTTP discovery should also not allocate a Chrome tab prematurely.
            with urllib.request.urlopen(f"http://127.0.0.1:{relay.port}/json") as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0]["webSocketDebuggerUrl"], relay.ws_url)
            self.assertFalse(relay.tab_created)
            self.assertIsNone(relay.tab_id)
        self.assertEqual(bridge.rpcs, [])

    def test_cdp_rpc_events_and_cleanup(self) -> None:
        bridge = _FakeBridge()
        with FmuCdpRelayServer(bridge) as relay:
            sock = _ws_connect("127.0.0.1", relay.port, "/cdp")
            try:
                self.assertTrue(relay.tab_created)
                self.assertEqual(relay.tab_id, 701)

                _ws_send_masked_text(sock, json.dumps({"id": 1, "method": "Page.enable"}))
                msg1 = json.loads(_ws_recv_text(sock))
                self.assertEqual(msg1["id"], 1)
                self.assertEqual(msg1["result"]["echoMethod"], "Page.enable")

                _ws_send_masked_text(
                    sock,
                    json.dumps(
                        {"id": 2, "method": "Runtime.evaluate", "params": {"expression": "21*2"}}
                    ),
                )
                msg2 = json.loads(_ws_recv_text(sock))
                self.assertEqual(msg2["id"], 2)
                self.assertEqual(msg2["result"]["result"]["value"], 42)

                _ws_send_masked_text(sock, json.dumps({"id": 3, "method": "Runtime.failMe"}))
                msg3 = json.loads(_ws_recv_text(sock))
                self.assertEqual(msg3["id"], 3)
                self.assertIn("boom from debugger", msg3["error"]["message"])

                bridge.emit_event(701, "Page.loadEventFired", {"timestamp": 123.45})
                ev = json.loads(_ws_recv_text(sock))
                self.assertEqual(ev["method"], "Page.loadEventFired")
                self.assertEqual(ev["params"]["timestamp"], 123.45)
            finally:
                sock.close()

        rpc_names = [m for m, _ in bridge.rpcs]
        self.assertEqual(rpc_names[0], "createBrowserTab")
        self.assertEqual(rpc_names[1], "cdpSubscribe")
        self.assertIn("cdpUnsubscribe", rpc_names)
        self.assertEqual(rpc_names[-1], "closeTab")

    def test_explicit_tab_not_closed_on_teardown(self) -> None:
        bridge = _FakeBridge()
        with FmuCdpRelayServer(bridge, tab_id=555) as relay:
            sock = _ws_connect("127.0.0.1", relay.port, "/cdp")
            try:
                _ws_send_masked_text(sock, json.dumps({"id": 1, "method": "Page.enable"}))
                _ws_recv_text(sock)
            finally:
                sock.close()
        rpc_names = [m for m, _ in bridge.rpcs]
        self.assertNotIn("createBrowserTab", rpc_names)
        self.assertNotIn("closeTab", rpc_names)
        self.assertIn("cdpSubscribe", rpc_names)
        self.assertIn("cdpUnsubscribe", rpc_names)

    def test_ext_bridge_cdp_event_dispatch(self) -> None:
        bridge = ExtensionWebSocketBridge(preferred_port=0)
        received: list[tuple[str, dict]] = []
        ev_done = threading.Event()

        def cb(method: str, params: dict) -> None:
            received.append((method, params))
            ev_done.set()

        bridge.subscribe_cdp_events(99, cb)
        sock = _ws_connect("127.0.0.1", bridge.port, "/ext")
        try:
            _ws_send_masked_text(
                sock,
                json.dumps(
                    {
                        "type": "cdpEvent",
                        "tabId": 99,
                        "method": "Network.responseReceived",
                        "params": {"requestId": "req-1"},
                    }
                ),
            )
            self.assertTrue(ev_done.wait(timeout=3.0))
            self.assertEqual(received, [("Network.responseReceived", {"requestId": "req-1"})])
        finally:
            bridge.unsubscribe_cdp_events(99, cb)
            sock.close()
            bridge.shutdown()

    def test_format_injection_rules(self) -> None:
        self.assertTrue(_should_inject_json_format(["bilibili", "creator-stats"], raw=False))
        self.assertTrue(_should_inject_json_format(["list"], raw=False))
        self.assertFalse(_should_inject_json_format(["doctor"], raw=False))
        self.assertFalse(_should_inject_json_format(["bilibili"], raw=False))
        self.assertFalse(_should_inject_json_format(["bilibili", "video", "-f", "yaml"], raw=False))
        self.assertFalse(_should_inject_json_format(["bilibili", "video", "--help"], raw=False))
        self.assertFalse(_should_inject_json_format(["bilibili", "creator-stats"], raw=True))

    def test_run_opencli_public_and_cdp(self) -> None:
        bridge = _FakeBridge()
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "fake_opencli.py"
            fake_bin.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys, urllib.request\n"
                "args = sys.argv[1:]\n"
                "ep = os.environ.get('OPENCLI_CDP_ENDPOINT', '')\n"
                "if args and args[0] == 'public':\n"
                "    print(json.dumps({'mode': 'public', 'args': args, 'has_ep': bool(ep)}))\n"
                "    sys.exit(0)\n"
                "# Simulate CDP client hitting ws://\n"
                "import base64, secrets, socket, struct\n"
                "from urllib.parse import urlparse\n"
                "u = urlparse(ep)\n"
                "s = socket.create_connection((u.hostname, u.port), timeout=5)\n"
                "k = base64.b64encode(secrets.token_bytes(16)).decode()\n"
                "s.sendall((f'GET {u.path} HTTP/1.1\\r\\nHost: {u.hostname}:{u.port}\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Key: {k}\\r\\nSec-WebSocket-Version: 13\\r\\n\\r\\n').encode())\n"
                "buf = b''\n"
                "while b'\\r\\n\\r\\n' not in buf:\n"
                "    buf += s.recv(4096)\n"
                "s.close()\n"
                "print(json.dumps({'mode': 'cdp', 'connected': b'101' in buf}))\n",
                encoding="utf-8",
            )
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

            old = os.environ.get("FMU_OPENCLI_BIN")
            os.environ["FMU_OPENCLI_BIN"] = str(fake_bin)
            try:
                res_pub = run_opencli(["public", "top"], bridge=bridge)
                self.assertTrue(res_pub["ok"])
                self.assertFalse(res_pub["tab_used"])
                self.assertEqual(res_pub["data"]["mode"], "public")
                self.assertIn("-f", res_pub["data"]["args"])
                self.assertEqual(bridge.rpcs, [])

                res_cdp = run_opencli(["bilibili", "creator-stats"], bridge=bridge)
                self.assertTrue(res_cdp["ok"])
                self.assertTrue(res_cdp["tab_used"])
                self.assertTrue(res_cdp["data"]["connected"])
                self.assertEqual(bridge.rpcs[-1][0], "closeTab")
            finally:
                if old is None:
                    os.environ.pop("FMU_OPENCLI_BIN", None)
                else:
                    os.environ["FMU_OPENCLI_BIN"] = old


class TestJsSyntaxAndWebMcp2026(unittest.TestCase):
    def test_background_js_and_runtime_js_syntax(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        for js_path in extension_js_files():
            proc_bg = subprocess.run(
                [node, "--check", str(js_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_bg.returncode, 0, f"{js_path.name} syntax error: {proc_bg.stderr}")

        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(IN_PAGE_RUNTIME_JS)
            rt_path = f.name
        try:
            proc_rt = subprocess.run([node, "--check", rt_path], capture_output=True, text=True)
            self.assertEqual(proc_rt.returncode, 0, f"runtime JS syntax error: {proc_rt.stderr}")
        finally:
            os.unlink(rt_path)

    def test_webmcp_2026_spec_surfaces(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")

        harness = r"""
const fs = require("fs");
const vm = require("vm");
const runtimeCode = fs.readFileSync(process.argv[2], "utf8");

let submittedPayload = null;
const inputEl = {
  tagName: "INPUT",
  isConnected: true,
  name: "q",
  get form() { return formEl; },
  value: "",
  required: true,
  getAttribute(k) {
    return ({ name: "q", type: "text", toolparamdescription: "Search query" })[k] || null;
  },
  dispatchEvent() {},
  focus() {},
};
const formEl = {
  tagName: "FORM",
  isConnected: true,
  getAttribute(k) {
    return ({ toolname: "search_docs", tooldescription: "Search documentation" })[k] || null;
  },
  hasAttribute(k) { return k === "toolautosubmit"; },
  querySelectorAll() { return [inputEl]; },
  checkValidity() { return !!inputEl.value; },
  requestSubmit() { submittedPayload = inputEl.value; },
};

const sandbox = {
  console,
  performance: { now: () => 0 },
  setTimeout,
  clearTimeout,
  Event: class Event { constructor(t) { this.type = t; } },
  InputEvent: class InputEvent { constructor(t) { this.type = t; } },
  HTMLInputElement: function() {},
  HTMLTextAreaElement: function() {},
  HTMLSelectElement: function() {},
  MutationObserver: class { observe() {} disconnect() {} },
  navigator: {
    modelContext: {
      tools: [{ name: "nav_tool", description: "Legacy nav tool", execute: async (a) => ({ from: "nav", a }) }]
    },
    modelContextTesting: {
      listTools: () => [{ name: "chrome_test_tool", description: "Chrome 146 testing API" }],
      executeTool: async (name, jsonArgs) => JSON.stringify({ from: "testing", name, parsed: JSON.parse(jsonArgs) })
    }
  },
  document: {
    modelContext: {
      tools: [{ name: "doc_tool", description: "W3C 2026 document.modelContext", execute: async (a) => ({ from: "doc", a }) }]
    },
    documentElement: { clientWidth: 1280, clientHeight: 800 },
    body: {},
    addEventListener() {},
    querySelectorAll(sel) { return sel === "form[toolname]" ? [formEl] : []; },
  },
  window: { innerWidth: 1280, innerHeight: 800, addEventListener() {}, location: { href: "https://example.com" } },
};
sandbox.window.document = sandbox.document;
sandbox.window.navigator = sandbox.navigator;
sandbox.window.Event = sandbox.Event;
sandbox.window.HTMLInputElement = sandbox.HTMLInputElement;
sandbox.window.HTMLTextAreaElement = sandbox.HTMLTextAreaElement;
sandbox.window.HTMLSelectElement = sandbox.HTMLSelectElement;
sandbox.globalThis = sandbox;

vm.runInNewContext(runtimeCode, sandbox);

(async () => {
  const fmu = sandbox.window.__fmu;
  const listed = fmu.listWebMcpTools();
  const names = listed.map(t => t.name);
  const rDoc = await fmu.invokeWebMcp("doc_tool", { x: 1 });
  const rTest = await fmu.invokeWebMcp("chrome_test_tool", { k: "v" });
  const rDecl = await fmu.invokeWebMcp("search_docs", { q: "webmcp" });
  console.log(JSON.stringify({ names, listed, rDoc, rTest, rDecl, submittedPayload }));
})().catch(err => { console.error(err); process.exit(1); });
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f_rt:
            f_rt.write(IN_PAGE_RUNTIME_JS)
            rt_path = f_rt.name
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f_h:
            f_h.write(harness)
            h_path = f_h.name
        try:
            proc = subprocess.run([node, h_path, rt_path], capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, f"WebMCP harness failed: {proc.stderr}")
            data = json.loads(proc.stdout.strip())
            self.assertIn("doc_tool", data["names"])
            self.assertIn("chrome_test_tool", data["names"])
            self.assertIn("search_docs", data["names"])
            self.assertEqual(data["rDoc"], {"from": "doc", "a": {"x": 1}})
            self.assertEqual(data["rTest"], {"from": "testing", "name": "chrome_test_tool", "parsed": {"k": "v"}})
            self.assertTrue(data["rDecl"]["declarative"])
            self.assertTrue(data["rDecl"]["submitted"])
            self.assertEqual(data["submittedPayload"], "webmcp")
        finally:
            os.unlink(rt_path)
            os.unlink(h_path)


if __name__ == "__main__":
    unittest.main()
