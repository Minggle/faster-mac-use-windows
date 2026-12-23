# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Synthetic MV3 integration. Run with FMU and Agent Autofill on PYTHONPATH,
passing a disposable agent-autofill-rs build and the Chrome for Testing executable.
"""

import base64
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time


class Form(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<!doctype html><title>Local fixture</title>
          <form onsubmit="event.preventDefault();window.submitted=true">
            <input name="email" autocomplete="username">
            <input name="password" type="password" autocomplete="current-password">
            <input name="otp" autocomplete="one-time-code" maxlength="6">
            <input name="pan" autocomplete="cc-number">
            <button type="submit">Pay</button>
          </form><output></output>
          <script>
            window.changes=0;
            document.addEventListener("input", e => {
              window.changes++;
              document.querySelector("output").textContent=e.target.value;
            });
          </script>""")


@contextlib.contextmanager
def process(*args):
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    streams = []
    try:
        yield streams
    finally:
        proc.terminate()
        streams.extend(proc.communicate(timeout=10))


def check(rt, origin, home):
    from agent_autofill.handles import Handles
    from agent_autofill.totp import generate_totp
    from agent_autofill.service import Broker
    from agent_autofill.storage import Store
    from fmu.cli import execute_traced
    from fmu.telemetry import flush_telemetry

    values = [secrets.token_hex(10) + "@example.test", secrets.token_hex(19),
              "", "9" + str(secrets.randbelow(10**15)).zfill(15)]
    broker = Broker(Store(":memory:", key=secrets.token_bytes(32)))
    broker.handles = Handles(shared=True)
    broker.create_agent("service:fixture")
    broker.enable_trusted_local("service:fixture")
    uri = "otpauth://totp/fixture?secret=" + base64.b32encode(secrets.token_bytes(20)).decode()
    broker.put_credential("demo", "Test", origin, *values[:2], totp_uri=uri)
    broker.put_financial_record("card", "payment_card", "Test", {"card_number": values[3]})
    outputs = []
    handles = []

    def run(code):
        result = execute_traced({"code": code}, rt.execute)
        outputs.append(result)
        return result

    def reject(code):
        try:
            run(code)
        except (ValueError, RuntimeError) as exc:
            outputs.append(str(exc))
            return
        raise AssertionError("unsafe autofill accepted")

    def issue(data):
        handles.append(data["handle"])
        return json.dumps(data)

    expired = issue(broker.handles.issue(origin, {"code": secrets.token_hex(8)}))
    deadline = time.monotonic() + 61
    label = "Fill-" + secrets.token_hex(6)
    for name in ("a", "b"):
        run(f'{name}=cua.createBrowserTab("extension","{origin}/{name}",sessionLabel="{label}",recycle=False)')
    run(f'plan=a.prepareAutofill("login", targetOrigin="{origin}")')
    first = json.loads(run("plan"))
    warm = json.loads(run(f'a.prepareAutofill("login", targetOrigin="{origin}")'))
    assert not first["cacheHit"] and warm["cacheHit"] and warm["structureUnchanged"]
    for key in ("chromeTabId", "documentToken", "documentId", "formFingerprint", "formFields", "fields"):
        assert first[key] == warm[key]
    login = issue(broker.request_credential("service:fixture", "fmu", "demo", target_origin=origin, purpose="login"))
    reject(f'a.applyAutofill(dict(plan, documentId="stale"),{login}).diff()')
    reject(f'a.applyAutofill(dict(plan, documentToken="stale"),{login}).diff()')
    run("""a.evalValue("document.querySelector('input').name='renamed'")""")
    reject(f'a.applyAutofill(plan,{login}).diff()')
    changed = json.loads(run(f'a.prepareAutofill("login", targetOrigin="{origin}")'))
    assert not changed["cacheHit"] and changed["formFingerprint"] != first["formFingerprint"]
    run("""a.evalValue("document.querySelector('input').name='email'")""")
    run(f'plan=a.prepareAutofill("login", targetOrigin="{origin}")')
    reject(f'b.applyAutofill(plan,{login}).diff()')
    reject(f'a.applyAutofill(plan,{login},chromeTabId=1).diff()')
    reject(f'a.applyAutofill(plan,{login},targetOrigin="{origin}/wrong").diff()')
    run(f'a.goto("{origin.replace("127.0.0.1", "localhost")}").diff()')
    reject(f'a.applyAutofill(plan,{login}).diff()')
    run(f'a.goto("{origin}/again").diff()')
    reject(f'a.applyAutofill(plan,{login}).diff()')
    assert run('a.evalValue("window.changes")') == "0" and run('b.evalValue("window.changes")') == "0"
    fresh = json.loads(run(f'a.prepareAutofill("login", targetOrigin="{origin}")'))
    assert not fresh["cacheHit"] and fresh["documentId"] != first["documentId"]
    assert fresh["formFingerprint"] == first["formFingerprint"]
    run(f'plan=b.prepareAutofill("login",targetOrigin="{origin}")')
    run('b.close()')
    reject(f'b.applyAutofill(plan,{login}).diff()')
    assert "[redacted]" in run(f'a.autofillLogin({login},targetOrigin="{origin}").diff()')
    run(f'plan=a.prepareAutofill("checkout",targetOrigin="{origin}")')
    reject(f'a.applyAutofill(plan,{login}).diff()')
    otp = issue(broker.request_totp_code("service:fixture", "demo", origin, "login", delivery="fmu"))
    values[2] = generate_totp(uri)
    card = issue(broker.request_financial_fields("service:fixture", "card", ["card_number"], origin, "checkout", delivery="fmu"))
    assert "[redacted]" in run(f'a.applyAutofill(plan,otpCode={otp}).diff()')
    assert "[redacted]" in run(f'a.applyAutofill(plan,{card}).diff()')
    run("a.diff()")
    assert "[redacted]" in run("a.snapshot(full=True)")
    assert run('a.evalValue("Array.from(document.querySelectorAll(\'input\'),x=>x.value)")').count("[redacted]") == 4
    digest = hashlib.sha256("|".join(values).encode()).hexdigest()
    js = """(async()=>{const text=Array.from(document.querySelectorAll('input'),x=>x.value).join('|');
      const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
      return Array.from(new Uint8Array(bytes),n=>n.toString(16).padStart(2,'0')).join('')})()"""
    assert run(f'a.evalValue({json.dumps(js)})') == digest
    assert run('a.evalValue("window.changes")') == "4"
    assert run('a.evalValue("Number(Boolean(window.submitted))")') == "0"
    time.sleep(max(0, deadline - time.monotonic()))
    reject(f'a.applyAutofill(plan,otpCode={expired}).diff()')
    assert run('a.evalValue("window.changes")') == "4"
    run("a.close()")
    flush_telemetry()
    logs = list((home / "logs").glob("*.jsonl"))
    assert logs and (home / "trace").is_file()
    captures = [v.encode() for v in outputs] + [p.read_bytes() for p in [*logs, home / "trace"]]
    return values + handles, captures


