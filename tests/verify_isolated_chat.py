# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Opt-in macOS loopback proof. --pause holds an old owner across a CLI upgrade."""

import argparse
from collections import Counter
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
from guard import BackgroundIntrusionGuard  # noqa: E402


def verify(cli, pause):
    seen = Counter()
    accepted = threading.Event()
    launcher = '<button type="button" onclick="fetch(\'/wrong\')">Open chat</button>'

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen[self.path] += 1
            if self.path == "/submit":
                accepted.set()
            pages = {
                "/page": f'<p>Local sentinel</p><iframe width="550" height="420" src="{frame}/frame"></iframe>',
                "/frame": """<p>private.user@example.test</p>
<button type="button" onclick="this.hidden=true;box.hidden=false;fetch('/open')">Open chat</button>
<section id="box" hidden>
<button type="button" onclick="this.hidden=true;thread.hidden=false;fetch('/history')">View history</button>
<div id="thread" hidden><p>Previous conversation</p>
<textarea aria-label="Message"></textarea>
<button type="button" onclick="fetch(document.querySelector('textarea').value==='Synthetic only' ?
 '/submit':'/wrong')">Send message</button></div></section>""",
                "/unsafe": '<form onsubmit="fetch(\'/wrong\');return false"><button>Open chat</button></form>',
                "/ambiguous": launcher * 2,
                "/challenge": "<p>Verify you are human</p>" + launcher,
            }
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(("<!doctype html><title>Local chat</title>" + pages.get(self.path, "")).encode())

    def isolated(*args):
        p = subprocess.run([cli, "isolated", *args], capture_output=True, timeout=65)
        print(args[0], p.returncode, flush=True)
        assert p.returncode == 0
        return json.loads(p.stdout)

    def chat(op, data, rc=0, confirm=False):
        args = [cli, "isolated", "chat", op] + (["--confirm-send"] if confirm else [])
        p = subprocess.run(args, input=json.dumps(data), text=True, capture_output=True, timeout=65)
        print(op, p.returncode, json.loads(p.stdout).get("error", "") if p.stdout else "", seen["/open"], seen["/history"], seen["/submit"], flush=True)
        assert all(word not in p.stdout + p.stderr for word in (
            "private.user", "Local sentinel", "Synthetic only", "Previous conversation",
            "127.0.0.1", data["id"], data["target"]))
        assert p.returncode == rc
        return json.loads(p.stdout) if p.stdout else {}

    def inspect(binding, match):
        area, = chat("inspect", dict(binding, match=match))["frames"]
        print("controls", area["controls"], flush=True)
        assert area["matched"] and area["embedded"] == ("frame" in binding)
        return dict(binding, ref=area["ref"])

    def create(url):
        state = isolated("create", url)
        cleanup.callback(isolated, "close", state["id"])
        kept = isolated("keep", state["id"])
        assert kept["kept"] and kept["targetId"] == state["targetId"]
        return dict(id=state["id"], target=state["targetId"], origin=state["origin"])

    with ExitStack() as cleanup:
        def serve():
            http = cleanup.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
            cleanup.callback(http.shutdown)
            threading.Thread(target=http.serve_forever, daemon=True).start()
            return f"http://127.0.0.1:{http.server_port}"

        frame, origin = serve(), serve()
        with BackgroundIntrusionGuard() as start:
            first = create(origin + "/page")
            lock = Path("/tmp/fmu-chrome-" + first["id"]) / "profile/SingletonLock"
            identity = (lock.lstat().st_ino, os.readlink(lock))
        print(start.stop(), flush=True)
        if pause:
            input("Old owner kept. Press return after installation.\n")
        with BackgroundIntrusionGuard() as guard:
            live = isolated("attach", first["id"])
            assert live["targetId"] == first["target"] and live["kept"]
            inspect(first, "Local sentinel")
            embedded = dict(first, frame=frame)
            launch = inspect(embedded, "private.user@example.test")
            other = create(origin + "/unsafe")
            chat("launcher", dict(launch, target=other["target"]), 1)
            chat("launcher", dict(launch, origin=frame), 1)
            chat("launcher", dict(launch, frame=origin), 1)
            chat("launcher", dict(launch, **other), 1)
            chat("launcher", launch)
            history = inspect(embedded, "private.user@example.test")
            chat("launcher", launch, 1)
            chat("history", history)
            composer = inspect(embedded, "Previous conversation")
            chat("fill", dict(composer, draft="Synthetic only"))
            draft = dict(inspect(embedded, "Previous conversation"), draft="Synthetic only")
            chat("check", dict(draft, draft="Different"), 1)
            checked = chat("check", draft)
            assert checked["exact"]
            send = dict(draft, proof=checked["proof"])
            chat("send", send, 2)
            chat("send", dict(send, draft="Different"), 1, True)
            chat("send", dict(send, proof="0" * 64), 1, True)
            assert seen["/submit"] == seen["/wrong"] == 0
            chat("send", send, confirm=True)
            assert accepted.wait(3)
            chat("send", send, 1, True)  # The draft is deliberately still present.
            for path in ("/unsafe", "/ambiguous"):
                if path == "/ambiguous":
                    isolated("attach", other["id"], "--goto", origin + path)
                area, = chat("inspect", other)["frames"]
                chat("launcher", dict(other, ref=area["ref"]), 1)
            isolated("attach", other["id"], "--goto", origin + "/challenge")
            assert chat("inspect", other, 1)["error"] == "challenge"
            assert (lock.lstat().st_ino, os.readlink(lock)) == identity
            assert [seen[path] for path in ("/page", "/frame", "/open", "/history", "/submit", "/wrong")] == [1, 1, 1, 1, 1, 0]
            print("Same owner profile, page and frame loaded once, open/history/confirmed action once each")
        print(guard.stop())
        assert start.stop().passed_background_invariant and guard.stop().passed_background_invariant


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cli")
    parser.add_argument("--pause", action="store_true")
    args = parser.parse_args()
    verify(args.cli, args.pause)
