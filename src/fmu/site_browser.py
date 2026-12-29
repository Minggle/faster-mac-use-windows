# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Chrome resources owned by a single site invocation."""
import json
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlparse


def load_site_helper(site: str, *, sites_dir: Path | str | None = None) -> str | None:
    """[3.3] Load an optional per-site `_helper.js` script strictly within `sites_dir`."""
    from fmu.headlessify import get_sites_dir, site_slug

    slug = site_slug(site)
    if not slug:
        return None
    root = get_sites_dir(sites_dir).resolve()
    for name in (f"{slug}_helper.js", f"{slug}.helper.js", f"_{slug}_helper.js"):
        cand = (root / name).resolve()
        if cand.is_relative_to(root) and cand.is_file():
            return cand.read_text(encoding="utf-8")
    return None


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
    server = subprocess.Popen(
        autofill_command(service),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        def call(index, tool, **kwargs):
            request = {
                "jsonrpc": "2.0",
                "id": index,
                "method": "tools/call",
                "params": {"name": tool, "arguments": {"target_origin": origin, **kwargs}},
            }
            assert server.stdin is not None and server.stdout is not None
            server.stdin.write(json.dumps(request) + "\n")
            server.stdin.flush()
            raw_line = server.stdout.readline()
            if not raw_line:
                raise ValueError("Agent Autofill closed without replying")
            reply = json.loads(raw_line)
            if "error" in reply or reply.get("result", {}).get("isError"):
                raise ValueError("Agent Autofill declined this login")
            return json.loads(reply["result"]["content"][0]["text"])

        matches = [row for row in call(1, "match_credentials") if row["match"] == "exact-host"]
        if len(matches) != 1:
            raise ValueError("An unambiguous exact-host saved login is required")
        return call(
            2,
            "request_credential",
            credential_id=matches[0]["credential_id"],
            purpose="login",
            delivery="fmu",
            field_ids=["username", "password"],
        )
    finally:
        if server.stdin is not None:
            server.stdin.close()
        if server.stdout is not None:
            server.stdout.close()
        try:
            server.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            server.terminate()
            try:
                server.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def login(cua, endpoint, login_url, service):
    target = urlparse(endpoint)
    parsed_login = urlparse(login_url or "")
    origin = f"{target.scheme}://{target.netloc}"
    if (
        not login_url
        or not service
        or target.username
        or parsed_login.username
        or (parsed_login.scheme, parsed_login.netloc) != (target.scheme, target.netloc)
    ):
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