def main(home, binary, chrome):
    os.environ.update(HOME=str(home), FMU_HOME=str(home / "fmu"), FMU_MENUBAR="0", FMU_BRIDGE_PORT="0",
                      FMU_LOG_DIR=str(home / "logs"), FMU_TRACE=str(home / "trace"),
                      FMU_TAB_LEDGER=str(home / "tabs.json"), FMU_RUNTIME_SOCK=str(home / "runtime.sock"),
                      FMU_AX_SOCK=str(home / "ax.sock"), FMU_NO_UPDATE_CHECK="1")
    sock = home / ".local/state/agent-autofill/broker.sock"
    os.environ["FMU_AUTOFILL_SOCKET"] = str(sock)
    from fmu.cua_runtime import FasterMacUseRuntime
    from fmu import __file__ as package

    rt = FasterMacUseRuntime()
    bridge = rt.browser.ensure_bridge()
    ext = home / "extension"
    shutil.copytree(Path(package).resolve().parents[2] / "extension", ext)
    state = ext / "lib/state.js"
    state.write_text(state.read_text().replace(":19222/ext", f":{bridge.port}/ext"))
    with ThreadingHTTPServer(("127.0.0.1", 0), Form) as server, process(binary, "daemon", "run") as broker_io, process(
        chrome, "--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
        "--disable-sync", "--use-mock-keychain", "--password-store=basic", f"--user-data-dir={home}/browser",
        f"--disable-extensions-except={ext}", f"--load-extension={ext}", "about:blank",
    ) as browser_io:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            assert bridge.wait_connected(timeout=15)
            assert sock.is_socket()
            captured = io.StringIO()
            with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                needles, outputs = check(rt, f"http://127.0.0.1:{server.server_port}", home)
        finally:
            rt.shutdown()
            server.shutdown()
    outputs.extend([*broker_io, *browser_io, captured.getvalue().encode()])
    assert not any(n.encode() in chunk for n in needles for chunk in outputs)
    print(json.dumps(dict(filled=4, rejected=11, submitted=0, captures=len(outputs), secret_bytes=0)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="fmu-af-") as scratch:
        main(Path(scratch), *sys.argv[1:])
