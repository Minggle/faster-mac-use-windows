# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Real loopback transport regressions: no browsers, windows, or global input."""

from concurrent.futures import ThreadPoolExecutor
import json
import socket
import threading
import unittest

from e2e_harness import E2EEnv
from test_e2e_cross_platform import _ws_connect_localhost, _ws_recv_text, _ws_send_masked_text
from fmu.browser_engine import ExtensionWebSocketBridge


class BridgeBackgroundTests(unittest.TestCase):
    def test_unrelated_failed_handshake_preserves_active_rpc(self):
        with E2EEnv():
            bridge = ExtensionWebSocketBridge(preferred_port=0)
            client = _ws_connect_localhost(bridge.port)
            try:
                _ws_send_masked_text(client, json.dumps({"type": "hello", "profileId": "p1"}))
                self.assertTrue(bridge.wait_connected())
                with ThreadPoolExecutor(max_workers=1) as pool:
                    reply = pool.submit(bridge.call_rpc, "probe", {}, 5.0)
                    request = json.loads(_ws_recv_text(client))
                    existing = set(threading.enumerate())
                    with socket.create_connection(("127.0.0.1", bridge.port), timeout=2) as invalid:
                        invalid.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                        self.assertEqual(invalid.recv(1), b"")
                    # The connection's EOF precedes its finally block. Join any
                    # still-live handler so the assertion checks completed cleanup.
                    for worker in set(threading.enumerate()) - existing:
                        if worker.name == "fmu-ext-ws-client":
                            worker.join(timeout=2)
                            self.assertFalse(worker.is_alive())
                    _ws_send_masked_text(client, json.dumps({"id": request["id"], "result": "still-connected"}))
                    self.assertEqual(reply.result(timeout=3), "still-connected")
            finally:
                client.close()
                bridge.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
