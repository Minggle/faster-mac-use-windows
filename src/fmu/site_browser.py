# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Chrome resources owned by a single site invocation."""
from contextlib import contextmanager
import json
import shutil
import subprocess
from urllib.parse import urlparse


def autofill_command(service, which=None):
    """argv that serves Agent Autofill over stdio: the native `agent-autofill-rs`, else the `agent-autofill-server` launcher."""
    which = which or shutil.which
    native = which("agent-autofill-rs")
    if native:
        return [native, "serve", "--service", service, "--profile", "full"]
    launcher = which("agent-autofill-server")
    if launcher:
        return [launcher, "--service", service]
    raise FileNotFoundError("Agent Autofill is not installed: put agent-autofill-rs or agent-autofill-server on PATH")


def autofill_installed(which=None):
    which = which or shutil.which
    return bool(which("agent-autofill-rs") or which("agent-autofill-server"))


def _credential(origin, service):
    """Ask the paired Agent Autofill service for a single origin-bound delivery."""
    with subprocess.Popen(autofill_command(service),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as server:
        def call(index, tool, **kwargs):
            request = {"jsonrpc": "2.0", "id": index, "method": "tools/call", "params": {
                "name": tool, "arguments": {"target_origin": origin, "purpose": "login", **kwargs}}}
            server.stdin.write(json.dumps(request) + "\n")
            server.stdin.flush()
            reply = json.loads(server.stdout.readline())
            if "error" in reply or reply["result"].get("isError"):
                raise ValueError("Agent Autofill declined this login")
            return json.loads(reply["result"]["content"][0]["text"])

        matches = [row for row in call(1, "match_credentials") if row["match"] == "exact-host"]
        if len(matches) != 1:
            raise ValueError("An unambiguous exact-host saved login is required")
        return call(2, "request_credential", credential_id=matches[0]["credential_id"],
                    delivery="fmu", field_ids=["username", "password"])


def login(cua, endpoint, login_url, service):
    target = urlparse(endpoint)
    origin = f"{target.scheme}://{target.netloc}"
    if not login_url or not service or not login_url.startswith(origin + "/") or target.username:
        return False
    if target.scheme != "https" and target.hostname not in ("localhost", "127.0.0.1"):
        return False
    tab = cua.createBrowserTab("chrome", login_url, {"sessionLabel": "Agent", "ephemeral": True})
    try:
        plan = tab.prepareAutofill("login", targetOrigin=origin)
        buttons = plan["submit_controls"]
        if (not plan["confirmation_gate"]["routine_login_only"] or plan["credential_handoff"]["mode"] != "login"
                or len(buttons) != 1 or buttons[0]["label"].lower() not in {"log in", "sign in", "login", "登录"}):
            return False
        delivery = _credential(origin, service)
        tab.applyAutofill(plan, delivery, targetOrigin=origin).diff()
        fresh = tab.prepareAutofill("login", targetOrigin=origin)
        if (fresh["formDocument"] != plan["formDocument"] or fresh["submit_controls"] != buttons
                or not fresh["confirmation_gate"]["routine_login_only"]):
            return False
        tab.click(buttons[0]["uid"]).diff()
        return True
    finally:
        tab.close()


@contextmanager
def session(cua, login_url=None, service=None):
    tabs = {}

    def page(domain, url, options):
        target = urlparse(url)
        origin = f"{target.scheme}://{target.netloc}"
        if origin not in tabs:
            tabs[origin] = cua.createBrowserTab("chrome", origin + "/", {
                "sessionLabel": "Agent", "ephemeral": True, "reuseExisting": False})
        return tabs[origin].fetch(url, options)

    try:
        yield dict(bg_fetch_fn=cua.runtime.browser.bg_fetch, tab_fetch_fn=page,
                   relogin=(lambda endpoint: login(cua, endpoint, login_url, service)) if login_url and service else None)
    finally:
        for tab in tabs.values():
            tab.close()


def start(cua, url):
    tab = cua.createBrowserTab("chrome", "about:blank", {"sessionLabel": "Agent", "ephemeral": True})
    try:
        tab.startCapture()
        tab.goto(url).diff()
        return tab.tab_id
    finally:
        if __import__("sys").exc_info()[0]:
            tab.close()


def stop(browser, tab_id, url, name=None):
    from fmu.site_compiler import compile_samples
    try:
        capture = browser.stop_network_capture(tab_id)
        return compile_samples(capture["records"], name=name, url=url, ui_actions=capture["actions"])
    finally:
        browser.close_tab(tab_id)
