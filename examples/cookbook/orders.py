# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Review an order, close the tab, then read it over a learned HTTP route."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Thread
import time
from urllib.parse import urlsplit


class Orders(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data.encode())

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            self.send(
                """<!doctype html><title>Orders</title>
                <input aria-label="Filter" placeholder="Filter">
                <button onclick="review()">Review</button><p></p>
                <script>
                async function review() {
                  const response = await fetch('/review', {method:'POST',
                      body:document.querySelector('input').value});
                  if (response.ok) {
                    const rows = await (await fetch('/api/orders')).json();
                    document.querySelector('p').textContent = 'Ready ' + rows.orders[0].ticket;
                  }
                }
                </script>""",
                "text/html",
            )
        elif path == "/api/orders" and self.server.order:
            data = {"orders": [self.server.order]}
            self.server.reads += 1
            # Record the actual loopback GET only. Never collect headers or cookies.
            self.server.trace = dict(
                url=self.server.url + path,
                method="GET",
                status=200,
                mime_type="application/json",
                resource_type="fetch",
                response_json=data,
            )
            self.send(json.dumps(data))
        else:
            self.send_error(404)

    def do_POST(self):
        if (
            self.path != "/review"
            or not 0 < int(self.headers.get("Content-Length", 0)) <= 4
        ):
            return self.send_error(400)
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if not raw.isdigit():
            return self.send_error(400)
        self.server.order = dict(id=int(raw), status="Ready", ticket=self.server.ticket)
        self.send("{}")


@contextmanager
def fixture():
    with ThreadingHTTPServer(("127.0.0.1", 0), Orders) as server:
        server.url = f"http://127.0.0.1:{server.server_port}"
        server.order, server.reads, server.ticket = None, 0, "T42"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def environment(root):
    home = root / "home"
    home.mkdir(exist_ok=True)
    return dict(
        os.environ,
        FMU_HOME=str(home),
        FMU_TAB_LEDGER=str(home / "agent-tabs.json"),
        FMU_SITES_DIR=str(root / "sites"),
        FMU_LOG_DIR=str(root / "logs"),
        FMU_RUNTIME_SOCK=str(root / "f.sock"),
        FMU_BRIDGE_PORT="0",
        FMU_MENUBAR="0",
        FMU_NO_UPDATE_CHECK="1",
        FMU_NO_AUTO_UPDATE="1",
    )


def learn(server, root, run):
    trace = root / "orders.jsonl"
    trace.write_text(json.dumps(server.trace))
    # Loopback is deliberately sensitive. This trace is generated entirely here.
    run("headlessify", "analyze", str(trace), "--probe", "--save", "--allow-sensitive")


def demo():
    with tempfile.TemporaryDirectory() as tmp, fixture() as server:
        root = Path(tmp)

        def run(*args):
            start = time.perf_counter()
            text = subprocess.check_output(
                ["fmu", *args], env=environment(root), text=True, timeout=30
            ).strip()
            print(
                f"$ fmu {' '.join(args)}  [{1000 * (time.perf_counter() - start):.1f} ms wall]"
            )
            print(text)
            return text

        try:
            run("open", server.url, "--headless")
            snapshot = run("snapshot", "-i")
            field = re.search(r"^(@u\d+) .*Filter", snapshot, re.M).group(1)
            run("fill", field, "42")
            result = run("click", "Review")
            for _ in range(20):
                if "Ready T42" in result:
                    break
                time.sleep(0.05)
                result = run("diff")
            assert "Ready T42" in result and server.order["id"] == 42
            assert "unchanged" in run("diff")
            assert "closed" in run("close")
            learn(server, root, run)
            count = server.reads
            read = run("site", "127.0.0.1", "orders", "--json")
            data = json.loads(read)
            assert data["tier"] == "http" and data["data"] == [server.order]
            assert server.reads == count + 1
            print("Verified order 42 after close · one new GET")
        finally:
            run("--shutdown")


if __name__ == "__main__":
    demo()
