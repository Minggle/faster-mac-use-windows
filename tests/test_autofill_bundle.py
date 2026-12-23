# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Offline & headless tests for `fmu setup --with-autofill` and `fmu.autofill_bridge`."""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import autofill_bridge, setup_cmd  # noqa: E402
from fmu.autofill_extract import normalize_target_origin  # noqa: E402
from fmu.cua_runtime import FasterMacUseRuntime  # noqa: E402


def test_setup_with_autofill_antigravity_uvx_fallback_and_no_hard_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Simulate clean machine where agent-autofill is NOT installed locally, only uvx exists
    def fake_which(cmd: str) -> str | None:
        return "/usr/local/bin/uvx" if cmd == "uvx" else None

    rc = setup_cmd.run_setup(
        ["--antigravity", "--with-autofill", "--home", str(tmp_path)],
        which_fn=fake_which,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "# fmu-setup mode=applied" in out
    assert "auto-configured via uvx" in out

    fmu_plugin = tmp_path / ".gemini" / "config" / "plugins" / "faster-mac-use"
    af_plugin = tmp_path / ".gemini" / "config" / "plugins" / "agent-autofill"
    assert (fmu_plugin / "mcp_config.json").is_file()
    assert (af_plugin / "plugin.json").is_file()
    assert (af_plugin / "rules" / "AGENTS.md").is_file()
    assert (af_plugin / "skills" / "agent-autofill" / "SKILL.md").is_file()

    af_mcp = json.loads((af_plugin / "mcp_config.json").read_text(encoding="utf-8"))
    assert af_mcp["mcpServers"]["agent-autofill"] == {
        "command": "uvx",
        "args": ["--from", "agent-autofill", "agent-autofill-server", "--service", "antigravity"],
    }


def test_setup_with_autofill_use_installed_bin_present_vs_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Case A: --use-installed-bin when agent-autofill-server is missing falls back to uvx cleanly (rc=0)
    home_missing = tmp_path / "missing_bin"
    rc = setup_cmd.run_setup(
        ["--antigravity", "--with-autofill", "--use-installed-bin", "--home", str(home_missing)],
        which_fn=lambda _cmd: None,
    )
    assert rc == 0
    out_missing = capsys.readouterr().out
    assert "agent-autofill-server not found on PATH; auto-configured uvx fallback" in out_missing
    assert "uv tool install agent-autofill" in out_missing
    assert "pip install agent-autofill" in out_missing
    af_cfg_fallback = json.loads(
        (
            home_missing
            / ".gemini"
            / "config"
            / "plugins"
            / "agent-autofill"
            / "mcp_config.json"
        ).read_text(encoding="utf-8")
    )
    assert af_cfg_fallback["mcpServers"]["agent-autofill"]["command"] == "uvx"

    # Case B: --use-installed-bin when agent-autofill-server IS installed points directly to binary
    home_present = tmp_path / "present_bin"
    rc2 = setup_cmd.run_setup(
        ["--antigravity", "--with-autofill", "--use-installed-bin", "--home", str(home_present)],
        which_fn=lambda cmd: f"/opt/bin/{cmd}" if cmd in {"agent-autofill-server", "agent-autofill"} else None,
    )
    assert rc2 == 0
    out_present = capsys.readouterr().out
    assert "Agent Hands + Vault bundle active" in out_present
    af_cfg_bin = json.loads(
        (
            home_present
            / ".gemini"
            / "config"
            / "plugins"
            / "agent-autofill"
            / "mcp_config.json"
        ).read_text(encoding="utf-8")
    )
    assert af_cfg_bin["mcpServers"]["agent-autofill"] == {
        "command": "agent-autofill-server",
        "args": ["--service", "antigravity"],
    }


def test_setup_with_autofill_preserves_existing_configs_and_skills(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Existing global ~/.gemini/config/mcp_config.json with agent-autofill -> verified without duplicating plugin
    global_mcp = tmp_path / ".gemini" / "config" / "mcp_config.json"
    global_mcp.parent.mkdir(parents=True, exist_ok=True)
    custom_global = {
        "mcpServers": {
            "agent-autofill": {
                "command": "agent-autofill-server",
                "args": ["--service", "antigravity", "--db", "/vault/custom.sqlite3"],
            }
        }
    }
    global_mcp.write_text(json.dumps(custom_global, indent=2) + "\n", encoding="utf-8")

    rc = setup_cmd.run_setup(
        ["--antigravity", "--with-autofill", "--home", str(tmp_path)],
        which_fn=lambda _cmd: None,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Verified existing agent-autofill MCP entry" in out
    assert not (tmp_path / ".gemini" / "config" / "plugins" / "agent-autofill").exists()
    assert json.loads(global_mcp.read_text(encoding="utf-8")) == custom_global

    # 2. Existing custom Cursor ~/.cursor/mcp.json + existing form-memory SKILL.md -> never clobbered
    home2 = tmp_path / "cursor_home"
    cursor_mcp = home2 / ".cursor" / "mcp.json"
    cursor_mcp.parent.mkdir(parents=True, exist_ok=True)
    cursor_mcp.write_text(
        json.dumps(
            {
                "customTopKey": True,
                "mcpServers": {
                    "existing-other": {"command": "other-mcp"},
                    "agent-autofill": {"command": "custom-af", "args": ["--db", "/my.db"]},
                },
            }
        ),
        encoding="utf-8",
    )
    existing_skill = home2 / ".cursor" / "skills" / "agent-autofill" / "SKILL.md"
    existing_skill.parent.mkdir(parents=True, exist_ok=True)
    existing_skill.write_text("# Custom user form-memory skill\n", encoding="utf-8")

    rc2 = setup_cmd.run_setup(
        ["--cursor", "--claude", "--codex", "--dsh", "--with-autofill", "--home", str(home2)],
        which_fn=lambda cmd: "/usr/bin/uvx" if cmd == "uvx" else None,
    )
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "claude mcp add agent-autofill" in out2
    assert "codex mcp add agent-autofill" in out2
    assert existing_skill.read_text(encoding="utf-8") == "# Custom user form-memory skill\n"

    merged_cursor = json.loads(cursor_mcp.read_text(encoding="utf-8"))
    assert merged_cursor["customTopKey"] is True
    assert merged_cursor["mcpServers"]["existing-other"] == {"command": "other-mcp"}
    assert merged_cursor["mcpServers"]["agent-autofill"] == {
        "command": "custom-af",
        "args": ["--db", "/my.db"],
    }
    assert merged_cursor["mcpServers"]["faster-mac-use"]["command"] == "uvx"

    # DSH cordis.patch.yml has both entries and is idempotent on second run
    dsh_patch = home2 / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    patch_text = dsh_patch.read_text(encoding="utf-8")
    assert "mcp-faster-mac-use" in patch_text
    assert "mcp-agent-autofill" in patch_text
    assert setup_cmd.run_setup(["--dsh", "--with-autofill", "--home", str(home2)]) == 0
    assert dsh_patch.read_text(encoding="utf-8") == patch_text


def test_setup_generic_mcp_config_and_dry_run(tmp_path: Path) -> None:
    generic_cfg = tmp_path / "generic_client" / "mcp.json"
    assert (
        setup_cmd.run_setup(
            ["--mcp-config", str(generic_cfg), "--with-autofill", "--dry-run", "--home", str(tmp_path)],
            which_fn=lambda _cmd: None,
        )
        == 0
    )
    assert not generic_cfg.exists()

    assert (
        setup_cmd.run_setup(
            ["--mcp-config", str(generic_cfg), "--with-autofill", "--home", str(tmp_path)],
            which_fn=lambda _cmd: None,
        )
        == 0
    )
    data = json.loads(generic_cfg.read_text(encoding="utf-8"))
    assert "faster-mac-use" in data["mcpServers"]
    assert "agent-autofill" in data["mcpServers"]


def test_snapshot_extraction_strips_values_and_classifies_handoffs() -> None:
    snapshot = "\n".join(
        [
            '# web tab=t1 group="Agent" els=9 crc=deadbeef seq=2 ms=41.2',
            '@u1 heading "Shipping Address"',
            '+ @u2 input:email "Email address *" val="prefilled-secret@example.com"',
            '@u3 input:text "Street address *"',
            '~ @u4 select "State" val="CA"',
            '- @u5 input:text "Removed Old Field" val="old"',
            '@u6 input:text "Disabled Field" [disabled]',
            '@u7 input:text "6-digit SMS verification code"',
            '@u8 checkbox "I agree to the Terms of Service"',
            '@u9 iframe "Secure card input" origin="https://js.stripe.com"',
            '@u10 button "Complete Purchase"',
        ]
    )

    plan = autofill_bridge.prepare_autofill_plan(
        snapshot,
        target_origin="https://shop.example.com/checkout?session_token=SUPER_SECRET_QUERY",
    )
    serialized = json.dumps(plan)
    assert "prefilled-secret@example.com" not in serialized
    assert "SUPER_SECRET_QUERY" not in serialized

    assert plan["target_origin"] == "https://shop.example.com"
    assert plan["purpose"] == "checkout"
    assert plan["match_form_fields_args"]["target_origin"] == "https://shop.example.com"
    assert plan["match_form_fields_args"]["purpose"] == "checkout"

    by_uid = {f["uid"]: f for f in plan["fields"]}
    assert set(by_uid) == {"@u2", "@u3", "@u4", "@u7", "@u8"}
    assert by_uid["@u2"]["required"] is True
    assert by_uid["@u2"]["page_default"] is True
    assert by_uid["@u2"]["value_state"] == "page_default"
    assert by_uid["@u2"]["section"] == "shipping"
    assert by_uid["@u4"]["type"] == "select"
    assert by_uid["@u4"]["role"] == "combobox"
    assert by_uid["@u8"]["consent"] is True

    # OTP handoff + hosted Stripe iframe financial handoff + mandatory confirmation gate
    assert plan["otp_handoff"]["detected"] is True
    assert plan["otp_handoff"]["fields"][0]["uid"] == "@u7"
    assert "request_messages_auth_code" in plan["otp_handoff"]["recommended_tools"]

    assert plan["financial_handoff"]["detected"] is True
    assert plan["financial_handoff"]["hosted_iframes"][0]["uid"] == "@u9"

    gate = plan["confirmation_gate"]
    assert gate["required"] is True
    assert gate["routine_login_only"] is False
    assert gate["financial_confirmation_mandatory"] is True
    assert gate["must_confirm_before_click"] == ["@u10"]


def test_routine_login_vs_signup_gate_and_split_otp_digits() -> None:
    login_html = """
    <form>
      <label for="u">Username</label>
      <input id="u" name="username" autocomplete="username" required>
      <label for="p">Password</label>
      <input id="p" name="password" type="password" autocomplete="current-password" value="never_echo_me" required>
      <button type="submit">Sign in</button>
    </form>
    """
    login_plan = autofill_bridge.prepare_autofill_plan(
        login_html,
        target_origin="https://app.example.com/login",
    )
    assert "never_echo_me" not in json.dumps(login_plan)
    assert login_plan["purpose"] == "login"
    assert login_plan["credential_handoff"]["detected"] is True
    assert login_plan["credential_handoff"]["mode"] == "login"
    assert login_plan["confirmation_gate"]["routine_login_only"] is True
    assert login_plan["confirmation_gate"]["required"] is False

    # Signup with new-password MUST require confirmation before submit
    signup_html = """
    <form>
      <input name="email" type="email" placeholder="Email">
      <input name="pw" type="password" autocomplete="new-password" placeholder="Create password">
      <button type="submit">Create account</button>
    </form>
    """
    signup_plan = autofill_bridge.prepare_autofill_plan(
        signup_html,
        target_origin="https://app.example.com/signup",
    )
    assert signup_plan["credential_handoff"]["mode"] == "signup_or_change"
    assert signup_plan["confirmation_gate"]["routine_login_only"] is False
    assert signup_plan["confirmation_gate"]["required"] is True
    assert signup_plan["confirmation_gate"]["must_confirm_before_click"] == ["@u3"]

    # 6-box split OTP verification form
    otp_html = """
    <form>
      <input id="d1" maxlength="1" inputmode="numeric">
      <input id="d2" maxlength="1" inputmode="numeric">
      <input id="d3" maxlength="1" inputmode="numeric">
      <input id="d4" maxlength="1" inputmode="numeric">
      <input id="d5" maxlength="1" inputmode="numeric">
      <input id="d6" maxlength="1" inputmode="numeric">
      <button type="submit">Verify</button>
    </form>
    """
    otp_plan = autofill_bridge.prepare_autofill_plan(
        otp_html,
        target_origin="https://auth.example.com",
    )
    assert otp_plan["purpose"] == "2fa_verification"
    assert otp_plan["otp_handoff"]["detected"] is True
    assert otp_plan["otp_handoff"]["split_digits"] is True
    steps = autofill_bridge.build_autofill_steps(otp_plan, {}, otp_code="591024")
    assert steps == [
        {"op": "fill", "uid": f"@u{i}", "value": ch, "targetOrigin": "https://auth.example.com"}
        for i, ch in enumerate("591024", start=1)
    ]


@pytest.mark.parametrize("control", [
    {"role": "button"}, {"type": "submit"}, {"consent": True}, {"status": "consent"}, {"uid": "@u9"},
])
def test_otp_fallback_selects_input_instead_of_form_control(control):
    rows = [{"uid": "@u1", "label": "Verification code", **control}, {"uid": "@u2", "status": "transient"}]
    assert autofill_bridge.build_autofill_steps(rows, otp_code="1234", submit_uids=["@u9"]) == [
        {"op": "fill", "uid": "@u2", "value": "1234"},
    ]


@pytest.mark.parametrize("field", [{"field_id": "@u7"}, {"uid": None, "locator_hints": {"uid": "@u7"}}])
def test_otp_fallback_resolves_uid_like_regular_fields(field):
    steps = autofill_bridge.build_autofill_steps([{"status": "transient", **field}], otp_code="1234")
    assert steps == [{"op": "fill", "uid": "@u7", "value": "1234"}]


def test_otp_fallback_handles_nullable_hints():
    rows = [
        {"field_id": "@u1", "maxlength": 1, "type": None},
        {"uid": None, "locator_hints": {"uid": "@u2"}, "maxlength": 1, "inputmode": None},
        {"uid": "@u3", "maxlength": 1},
        {"uid": "@u4", "maxlength": 1},
    ]
    assert autofill_bridge.build_autofill_steps(rows, otp_code="1234") == [
        {"op": "fill", "uid": f"@u{n}", "value": str(n)} for n in range(1, 5)
    ]


def test_build_autofill_steps_maps_matched_rows_and_blocks_submit_and_consent() -> None:
    matched_rows = [
        {
            "uid": "@u1",
            "field_id": "ship_street",
            "label": "Street address",
            "status": "matched",
            "matched_field_ids": ["home_street"],
            "locator_hints": {"uid": "@u1", "type": "text"},
        },
        {
            "uid": "@u2",
            "field_id": "ship_state",
            "label": "State",
            "status": "matched",
            "matched_field_ids": ["home_state"],
            "locator_hints": {"uid": "@u2", "type": "select", "role": "combobox"},
        },
        {
            "uid": "@u3",
            "field_id": "tos",
            "label": "I agree to Terms of Service",
            "status": "consent",
            "consent": True,
        },
    ]
    steps = autofill_bridge.build_autofill_steps(
        matched_rows,
        {"home_street": "100 Maple Ave", "home_state": "CA"},
        submit_uids=["@u9"],
    )
    assert steps == [
        {"op": "fill", "uid": "@u1", "value": "100 Maple Ave"},
        {"op": "select", "uid": "@u2", "value": "CA"},
    ]

    with pytest.raises(ValueError, match="submit control"):
        autofill_bridge.build_autofill_steps(
            matched_rows,
            {"@u9": "click"},
            submit_uids=["@u9"],
        )

    # Targeting consent checkbox raises ValueError
    with pytest.raises(ValueError, match="consent control"):
        autofill_bridge.build_autofill_steps(
            matched_rows,
            {"@u3": "true"},
        )


def test_cli_autofill_plan_snapshot_html_stdin_and_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fmu_bin = str(ROOT / "bin" / "fmu")

    help_res = subprocess.run(
        [sys.executable, fmu_bin, "autofill-plan", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_res.returncode == 0
    assert "--snapshot" in help_res.stdout

    snap_file = tmp_path / "page.snap"
    snap_file.write_text(
        '@u1 input:email "Work Email *"\n@u2 input:text "Postal Code"\n@u3 button "Continue"\n',
        encoding="utf-8",
    )
    res = subprocess.run(
        [
            sys.executable,
            fmu_bin,
            "autofill-plan",
            "--snapshot",
            str(snap_file),
            "--target-origin",
            "https://acme.example.com",
            "--purpose",
            "signup",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    parsed = json.loads(res.stdout)
    assert parsed["target_origin"] == "https://acme.example.com"
    assert parsed["purpose"] == "signup"
    assert [f["uid"] for f in parsed["fields"]] == ["@u1", "@u2"]
    assert parsed["confirmation_gate"]["must_confirm_before_click"] == ["@u3"]

    # --fields-only via stdin HTML
    from fmu.cli import _run_autofill_plan_cli

    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO('<form><input id="zip" placeholder="ZIP code" autocomplete="postal-code"></form>'),
    )
    rc = _run_autofill_plan_cli(["--html", "-", "--fields-only"])
    assert rc == 0
    fields_only = json.loads(capsys.readouterr().out)
    assert len(fields_only) == 1
    assert fields_only[0]["uid"] == "@u1"
    assert fields_only[0]["autocomplete"] == "postal-code"


@pytest.fixture
def checkout_origin(tmp_path: Path) -> Iterator[str]:
    html_doc = """<!doctype html>
    <html><head><title>Checkout Test</title></head>
    <body>
      <form id="checkout-form" onsubmit="window.__submitted = true; return false;">
        <fieldset>
          <legend>Shipping Address</legend>
          <label for="fn">First Name *</label>
          <input id="fn" name="first_name" autocomplete="shipping given-name" required>
          <label for="st">State</label>
          <select id="st" name="state" autocomplete="shipping address-level1">
            <option value="">Select...</option>
            <option value="CA">CA</option>
            <option value="NY">NY</option>
          </select>
        </fieldset>
        <label for="otp">Verification Code</label>
        <input id="otp" name="otp" autocomplete="one-time-code" maxlength="6" inputmode="numeric">
        <button id="pay-btn" type="submit">Pay $42.00</button>
      </form>
    </body></html>
    """
    (tmp_path / "checkout.html").write_text(html_doc, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=tmp_path)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_reuse_root_url_only_fills_the_requested_origin(checkout_origin: str, tmp_path: Path) -> None:
    rt = FasterMacUseRuntime()
    (tmp_path / "index.html").write_bytes((tmp_path / "checkout.html").read_bytes())
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as other:
        thread = Thread(target=other.serve_forever)
        thread.start()
        try:
            a = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
            assert rt.cua.createBrowserTab("headless", checkout_origin, reuseExisting=True) is a
            b = rt.cua.createBrowserTab("headless", f"http://127.0.0.1:{other.server_port}", reuseExisting=True)
            b.fill("#fn", "blue").diff()
            assert b.evalValue("document.querySelector('#fn').value") == "blue"
            assert a.evalValue("document.querySelector('#fn').value") == ""
        finally:
            rt.shutdown()
            other.shutdown()
            thread.join()


def test_lookup_and_fresh_plan_follow_live_origin(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    other = checkout_origin.replace("127.0.0.1", "localhost")
    try:
        b = rt.cua.createBrowserTab("headless", other + "/checkout.html")
        a = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html?returnTo=" + other)
        assert rt.cua.getTab(other) is b
        assert rt.cua.prepareAutofill(other)["formDocument"] == b.prepareAutofill()["formDocument"]
        criteria = {"session": a.tab_id, "url": other}
        for lookup in (rt.cua.getTab, rt.cua.prepareAutofill):
            with pytest.raises(ValueError, match="origin"):
                lookup(criteria)
        with pytest.raises(ValueError, match="origin"):
            rt.execute({**criteria, "prepareAutofill": True})
        with pytest.raises(ValueError, match="Conflicting"):
            rt.execute({"url": other, "prepareAutofill": {"session": a.tab_id, "url": checkout_origin}})
        old = a.prepareAutofill()
        a.evalValue(f"""document.body.insertAdjacentHTML('afterbegin',
            '<a id="next" href="{other}/checkout.html">Next</a>')""")
        a.click("#next").wait(200).diff()
        fresh = a.prepareAutofill(targetOrigin=other)
        assert fresh["formDocument"] != old["formDocument"]
        a.applyAutofill(fresh, {fresh["fields"][0]["uid"]: "blue"}).diff()
        assert a.evalValue("document.querySelector('#fn').value") == "blue"
        with pytest.raises((ValueError, RuntimeError), match="origin|document"):
            a.applyAutofill(old, {old["fields"][0]["uid"]: "stale"}).diff()
        assert a.evalValue("document.querySelector('#fn').value") == "blue"
    finally:
        rt.shutdown()


def test_form_steps_use_the_explicit_tab_and_stop_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FasterMacUseRuntime()
    bridge = rt.browser.ensure_bridge()
    origins = {11: "http://127.0.0.1:8011", 22: "http://127.0.0.1:8022"}
    batches = []
    response = {}

    def rpc(method, params, **kwargs):
        if method == "createBrowserTab":
            assert "batchReq" not in params
            tid = params["chromeTabId"]
            if tid == 33:
                return {"tabId": 11, "url": origins[11]}
            return {"tabId": tid, "url": origins[tid]}
        if method == "executeBatch":
            batches.append(params)
            return {"ok": True, "guarded": True, "url": origins[params["tabId"]], **response}
        return {}

    monkeypatch.setattr(bridge, "is_connected", lambda: True)
    monkeypatch.setattr(bridge, "call_rpc", rpc)
    try:
        rt.execute({"session": "t1", "chromeTabId": 11})
        for tid in (22, 11, 22):
            rt.execute({"chromeTabId": tid, "steps": [{"fill": {"selector": "#fn", "value": str(tid)}}]})
            batch = batches[-1]
            assert batch["tabId"] == tid
            assert batch["formTarget"] == {"tabId": tid, "origin": origins[tid]}
            assert batch["guardedSteps"][0]["value"] == str(tid)
        before = len(batches)
        fill = {"op": "fill", "selector": "#fn", "value": "dummy"}
        for conflict in ({"session": "t1"}, {"sessionId": "t1"}, {"chromeTabId": 33}, {"tab": 11}, {"mode": "headless"}):
            with pytest.raises((ValueError, RuntimeError), match="chromeTabId"):
                rt.execute({"chromeTabId": 22, "steps": [fill], **conflict})
        for conflict in ({"session": "t1"}, {"windowId": 999}):
            with pytest.raises(ValueError, match="session|windowId"):
                rt.cua.getTab({"chromeTabId": 22, **conflict})
        for plan in (True, {"selector": "form"}):
            with pytest.raises(ValueError, match="windowId"):
                rt.execute({"chromeTabId": 22, "windowId": 999, "prepareAutofill": plan})
        for plan in (11, "11"):
            with pytest.raises(ValueError, match="Conflicting.*chromeTabId"):
                rt.execute({"chromeTabId": 22, "prepareAutofill": plan})
        with pytest.raises(ValueError, match="chromeTabId"):
            rt.browser.create_tab(tab_id="t1", chrome_tab_id=22)
        assert len(batches) == before
        rt.execute({"steps": [{**fill, "chromeTabId": 22, "targetOrigin": origins[22]}]})
        assert batches[-1]["formTarget"] == {"tabId": 22, "origin": origins[22]}
        tab = rt.cua.getTab(11)
        before = len(batches)
        tab.fill("#fn", "dummy").click("#pay-btn")
        rt.browser._tabs["t1"] = rt.browser._tabs["chrome-22"]
        with pytest.raises(ValueError, match="chromeTabId"):
            tab.evalValue("document.title")
        assert len(batches) == before
        response["errors"] = ["step 1 (fill): target not found"]
        with pytest.raises(RuntimeError, match="target not found"):
            rt.execute({"chromeTabId": 22, "steps": [fill, {"wait": 100}, {"click": "#pay-btn"}]})
        assert len(batches) == before + 1
        assert batches[-1]["guardedSteps"] == [fill]
        response.clear()
        for status in ("failed", "error"):
            response["stepResults"] = [{"status": status}]
            with pytest.raises(RuntimeError, match="Form step failed"):
                rt.execute({"chromeTabId": 22, "steps": [fill]})
    finally:
        rt.shutdown()


def test_bound_form_never_retries_after_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = FasterMacUseRuntime()
    bridge = rt.browser.ensure_bridge()
    origin = "http://127.0.0.1:8011"
    targets = []

    def rpc(method, params, **kwargs):
        if method == "createBrowserTab":
            return {"tabId": 11 + len(targets), "url": origin, "profileId": "profile-b"}
        if method == "executeBatch" and params.get("guardedSteps"):
            targets.append(params["tabId"])
            raise RuntimeError("Connection closed")
        return {"ok": True, "url": origin}

    monkeypatch.setattr(bridge, "is_connected", lambda: True)
    monkeypatch.setattr(bridge, "call_rpc", rpc)
    monkeypatch.setattr(bridge, "_resolve_client_for_profile", lambda name: None)
    try:
        rt.execute({"session": "t1", "chromeTabId": 11})
        req = {"session": "t1", "targetOrigin": origin, "mode": "extension",
               "steps": [{"op": "fill", "selector": "#fn", "value": "dummy"}]}
        with pytest.raises(ValueError, match="profile"):
            rt.execute({**req, "chromeTabId": 11, "profile": "profile-a"})
        with pytest.raises(RuntimeError, match="Connection closed"):
            rt.execute(req)
        assert targets == [11]
    finally:
        rt.shutdown()


@pytest.mark.parametrize("reply, message", [
    ({"batchResult": {"ok": True, "success": True, "stepResults": [{"status": "failed"}]}}, "Form step failed"),
    ({}, "Missing form batch result"),
])
def test_prefetched_failed_step_overrides_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply, message) -> None:
    monkeypatch.setenv("FMU_TAB_LEDGER", str(tmp_path / "agent-tabs.json"))
    rt = FasterMacUseRuntime()
    bridge = rt.browser.ensure_bridge()
    origin = "http://127.0.0.1:8011"
    calls = []

    def rpc(method, params, **kwargs):
        if method == "createBrowserTab":
            calls.append(params["batchReq"])
            return {"tabId": 11, "url": origin, **reply}
        return {}

    monkeypatch.setattr(bridge, "is_connected", lambda: True)
    monkeypatch.setattr(bridge, "call_rpc", rpc)
    try:
        with pytest.raises(RuntimeError, match=message):
            rt.execute({"url": origin, "mode": "extension", "steps": [{"fill": {"selector": "#fn", "value": "dummy"}}]})
        assert len(calls) == 1 and calls[0]["formTarget"]["origin"] == origin
    finally:
        rt.shutdown()


def test_browser_origin_serialization() -> None:
    assert normalize_target_origin("http://localhost.:8011/path") == "http://localhost.:8011"
    assert normalize_target_origin("https://BÜCHER.example:443/") == "https://xn--bcher-kva.example"
    assert normalize_target_origin("https://faß.example") == "https://xn--fa-hia.example"
    assert normalize_target_origin("null") is None


def test_homebrew_installs_runtime_dependencies() -> None:
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    formula = (ROOT / "Formula/faster-mac-use.rb").read_text()
    resources = set(re.findall(r'^  resource "([^"]+)" do$', formula, re.M))
    for spec in project["dependencies"]:
        assert re.match(r"[\w.-]+", spec)[0].lower() in resources


def test_autofill_plan_keeps_session_and_checks_nested_origins(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        url = checkout_origin + "/checkout.html"
        first = rt.cua.createBrowserTab("headless", url)
        other = rt.cua.createBrowserTab("headless", url)
        document = first.prepareAutofill()["formDocument"]
        assert other.prepareAutofill()["formDocument"] != document
        request = {"session": first.tab_id, "mode": "headless", "targetOrigin": checkout_origin}
        for spec in (True, first.tab_id, {"targetOrigin": url}, {"target_origin": url}):
            assert json.loads(rt.execute({**request, "prepareAutofill": spec}))["formDocument"] == document
        with pytest.raises(ValueError, match="Conflicting.*session"):
            rt.execute({**request, "prepareAutofill": other.tab_id})
        for key in ("targetOrigin", "target_origin", "expectedOrigin"):
            with pytest.raises(ValueError, match="conflicting autofill target origins"):
                rt.execute({**request, "targetOrigin": "http://127.0.0.1:1", "prepareAutofill": {key: url}})
        with pytest.raises(ValueError, match="conflicting autofill target origins"):
            first.prepareAutofill({"targetOrigin": url}, target_origin="http://127.0.0.1:1")
    finally:
        rt.shutdown()


def test_implicit_upload_cannot_skip_a_split_wait(checkout_origin: str, tmp_path: Path) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          document.querySelector('#fn').value = 'Ada';
          document.querySelector('form').insertAdjacentHTML('beforeend', '<input id="file" type="file">');
          window.fileCounts = [];
          document.querySelector('#pay-btn').onclick = e => {
            e.preventDefault();
            fileCounts.push(document.querySelector('#file').files.length);
          };
        }""")
        file = tmp_path / "test.txt"
        file.write_text("fixture")
        req = {"session": tab.tab_id, "mode": "headless", "targetOrigin": checkout_origin}
        suffix = [{"wait": 100}, {"click": "#pay-btn"}]
        with pytest.raises(RuntimeError, match="Use an upload step"):
            rt.execute({**req, "steps": [{"op": "fill", "selector": "#file", "value": str(file)}, *suffix]})
        assert tab.evalValue("fileCounts") == []
        upload = {"op": "upload", "selector": "#file"}
        for step in (upload, {**upload, "files": []}):
            with pytest.raises(ValueError, match="requires at least one file"):
                rt.execute({**req, "steps": [step, *suffix]})
        tab.evalValue("document.querySelector('#file').disabled=true")
        with pytest.raises(RuntimeError, match="disabled"):
            tab.upload("#file", str(file)).click("#pay-btn").diff()
        tab.evalValue("""() => {
          const file = document.querySelector('#file');
          file.disabled = false;
          file.addEventListener('change', () => queueMicrotask(() => file.value = ''), {once:true});
        }""")
        upload["files"] = [str(file)]
        with pytest.raises(RuntimeError, match="rejected"):
            rt.execute({**req, "steps": [upload, *suffix]})
        assert tab.evalValue("fileCounts") == []
        rt.execute({**req, "steps": [upload, *suffix]})
        assert tab.evalValue("fileCounts") == [1]
        wait = {"waitFor": {"selector": "#pay-btn", "required": True, "timeoutMs": 1000}}
        for steps in (
            [{"op": "type", "selector": "#file", "text": str(file)}],
            [{"wait": 100}, {"type": str(file), "selector": "#file"}],
        ):
            tab.evalValue("document.querySelector('#file').value=''")
            rt.execute({**req, "steps": [*steps, wait, {"click": "#pay-btn"}]})
            assert tab.evalValue("document.querySelector('#file').files[0].name") == file.name
        assert tab.evalValue("fileCounts") == [1, 1, 1]
    finally:
        rt.shutdown()


def test_declarative_form_checks_choices_before_submit_and_suffix(
    checkout_origin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FMU_MACROS_DIR", str(tmp_path / "macros"))
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          const form = document.querySelector('form');
          form.setAttribute('toolname', 'choose');
          form.noValidate = true;
          window.clicks = window.submits = 0;
          form.onsubmit = e => { e.preventDefault(); submits++; };
          document.querySelector('#pay-btn').onclick = () => clicks++;
          document.querySelector('#st option[value=NY]').disabled = true;
          form.insertAdjacentHTML('beforeend', `
            <input type=checkbox name=off disabled>
            <input type=checkbox name=revert onchange="queueMicrotask(() => this.checked=false)">
            <input type=checkbox name=ok>
            <input type=radio name=color value=red onchange="this.checked=false">
            <input type=radio name=color value=blue>`);
        }""")
        req = {"session": tab.tab_id, "mode": "headless"}
        tool = {"op": "callTool", "name": "choose"}
        for args in ({"off": True}, {"revert": True}, {"color": "red"}, {"color": "missing"}):
            with pytest.raises(RuntimeError, match="choice|disabled"):
                rt.execute({**req, "steps": [{**tool, "args": args}]})
        args = {"state": "NY", "__submit": False}
        click = {"click": "#pay-btn"}
        rt.execute({**req, "saveMacro": {
            "name": "choose", "domain": "unrelated.example", "steps": [{"op": "text", "selector": "#fn"}],
        }})
        for suffix in ([click], [{"wait": 100}, click]):
            with pytest.raises(RuntimeError, match="disabled"):
                rt.execute({**req, "steps": [{**tool, "args": args}, *suffix]})
        with pytest.raises(RuntimeError, match="disabled"):
            tab.callTool("choose", args).click("#pay-btn").diff()
        assert tab.evalValue("[clicks, submits]") == [0, 0]
        tab.callTool("choose", {"ok": True, "color": "blue"}).diff()
        tab.callTool("choose", {"state": "CA", "__submit": False}).click("#pay-btn").diff()
        assert tab.evalValue("[clicks, submits]") == [1, 2]
    finally:
        rt.shutdown()


def test_declarative_form_rechecks_fields_and_native_validity(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          const form = document.querySelector('form');
          form.setAttribute('toolname', 'choose');
          window.clicks = window.submits = window.invalid = 0;
          form.onsubmit = e => { e.preventDefault(); submits++; };
          form.addEventListener('invalid', () => invalid++, true);
          document.querySelector('#fn').pattern = '[0-9]+';
          document.querySelector('#pay-btn').onclick = e => { e.preventDefault(); clicks++; };
        }""")

        def choose(value: str) -> None:
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": [
                {"op": "callTool", "name": "choose", "args": {"first_name": value, "state": "CA"}},
                {"wait": 100}, {"click": "#pay-btn"},
            ]})

        for change in ("value = ''", "disabled = true", "name = 'other'"):
            tab.evalValue(f"""() => {{
              const field = document.querySelector('#fn');
              field.disabled = false;
              field.name = 'first_name';
              document.querySelector('#st').onchange = () => field.{change};
            }}""")
            with pytest.raises(RuntimeError, match="rejected|changed"):
                choose("123")
        tab.evalValue("""() => {
          document.querySelector('#st').onchange = null;
          document.querySelector('#fn').name = 'first_name';
        }""")
        for value in ("abc", ""):
            with pytest.raises(RuntimeError, match="validation"):
                choose(value)
        assert tab.evalValue("[clicks, submits, invalid]") == [0, 0, 2]
        choose("123")
        tab.evalValue("document.querySelector('form').noValidate = true")
        choose("abc")
        assert tab.evalValue("[clicks, submits, invalid]") == [2, 2, 2]
    finally:
        rt.shutdown()


def test_editor_and_input_listeners_must_accept_the_value_before_click(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          document.querySelector('#fn').value = 'Ada';
          window.clicks = 0;
          document.querySelector('#pay-btn').onclick = e => { e.preventDefault(); clicks++; };
          document.querySelector('form').insertAdjacentHTML('beforeend', `
            <div id="paste" contenteditable="true" onpaste="event.preventDefault()"></div>
            <div id="rewrite" contenteditable="true" oninput="this.innerText='no'"></div>
            <div id="valid" contenteditable="true"></div>
            <input id="micro" oninput="queueMicrotask(() => this.value='')">
            <input id="disable" onchange="this.disabled=true">`);
        }""")
        req = {"session": tab.tab_id, "mode": "headless", "targetOrigin": checkout_origin}
        for selector, value, waits in (
            ("#paste", "blue\nred", []), ("#rewrite", "blue", []), ("#rewrite", "blue\nred", []),
            ("#micro", "blue", []), ("#micro", "blue", [{"wait": 100}]), ("#disable", "blue", []),
        ):
            fill = {"op": "fill", "selector": selector, "value": value}
            with pytest.raises(RuntimeError, match="rejected"):
                rt.execute({**req, "steps": [fill, *waits, {"click": "#pay-btn"}]})
        assert tab.evalValue("clicks") == 0
        tab.fill("#valid", "blue\nred").click("#pay-btn").diff()
        assert tab.evalValue("document.querySelector('#valid').innerText") == "blue\nred"
        assert tab.evalValue("clicks") == 1
    finally:
        rt.shutdown()


def test_plain_form_rechecks_earlier_writes_and_native_submission(checkout_origin: str) -> None:
    from playwright.sync_api import Error as PlaywrightError

    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          const form = document.querySelector('form');
          window.submits = window.invalid = window.after = 0;
          form.onsubmit = e => { e.preventDefault(); submits++; };
          form.addEventListener('invalid', () => invalid++, true);
          document.body.insertAdjacentHTML('beforeend', '<button id="after" onclick="window.after++">Next</button>');
        }""")
        plan = tab.prepareAutofill()
        values = {"fn": "blue", "st": "NY"}
        for change in ("value = ''", "disabled = true", "name = 'other'"):
            tab.evalValue(f"""() => {{
              const field = document.querySelector('#fn');
              field.disabled = false;
              field.name = 'first_name';
              document.querySelector('#st').onchange = () => field.{change};
            }}""")
            with pytest.raises(RuntimeError, match="rejected|changed"):
                tab.applyAutofill(plan, values).click("#pay-btn").click("#after").diff()
        tab.evalValue("""() => {
          const field = document.querySelector('#fn');
          field.name = 'first_name';
          document.querySelector('#st').onchange = () => field.value = '';
        }""")
        plan = tab.prepareAutofill()
        with pytest.raises(RuntimeError, match="rejected"):
            tab.applyAutofill(plan, values).diff()
        with pytest.raises(RuntimeError, match="rejected"):
            tab.fill("#fn", "blue").wait(100).select("#st", "NY").click("#pay-btn").diff()
        tab.evalValue("""() => {
          document.querySelector('#fn').oninput = e => setTimeout(() => e.target.value = '', 30);
        }""")
        with pytest.raises(RuntimeError, match="rejected"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": [
                {"op": "fill", "selector": "#fn", "value": "blue"}, {"wait": 100},
                {"click": "#pay-btn"}, {"click": "#after"},
            ]})
        tab.evalValue("document.querySelector('#fn').oninput = null")
        first, second = rt.cua.buildAutofillSteps(plan, values)
        with pytest.raises(RuntimeError, match="rejected"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": [
                first, {"waitFor": {"selector": "#st", "required": True}}, second, {"click": "#pay-btn"},
            ]})
        tab.evalValue("""() => {
          document.querySelector('#st').onchange = null;
          document.querySelector('#fn').pattern = '[0-9]+';
        }""")
        for enter in (True, False):
            tab.applyAutofill(plan, values)
            with pytest.raises(RuntimeError, match="validation"):
                (tab.press("Enter") if enter else tab.click("#pay-btn")).click("#after").diff()
        assert tab.evalValue("[submits, after, invalid]") == [0, 0, 2]
        with pytest.raises(PlaywrightError, match="Form failed native validation"):
            tab.click("#pay-btn").click("#after").diff()
        tab.fill("#fn", "123").press("Enter").click("#after").diff()
        tab.evalValue("document.querySelector('#pay-btn').formNoValidate = true")
        tab.fill("#fn", "blue").click("#pay-btn").click("#after").diff()
        assert tab.evalValue("[submits, after, invalid]") == [2, 2, 3]
    finally:
        rt.shutdown()


def test_prepare_and_lookup_share_mode_and_path_filters(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        url = checkout_origin + "/checkout.html"
        tab = rt.cua.createBrowserTab("headless", url)
        opts = {"url": url, "mode": "chrome", "reuseExisting": True, "requireExtension": True}
        for spec in ({"prepareAutofill": True, **opts}, {"prepareAutofill": opts},
                     {"prepareAutofill": tab.tab_id, **opts}):
            with pytest.raises((ValueError, RuntimeError), match="mode|matching"):
                rt.execute(spec)
        with pytest.raises(RuntimeError, match="matching"):
            rt.cua.getTab(opts)
        with pytest.raises((ValueError, RuntimeError), match="extension|Extension"):
            rt.cua.createBrowserTab(opts)
        with pytest.raises(ValueError, match="mode"):
            tab.prepareAutofill({"require_extension": True})
        for lookup in (rt.cua.getTab, rt.cua.prepareAutofill):
            with pytest.raises(ValueError, match="path"):
                lookup({"session": tab.tab_id, "url": url + "/other"})
        assert rt.cua.getTab(tab.tab_id, url=url) is tab
        assert rt.cua.createBrowserTab({**opts, "requireExtension": False}) is tab
    finally:
        rt.shutdown()


def test_prepared_fields_cannot_follow_in_place_changes(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("window.writes = 0; document.addEventListener('input', () => writes++)")
        for change in ("name='city'", "type='email'", "autocomplete='email'", "id='email'"):
            plan = tab.prepareAutofill()
            field = plan["match_form_fields_args"]["fields"][0]
            rows = [{"uid": field["uid"], "field_id": field["field_id"], "status": "matched",
                     "matched_field_ids": ["contact"]}]
            steps = rt.cua.buildAutofillSteps(rows, {"contact": "test"})
            tab.evalValue("document.querySelector('input')." + change)
            for source in (plan, rows):
                with pytest.raises(RuntimeError, match="field changed"):
                    tab.applyAutofill(source, {field["uid"]: "test"}).diff()
            with pytest.raises(RuntimeError, match="field changed"):
                rt.execute({"session": tab.tab_id, "mode": "headless", "steps": steps})
        assert tab.evalValue("writes") == 0
        tab.applyAutofill(tab.prepareAutofill(), {"email": "ada@example.test"}).diff()
        assert tab.evalValue("document.querySelector('#email').value") == "ada@example.test"
    finally:
        rt.shutdown()


def test_prepared_wrapped_input_matches_live_target(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          document.querySelector('#fn').outerHTML =
            '<div role="textbox" id="wrapped-email" aria-label="Email address"><input id="entry" type="text"></div>';
          window.writes = 0;
          document.addEventListener('input', () => writes++);
        }""")
        plan = tab.prepareAutofill()
        field = next(f for f in plan["match_form_fields_args"]["fields"] if f.get("label") == "Email address")
        rows = [{"uid": field["uid"], "field_id": field["field_id"], "status": "matched",
                 "matched_field_ids": ["h_email"]}]
        steps = rt.cua.buildAutofillSteps(rows, {"h_email": "ada@example.test"})
        for apply_fn, expected in (
            (lambda: tab.applyAutofill(plan, {field["uid"]: "a@example.test"}).diff(), "a@example.test"),
            (lambda: tab.applyAutofill(rows, {"h_email": "b@example.test"}).diff(), "b@example.test"),
            (lambda: rt.execute({"session": tab.tab_id, "mode": "headless", "steps": steps}), "ada@example.test"),
        ):
            apply_fn()
            assert tab.evalValue("document.querySelector('#wrapped-email input').value") == expected
        tab.evalValue("""() => {
          window.writes = 0;
          const wrap = document.querySelector('#wrapped-email');
          wrap.querySelector('input').value = '';
          wrap.id = 'wrapped-city';
          wrap.setAttribute('aria-label', 'City');
          wrap.setAttribute('autocomplete', 'address-level2');
        }""")
        for source, vals in ((plan, {field["uid"]: "bad"}), (rows, {"h_email": "bad"})):
            with pytest.raises(RuntimeError, match="field changed"):
                tab.applyAutofill(source, vals).diff()
        with pytest.raises(RuntimeError, match="field changed"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": steps})
        assert tab.evalValue("[document.querySelector('#wrapped-city input').value, writes]") == ["", 0]
        fresh = tab.prepareAutofill()
        tab.applyAutofill(fresh, {"wrapped-city": "Boston"}).diff()
        assert tab.evalValue("document.querySelector('#wrapped-city input').value") == "Boston"
        tab.evalValue("window.writes = 0; document.querySelector('#entry').outerHTML = '<input id=city name=city>'")
        for source, vals in ((fresh, {"wrapped-city": "bad"}), (plan, {field["uid"]: "bad"}), (rows, {"h_email": "bad"})):
            with pytest.raises(RuntimeError, match="field changed"):
                tab.applyAutofill(source, vals).diff()
        with pytest.raises(RuntimeError, match="field changed"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": steps})
        assert tab.evalValue("[document.querySelector('#wrapped-city input').value, writes]") == ["", 0]
        # Post-input replacement of the wrapped inner input into a hidden container must fail before continuing.
        tab.evalValue("""() => {
          document.querySelector('#wrapped-city').outerHTML =
            '<div role="textbox" id="swap-box" aria-label="Email address"><input id="swap-old" type="text"></div>'
            + '<div id="swap-past" hidden></div>'
            + '<button type="button" id="swap-after" onclick="window.swapNext++">Next</button>';
          window.swapNext = 0;
          const old = document.querySelector('#swap-old');
          old.addEventListener('change', () => {
            document.querySelector('#swap-past').appendChild(old);
            document.querySelector('#swap-box').insertAdjacentHTML('beforeend', '<input id="swap-live" type="text">');
          });
        }""")
        swap_plan = tab.prepareAutofill()
        swap_field = next(f for f in swap_plan["fields"] if f.get("label") == "Email address")
        with pytest.raises(RuntimeError, match="field changed"):
            tab.applyAutofill(swap_plan, {swap_field["uid"]: "ada@example.test"}).click("#swap-after").diff()
        assert tab.evalValue("[document.querySelector('#swap-live').value, swapNext]") == ["", 0]
    finally:
        rt.shutdown()


def test_declarative_webmcp_enforces_form_owner(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          window.nextClicks = window.edits = 0;
          const form = document.querySelector('form');
          form.setAttribute('toolname', 'checkout');
          form.setAttribute('toolautosubmit', '');
          form.addEventListener('submit', e => { window.submittedFirst = new FormData(e.target).get('first_name'); });
          document.querySelector('#fn').insertAdjacentHTML('beforebegin', '<input id=city name=city>');
          document.body.insertAdjacentHTML('beforeend',
            '<form id=second></form><button type=button id=after onclick="nextClicks++">Next</button>');
          document.querySelector('#fn').addEventListener('input', () => edits++);
        }""")
        for setup, args in (
            ("document.querySelector('#fn').setAttribute('form', 'second')", {"first_name": "Ada"}),
            ("document.querySelector('#fn').setAttribute('form', 'absent')", {"first_name": "Ada"}),
            ("(() => { const f = document.querySelector('#fn'); f.setAttribute('form', 'second'); f.type = 'radio'; f.value = 'Ada'; })()",
             {"first_name": "Ada"}),
            ("""() => {
              const fn = document.querySelector('#fn');
              fn.type = 'text';
              fn.value = '';
              fn.removeAttribute('form');
              document.querySelector('#city').onchange = () => fn.setAttribute('form', 'second');
            }""", {"city": "Boston", "first_name": "Ada"}),
        ):
            tab.evalValue(setup)
            with pytest.raises(RuntimeError, match="Unavailable form field"):
                tab.callTool("checkout", args).click("#after").diff()
        assert tab.evalValue("[!!window.__submitted, nextClicks, edits, new FormData(document.querySelector('#second')).get('first_name')]") == [False, 0, 0, ""]
        tab.evalValue("""() => {
          const fn = document.querySelector('#fn');
          document.querySelector('#city').onchange = null;
          fn.setAttribute('form', 'checkout-form');
          document.body.appendChild(fn);
        }""")
        tab.callTool("checkout", {"first_name": "Ada"}).click("#after").diff()
        assert tab.evalValue("[!!window.__submitted, nextClicks, submittedFirst]") == [True, 1, "Ada"]
        for clobber in ('<input name="elements">', '<input id="elements">', '<input name="elements" type="hidden">'):
            tab.evalValue(f"""() => {{
              window.__submitted = false;
              window.submittedFirst = null;
              document.querySelectorAll('#checkout-form [name="elements"], #checkout-form #elements').forEach(n => n.remove());
              document.querySelector('#checkout-form').insertAdjacentHTML('beforeend', {clobber!r});
            }}""")
            tab.callTool("checkout", {"first_name": "Grace"}).diff()
            assert tab.evalValue("[!!window.__submitted, submittedFirst]") == [True, "Grace"]
    finally:
        rt.shutdown()


def test_prepared_label_retarget_and_live_counter_stability(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          document.querySelector('#fn').outerHTML =
            '<label id=caption for=entry>Notes <span id=count>0/100</span></label>'
            + '<textarea id=entry maxlength=100 aria-labelledby=caption></textarea>'
            + '<button type=button id=after onclick="window.nextClicks++">Next</button>';
          window.nextClicks = 0;
          const e = document.querySelector('#entry');
          e.addEventListener('input', () => { document.querySelector('#count').textContent = e.value.length + '/100'; });
        }""")
        plan = tab.prepareAutofill()
        steps = rt.cua.buildAutofillSteps(plan, {"entry": "hello"})
        tab.fill("#entry", "hello").click("#after").diff()
        assert tab.evalValue("[document.querySelector('#entry').value, document.querySelector('#count').textContent, nextClicks]") == ["hello", "5/100", 1]
        tab.evalValue("document.querySelector('#entry').value = ''; document.querySelector('#count').textContent = '0/100';")
        tab.applyAutofill(plan, {"entry": "hello"}).click("#after").diff()
        assert tab.evalValue("[document.querySelector('#entry').value, document.querySelector('#count').textContent, nextClicks]") == ["hello", "5/100", 2]
        tab.evalValue("document.querySelector('#entry').value = ''; document.querySelector('#count').textContent = '0/100';")
        rt.execute({"session": tab.tab_id, "mode": "headless", "steps": [*steps, {"op": "click", "selector": "#after"}]})
        assert tab.evalValue("[document.querySelector('#entry').value, document.querySelector('#count').textContent, nextClicks]") == ["hello", "5/100", 3]

        for html, mutate in (
            ('<label for="ret">Email address</label><input id="ret">', "document.querySelector('label[for=ret]').textContent = 'City'"),
            ('<label><span>Email address</span><input id="ret"></label>', "document.querySelector('label span').textContent = 'City'"),
            ('<label for="ret"><span id="m">Email address</span><span id="c" hidden>City</span></label><input id="ret">', "(() => { document.querySelector('#m').hidden = true; document.querySelector('#c').hidden = false; })()"),
            ('<span id="hl" hidden>Email address</span><input id="ret" aria-labelledby="hl">', "document.querySelector('#hl').textContent = 'City'"),
            ('<span id="hl" style="display:none">Email address</span><input id="ret" aria-labelledby="hl">', "document.querySelector('#hl').textContent = 'City'"),
            ('<span id="hl" hidden>Email address</span><span id="hd" hidden>City</span><input id="ret" aria-labelledby="hl">', "document.querySelector('#ret').setAttribute('aria-labelledby', 'hd')"),
            ('<label id="hl" for="ret" hidden>Email address</label><input id="ret">', "document.querySelector('#hl').textContent = 'City'"),
            ('<input id="ret" placeholder="Email address">', "document.querySelector('#ret').placeholder = 'City'"),
            ('<input id="ret" aria-label="Email address">', "document.querySelector('#ret').setAttribute('aria-label', 'City')"),
            ('<span id="tag">Email address</span><input id="ret" aria-labelledby="tag">', "document.querySelector('#tag').textContent = 'City'"),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = {html!r};
              window.retWrites = 0;
              document.querySelector('#ret').addEventListener('input', () => window.retWrites++);
            }}""")
            p = tab.prepareAutofill()
            row = p["match_form_fields_args"]["fields"][0]
            rows = [{"uid": row["uid"], "field_id": row["field_id"], "status": "matched", "matched_field_ids": ["h_email"]}]
            exported = rt.cua.buildAutofillSteps(rows, {"h_email": "ada@example.test"})
            tab.evalValue(mutate)
            for source, vals in ((p, {row["uid"]: "ada@example.test"}), (rows, {"h_email": "ada@example.test"})):
                with pytest.raises(RuntimeError, match="field changed"):
                    tab.applyAutofill(source, vals).diff()
            with pytest.raises(RuntimeError, match="field changed"):
                rt.execute({"session": tab.tab_id, "mode": "headless", "steps": exported})
            assert tab.evalValue("[document.querySelector('#ret').value, retWrites]") == ["", 0]
            fresh = tab.prepareAutofill()
            tab.applyAutofill(fresh, {fresh["fields"][0]["uid"]: "Boston"}).diff()
            assert tab.evalValue("document.querySelector('#ret').value") == "Boston"
        # Clearing an example placeholder on focus must not invalidate a labeled prepared field
        # (including when effective label falls back to matching name/id).
        for html, orig_ph in (
            ('<label for="ph">Email address</label><input id="ph" name="email" type="email" autocomplete="email" placeholder="name@example.test">', "name@example.test"),
            ('<input id="ph" name="email" type="email" autocomplete="email" aria-label="Email address" placeholder="name@example.test">', "name@example.test"),
            ('<input id="ph" name="email" type="email" autocomplete="email" placeholder="email">', "email"),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = {html!r};
              const el = document.querySelector('#ph');
              el.addEventListener('focus', () => el.removeAttribute('placeholder'));
            }}""")
            p = tab.prepareAutofill()
            uid = p["fields"][0]["uid"]
            steps_ph = rt.cua.buildAutofillSteps(p, {uid: "ada@example.test"})
            tab.applyAutofill(p, {uid: "ada@example.test"}).diff()
            assert tab.evalValue("document.querySelector('#ph').value") == "ada@example.test"
            tab.evalValue(f"const el = document.querySelector('#ph'); el.value = ''; el.placeholder = {orig_ph!r};")
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": steps_ph})
            assert tab.evalValue("document.querySelector('#ph').value") == "ada@example.test"
        # Live progress/status regions inside a fieldset legend (counter or role="status" aria-live)
        # must not invalidate sibling prepared fields, while swapping the legend section (Billing -> Shipping),
        # person role (Patient -> Parent / Guardian), or static passenger index (Passenger 1 of 2 -> Passenger 2 of 2)
        # must fail before writing (both before and during focus).
        for legend_html, kind, expect_ok in (
            ('Billing contact <span id="count" aria-live="polite">0/2</span>', "counter", True),
            ('Billing contact <span id="count" role="status" aria-live="polite">2 remaining</span>', "remaining", True),
            ('Billing contact <span id="count" aria-live="polite">0/2</span>', "section", False),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = `
                <fieldset id="address">
                  <legend id="caption">{legend_html}</legend>
                  <label for="firstName">First name</label><input id="firstName" name="first_name" autocomplete="given-name">
                  <label for="entry">Email address</label><input id="entry" type="email" name="email" autocomplete="email">
                </fieldset>`;
              window.lpWrites = 0;
              const refs = [...document.querySelectorAll('#address input')];
              for (const el of refs) el.oninput = () => {{
                window.lpWrites++;
                if ({kind!r} === 'section') document.querySelector('#caption').textContent = 'Shipping contact';
                if ({kind!r} === 'counter') document.querySelector('#count').textContent = refs.filter(i => i.value).length + '/2';
                if ({kind!r} === 'remaining') document.querySelector('#count').textContent = refs.filter(i => !i.value).length + ' remaining';
              }};
            }}""")
            p = tab.prepareAutofill()
            vals = {p["fields"][0]["uid"]: "Ada", p["fields"][1]["uid"]: "ada@example.test"}
            if expect_ok:
                tab.applyAutofill(p, vals).diff()
                exp_cnt = "2/2" if kind == "counter" else "0 remaining"
                assert tab.evalValue("[document.querySelector('#firstName').value, document.querySelector('#entry').value, document.querySelector('#count').textContent, lpWrites]") == ["Ada", "ada@example.test", exp_cnt, 2]
            else:
                with pytest.raises(RuntimeError, match="field changed"):
                    tab.applyAutofill(p, vals).diff()
                assert tab.evalValue("[document.querySelector('#firstName').value, document.querySelector('#entry').value, lpWrites]") == ["Ada", "", 1]
        for legend_before_html, after_legend in (
            ('<legend id="person">Patient</legend>', "Parent / Guardian"),
            ('<legend><span id="person" aria-live="polite">Patient</span></legend>', "Parent / Guardian"),
            ('<legend id="person">Passenger 1 of 2</legend>', "Passenger 2 of 2"),
        ):
            for on_focus in (False, True):
                tab.evalValue(f"""() => {{
                  document.querySelector('#checkout-form').innerHTML = `
                    <fieldset id="contact">{legend_before_html}
                    <label for="entry">Email</label><input id="entry" type="email" name="email" autocomplete="email"></fieldset>`;
                  window.personWrites = 0;
                  document.querySelector('#entry').oninput = () => window.personWrites++;
                }}""")
                p = tab.prepareAutofill()
                uid = p["fields"][0]["uid"]
                if on_focus:
                    tab.evalValue(f"document.querySelector('#entry').onfocus = () => {{ document.querySelector('#person').textContent = {after_legend!r}; }}")
                else:
                    tab.evalValue(f"document.querySelector('#person').textContent = {after_legend!r}")
                with pytest.raises(RuntimeError, match="field changed"):
                    tab.applyAutofill(p, {uid: "patient@example.test"}).diff()
                assert tab.evalValue("[document.querySelector('#entry').value, personWrites]") == ["", 0]
        # Focus-time label retargeting must fail before writing for prepared fields.
        for html, on_focus in (
            ('<label id="fl" for="ret">Email address</label><input id="ret">', "document.querySelector('#fl').textContent = 'City'"),
            ('<input id="ret" aria-label="Email address">', "e.setAttribute('aria-label', 'City')"),
            ('<input id="ret" placeholder="Email address">', "e.placeholder = 'City'"),
            ('<span id="fl">Email address</span><input id="ret" aria-labelledby="fl">', "document.querySelector('#fl').textContent = 'City'"),
            ('<fieldset><legend id="fl">Billing email</legend><fieldset><input id="ret" type="email" name="email" autocomplete="email" placeholder="email"></fieldset></fieldset>', "e.removeAttribute('placeholder'); document.querySelector('#fl').textContent = 'Shipping email'"),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = {html!r};
              window.retWrites = 0;
              const e = document.querySelector('#ret');
              e.addEventListener('input', () => window.retWrites++);
              e.onfocus = () => {{ {on_focus}; }};
            }}""")
            p = tab.prepareAutofill()
            uid = p["fields"][0]["uid"]
            with pytest.raises(RuntimeError, match="field changed"):
                tab.applyAutofill(p, {uid: "ada@example.test"}).diff()
            assert tab.evalValue("[document.querySelector('#ret').value, retWrites]") == ["", 0]
        # Plain (unprepared) fill/select must still allow harmless onfocus attribute updates.
        for html, on_focus, op_fn, expected in (
            ('<input id="pf" type="email" name="email">', "e.autocomplete = 'off'", lambda: tab.fill("#pf", "ada@example.test").diff(), "ada@example.test"),
            ('<input id="pf" name="arrival">', "e.type = 'date'", lambda: tab.fill("#pf", "2026-12-24").diff(), "2026-12-24"),
            ('<select id="pf" name="city"><option value=""></option><option value="Boston">Boston</option></select>', "e.autocomplete = 'off'", lambda: tab.select("#pf", "Boston").diff(), "Boston"),
            ('<input name="email" aria-label="Email address">', "e.id = 'form-control-email'", lambda: tab.fill('[name="email"]', "ada@example.test").diff(), "ada@example.test"),
            ('<select name="billing" aria-label="Billing city"><option value=""></option><option value="Boston">Boston</option></select>', "e.id = 'form-control-billing'", lambda: tab.select('[name="billing"]', "Boston").diff(), "Boston"),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = {html!r};
              const e = document.querySelector('#checkout-form input, #checkout-form select');
              e.onfocus = () => {{ {on_focus}; }};
            }}""")
            op_fn()
            assert tab.evalValue("document.querySelector('#checkout-form input, #checkout-form select').value") == expected
        # Plain fill/select must reject focus-time id/name retargeting before writing.
        for html, on_focus, op_fn in (
            ('<input id="pf" name="email">', "e.id = 'city'; e.name = 'city'", lambda: tab.fill("#pf", "ada@example.test").diff()),
            ('<input id="pf" name="email">', "e.name = 'city'", lambda: tab.fill('[name="email"]', "ada@example.test").diff()),
            ('<select id="pf" name="billing"><option value=""></option><option value="Boston">Boston</option></select>', "e.id = 'shipping'; e.name = 'shipping'", lambda: tab.select("#pf", "Boston").diff()),
            ('<select id="pf" name="billing"><option value=""></option><option value="Boston">Boston</option></select>', "e.name = 'shipping'", lambda: tab.select('[name="billing"]', "Boston").diff()),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = {html!r};
              window.pfWrites = 0;
              const e = document.querySelector('#pf');
              e.addEventListener('input', () => window.pfWrites++);
              e.onfocus = () => {{ {on_focus}; }};
            }}""")
            with pytest.raises(RuntimeError, match="field changed"):
                op_fn()
            assert tab.evalValue("[document.querySelector('#checkout-form input, #checkout-form select').value, pfWrites]") == ["", 0]
        # Plain fill/select must reject focus-time cross-section moves while allowing in-place id addition.
        for ctrl_html, target_sel, value, is_select in (
            ('<input name="email" type="email" aria-label="Email address">', '#billing [name="email"]', "ada@example.test", False),
            ('<select name="city" aria-label="City"><option value=""></option><option value="Boston">Boston</option></select>', '#billing [name="city"]', "Boston", True),
        ):
            for keep in (False, True):
                tab.evalValue(f"""() => {{
                  document.querySelector('#checkout-form').innerHTML =
                    '<fieldset id="billing"><legend>Billing</legend>' + {ctrl_html!r} + '</fieldset>' +
                    '<fieldset id="shipping"><legend>Shipping</legend></fieldset>';
                  window.spWrites = 0;
                  const f = document.querySelector('#checkout-form');
                  const el = f.querySelector('input, select');
                  f.oninput = () => window.spWrites++;
                  el.onfocus = () => {{
                    if ({str(keep).lower()}) {{ el.id = 'billing-' + el.name; return; }}
                    const clone = el.cloneNode(true);
                    clone.id = 'billing-' + el.name;
                    el.before(clone);
                    el.id = 'shipping-' + el.name;
                    f.querySelector('#shipping').append(el);
                  }};
                }}""")
                action = (
                    (lambda: tab.select(target_sel, value).diff())
                    if is_select
                    else (lambda: tab.fill(target_sel, value).diff())
                )
                if keep:
                    action()
                    assert tab.evalValue(f"[document.querySelector({target_sel!r}).value, spWrites]") == [value, 1]
                else:
                    with pytest.raises(RuntimeError, match="field changed"):
                        action()
                    assert tab.evalValue(f"[document.querySelector({target_sel!r}).value, document.querySelector('#shipping [name]').value, spWrites]") == ["", "", 0]
        # Plain fill/select targeted by transient placeholder/autocomplete selectors must allow clearing
        # placeholder or toggling autocomplete on the same unchanged control, while rejecting if a replacement
        # control matches the selector after focus.
        for ctrl_html, target_sel, value, is_select, focus_js, swap_js in (
            (
                '<input id="em" name="email" type="email" placeholder="name@example.test" autocomplete="email" aria-label="Email address">',
                'input[placeholder="name@example.test"]',
                "ada@example.test",
                False,
                "el.removeAttribute('placeholder');",
                "const c = el.cloneNode(true); c.id = 'other'; c.name = 'other'; c.placeholder = 'name@example.test'; el.after(c);",
            ),
            (
                '<input id="em" name="email" type="email" autocomplete="email" aria-label="Email address">',
                '[autocomplete="email"]',
                "ada@example.test",
                False,
                "el.autocomplete = 'off';",
                "const c = el.cloneNode(true); c.id = 'other'; c.name = 'other'; c.autocomplete = 'email'; el.after(c);",
            ),
            (
                '<select id="ct" name="city" autocomplete="address-level2" aria-label="City"><option value=""></option><option value="Boston">Boston</option></select>',
                '[autocomplete="address-level2"]',
                "Boston",
                True,
                "el.autocomplete = 'off';",
                "const c = el.cloneNode(true); c.id = 'other'; c.name = 'other'; c.autocomplete = 'address-level2'; el.after(c);",
            ),
        ):
            for swap in (False, True):
                tab.evalValue(f"""() => {{
                  document.querySelector('#checkout-form').innerHTML = {ctrl_html!r};
                  window.trWrites = 0;
                  const f = document.querySelector('#checkout-form');
                  const el = f.querySelector('input, select');
                  f.oninput = () => window.trWrites++;
                  el.onfocus = () => {{ {focus_js} {swap_js if swap else ''} }};
                }}""")
                action = (
                    (lambda: tab.select(target_sel, value).diff())
                    if is_select
                    else (lambda: tab.fill(target_sel, value).diff())
                )
                if swap:
                    with pytest.raises(RuntimeError, match="field changed"):
                        action()
                    assert tab.evalValue("[document.querySelector('#checkout-form input, #checkout-form select').value, trWrites]") == ["", 0]
                else:
                    action()
                    assert tab.evalValue("[document.querySelector('#checkout-form input, #checkout-form select').value, trWrites]") == [value, 1]
        # Plain fill/select must reject focus-time semantic autocomplete switches (e.g. billing -> shipping),
        # even when placeholder is also cleared on focus.
        for ctrl_html, target_sel, value, is_select, focus_js in (
            (
                '<input id="em" name="email" type="email" placeholder="name@example.test" autocomplete="billing email" aria-label="Email address">',
                '[autocomplete="billing email"]',
                "ada@example.test",
                False,
                "el.autocomplete = 'shipping email';",
            ),
            (
                '<input id="em" name="email" type="email" placeholder="name@example.test" autocomplete="billing email" aria-label="Email address">',
                'input[placeholder="name@example.test"]',
                "ada@example.test",
                False,
                "el.removeAttribute('placeholder'); el.autocomplete = 'shipping email';",
            ),
            (
                '<select id="ct" name="city" autocomplete="billing address-level2" aria-label="City"><option value=""></option><option value="Boston">Boston</option></select>',
                '[autocomplete="billing address-level2"]',
                "Boston",
                True,
                "el.autocomplete = 'shipping address-level2';",
            ),
        ):
            tab.evalValue(f"""() => {{
              document.querySelector('#checkout-form').innerHTML = {ctrl_html!r};
              window.acWrites = 0;
              const f = document.querySelector('#checkout-form');
              const el = f.querySelector('input, select');
              f.oninput = () => window.acWrites++;
              el.onfocus = () => {{ {focus_js} }};
            }}""")
            action = (
                (lambda: tab.select(target_sel, value).diff())
                if is_select
                else (lambda: tab.fill(target_sel, value).diff())
            )
            with pytest.raises(RuntimeError, match="field changed"):
                action()
            assert tab.evalValue("[document.querySelector('#checkout-form input, #checkout-form select').value, acWrites]") == ["", 0]
    finally:
        rt.shutdown()


def test_native_validation_survives_clobbered_novalidate_input(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          const f = document.querySelector('#checkout-form');
          f.setAttribute('toolname', 'checkout');
          f.setAttribute('toolautosubmit', '');
          f.insertAdjacentHTML('beforeend', '<input type=hidden name=noValidate><input type=hidden name=checkValidity>');
          document.querySelector('#fn').pattern = '[0-9]+';
          window.nextClicks = 0;
          document.body.insertAdjacentHTML('beforeend', '<button type=button id=after onclick="nextClicks++">Next</button>');
        }""")
        for action in (
            lambda: tab.callTool("checkout", {"first_name": "blue"}).click("#after").diff(),
            lambda: tab.fill("#fn", "blue").click("#pay-btn").click("#after").diff(),
            lambda: tab.fill("#fn", "blue").press("Enter").click("#after").diff(),
        ):
            with pytest.raises(RuntimeError, match="validation"):
                action()
        assert tab.evalValue("[!!window.__submitted, nextClicks]") == [False, 0]
        tab.evalValue("document.querySelector('#checkout-form').setAttribute('novalidate', '')")
        for idx, action in enumerate((
            lambda: tab.callTool("checkout", {"first_name": "blue"}).click("#after").diff(),
            lambda: tab.fill("#fn", "blue").click("#pay-btn").click("#after").diff(),
            lambda: tab.fill("#fn", "blue").press("Enter").click("#after").diff(),
        ), start=1):
            tab.evalValue("window.__submitted = false")
            action()
            assert tab.evalValue("[!!window.__submitted, nextClicks]") == [True, idx]
    finally:
        rt.shutdown()


def test_form_target_url_path_rechecked_after_focus_and_between_writes(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        url = checkout_origin + "/checkout.html"
        tab = rt.cua.createBrowserTab("headless", url)
        for mode in ("change", "focus", "webmcp"):
            tab.evalValue(f"""() => {{
              history.replaceState({{}}, '', '/checkout.html');
              const f = document.querySelector('#checkout-form');
              f.setAttribute('toolname', 'checkout');
              const fn = document.querySelector('#fn');
              fn.value = '';
              fn.removeAttribute('required');
              let zip = document.querySelector('#zip');
              if (!zip) {{
                fn.insertAdjacentHTML('beforebegin', '<input id=zip name=zip>');
                zip = document.querySelector('#zip');
              }}
              zip.value = '';
              window.fnWrites = 0;
              fn.oninput = () => window.fnWrites++;
              fn.onfocus = () => {{ if ({mode!r} === 'focus') history.replaceState({{}}, '', '/address'); }};
              zip.onchange = () => {{ if ({mode!r} !== 'focus') history.replaceState({{}}, '', '/address'); }};
            }}""")
            steps = (
                [{"op": "webmcp", "tool": "checkout", "args": {"zip": "12345", "first_name": "Ada", "__submit": False}}]
                if mode == "webmcp"
                else (
                    [{"op": "fill", "selector": "#fn", "value": "Ada"}]
                    if mode == "focus"
                    else [{"op": "fill", "selector": "#zip", "value": "12345"}, {"op": "fill", "selector": "#fn", "value": "Ada"}]
                )
            )
            payload = {
                "agent": "default",
                "formTarget": {"tabId": None, "origin": checkout_origin, "url": url},
                "steps": steps,
                "skipSnapshot": True,
                "settle": False,
            }
            res = tab.evalValue(f"window.__fmu.executeBatch({json.dumps(payload)})")
            assert any("URL path mismatch" in e for e in res.get("errors", [])), (mode, res)
            assert tab.evalValue("[location.pathname, document.querySelector('#fn').value, fnWrites]") == ["/address", "", 0]
        # Contenteditable beforeinput (insert or delete) moving the URL path must stop before mutating the editor.
        for phase, seed in (("insertText", ""), ("deleteContentBackward", "seed")):
            tab.evalValue(f"""() => {{
              history.replaceState({{}}, '', '/checkout.html');
              let ed = document.querySelector('#ed');
              if (!ed) {{
                document.querySelector('#checkout-form').insertAdjacentHTML('beforeend',
                  '<div id=ed role=textbox contenteditable=true style="width:200px;height:40px"></div>');
                ed = document.querySelector('#ed');
              }}
              ed.textContent = {seed!r};
              window.edWrites = 0;
              ed.oninput = () => window.edWrites++;
              ed.onbeforeinput = ev => {{
                if (ev.inputType === {phase!r} && location.pathname === '/checkout.html') {{
                  history.replaceState({{}}, '', '/address');
                }}
              }};
            }}""")
            payload = {
                "agent": "default",
                "formTarget": {"tabId": None, "origin": checkout_origin, "url": url},
                "steps": [{"op": "fill", "selector": "#ed", "value": "blue"}],
                "skipSnapshot": True,
                "settle": False,
            }
            res = tab.evalValue(f"window.__fmu.executeBatch({json.dumps(payload)})")
            assert any("URL path mismatch" in e for e in res.get("errors", [])), (phase, res)
            assert tab.evalValue("[location.pathname, document.querySelector('#ed').innerText, edWrites]") == ["/address", seed, 0]
    finally:
        rt.shutdown()


def test_plain_submit_checks_blur_disabled_and_trusted_clicks(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          window.nextClicks = window.submitClicks = 0;
          const button = document.querySelector('#pay-btn');
          button.onclick = () => submitClicks++;
          button.insertAdjacentHTML('beforebegin', '<button type=button id=mid>Update</button><input type=checkbox id=box>');
          document.body.insertAdjacentHTML('beforeend', '<button id=after onclick="nextClicks++">Next</button>');
          document.querySelector('#mid').onclick = document.querySelector('#box').onchange =
            () => document.querySelector('#fn').value = '';
        }""")
        plan = tab.prepareAutofill()
        for action in ("value = ''", "disabled = true", "setCustomValidity('invalid')"):
            tab.evalValue(f"() => {{ document.querySelector('#fn').onblur = e => e.target.{action}; }}")
            with pytest.raises(RuntimeError, match="rejected|validation"):
                tab.applyAutofill(plan, {"fn": "Ada"}).click("#pay-btn").click("#after").diff()
            tab.evalValue("document.querySelector('#fn').disabled = false")
        tab.evalValue("""() => {
          const field = document.querySelector('#fn');
          field.onblur = null;
          field.setCustomValidity('');
        }""")
        for target, wait in (("#mid", 0), ("#mid", 100), ("#box", 0)):
            queue = tab.fill("#fn", "Ada").click(target)
            if wait:
                queue.wait(wait)
            with pytest.raises(RuntimeError, match="rejected"):
                queue.click("#pay-btn").click("#after").diff()
        tab.evalValue("document.querySelector('form').setAttribute('toolname','checkout')")
        with pytest.raises(RuntimeError, match="rejected"):
            tab.callTool("checkout", {"first_name": "Ada", "__submit": False}).click("#mid").click("#after").diff()
        for change in ("disabled = true", "outerHTML = '<fieldset disabled><button id=pay-btn>Pay</button></fieldset>'"):
            tab.evalValue("document.querySelector('#pay-btn')." + change)
            with pytest.raises(RuntimeError, match="disabled"):
                tab.fill("#fn", "Ada").click("#pay-btn").click("#after").diff()
        assert tab.evalValue("[!!window.__submitted, submitClicks, nextClicks]") == [False, 0, 0]
    finally:
        rt.shutdown()


def test_autofill_choices_require_exact_checked_state(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          document.querySelector('form').insertAdjacentHTML('beforeend', `
            <input type=checkbox name=ice id=ice checked>
            <input type=radio name=color id=red onchange="this.checked=false">`);
          window.changes = 0;
          document.querySelector('#ice').onchange = () => changes++;
        }""")
        plan = tab.prepareAutofill()
        for checked, changes in ((True, 0), (False, 1), (False, 1), (True, 2)):
            tab.applyAutofill(plan, {"ice": checked}).diff()
            assert tab.evalValue("[document.querySelector('#ice').checked, changes]") == [checked, changes]
        for field, change in (("red", "checked=false"), ("ice", "disabled=true"),
                              ("ice", "onchange=e=>e.target.checked=false"),
                              ("ice", "onchange=()=>document.querySelector('#fn').value=''")):
            tab.evalValue(f"""() => {{
              const el = document.querySelector('#{field}');
              el.checked = el.disabled = false;
              el.{change};
            }}""")
            with pytest.raises(RuntimeError, match="rejected|disabled"):
                tab.applyAutofill(plan, {"fn": "Ada", field: True}).click("#pay-btn").diff()
        assert not tab.evalValue("!!window.__submitted")
    finally:
        rt.shutdown()


def test_matched_rows_keep_their_source_document(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        url = checkout_origin + "/checkout.html"
        tab = rt.cua.createBrowserTab("headless", url)
        plan = tab.prepareAutofill()

        def matches(source):
            field = source["match_form_fields_args"]["fields"][0]
            return [{"uid": field["uid"], "field_id": field["field_id"], "status": "matched",
                     "matched_field_ids": ["contact"], "locator_hints": {"uid": field["uid"]}}]

        values = {"contact": "Ada"}
        old = matches(plan)
        raw = [{**old[0], "field_id": "fn"}]
        exported = rt.cua.buildAutofillSteps(old, values)
        assert exported[0]["formDocument"] == plan["formDocument"]
        tab.goto(url + "?same-form").diff()
        fresh = tab.prepareAutofill()
        for rows in (old, raw):
            with pytest.raises(ValueError, match="document changed"):
                tab.applyAutofill(rows, values).diff()
        with pytest.raises(RuntimeError, match="document changed"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": exported})
        assert tab.evalValue("document.querySelector('#fn').value") == ""
        tab.applyAutofill(matches(fresh), values).diff()
        assert tab.evalValue("document.querySelector('#fn').value") == "Ada"
        other = checkout_origin.replace("127.0.0.1", "localhost")
        tab.goto(other + "/checkout.html").diff()
        tab.evalValue("document.querySelector('#fn').id='city'")
        tab.prepareAutofill(targetOrigin=other)
        with pytest.raises(ValueError, match="document changed"):
            tab.applyAutofill(raw, values).diff()
        tab.applyAutofill([{**raw[0], "field_id": "city"}], {"contact": "Boston"}).diff()
        assert tab.evalValue("document.querySelector('#city').value") == "Boston"
    finally:
        rt.shutdown()


def test_queued_tool_keeps_origin_after_lookup_or_prepare(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        url = checkout_origin + "/checkout.html"
        tab = rt.cua.createBrowserTab("headless", url)
        with pytest.raises(RuntimeError, match="No matching"):
            rt.execute({"url": checkout_origin, "mode": "extension", "prepareAutofill": True})
        with pytest.raises(ValueError, match="mode"):
            rt.execute({"session": tab.tab_id, "mode": "extension", "prepareAutofill": True})
        headless = rt.execute({"url": checkout_origin, "mode": "headless", "prepareAutofill": True})
        assert json.loads(headless)["target_origin"] == checkout_origin
        other = url.replace("127.0.0.1", "localhost")
        for prepare in (False, True):
            tab.goto(url).diff()
            if prepare:
                tab.prepareAutofill(targetOrigin=checkout_origin)
            else:
                assert rt.cua.getTab(url) is tab
            tab.callTool("choose", {"first_name": "blue"})
            rt.execute({"session": tab.tab_id, "mode": "headless", "url": other,
                        "steps": [{"eval": "document.querySelector('form').setAttribute('toolname', 'choose')"}]})
            with pytest.raises(RuntimeError, match="origin mismatch"):
                tab.diff()
            assert tab.evalValue("[document.querySelector('#fn').value, !!window.__submitted]") == ["", False]
    finally:
        rt.shutdown()


def test_live_plan_requires_same_document(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", "about:blank")
        with pytest.raises(ValueError, match="HTTP"):
            tab.prepareAutofill()
        url = checkout_origin + "/checkout.html"
        tab.goto(url).diff()
        plan = tab.prepareAutofill()
        values = {plan["fields"][0]["uid"]: "dummy"}
        steps = rt.cua.buildAutofillSteps(plan, values)
        tab.goto(url + "?replacement").diff()
        with pytest.raises(RuntimeError, match="document changed"):
            tab.applyAutofill(plan, values).click("#pay-btn").diff()
        with pytest.raises(RuntimeError, match="document changed"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": steps})
        assert tab.evalValue("document.querySelector('#fn').value") == ""
        tab.applyAutofill(tab.prepareAutofill(), values).diff()
        assert tab.evalValue("document.querySelector('#fn').value") == "dummy"
    finally:
        rt.shutdown()


def test_rejected_fields_files_and_macros_stop_before_click(checkout_origin: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FMU_MACROS_DIR", str(tmp_path / "macros"))
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", checkout_origin + "/checkout.html")
        tab.evalValue("""() => {
          window.clicks = 0;
          document.querySelector('#pay-btn').onclick = () => clicks++;
          document.querySelector('#fn').onchange = e => e.target.value = '';
          document.querySelector('#st option[value=NY]').disabled = true;
          document.querySelector('form').insertAdjacentHTML('beforeend', '<div id="text">Static</div><input type=file id="file">');
        }""")
        req = {"session": tab.tab_id, "mode": "headless"}
        files = [tmp_path / name for name in ("a.txt", "b.txt")]
        for file in files:
            file.write_text("dummy")
        fill = {"op": "fill", "selector": "#fn", "value": "dummy"}
        for step, error in (
            (fill, "rejected"),
            ({**fill, "selector": "#text"}, "editable"),
            ({"op": "select", "selector": "#st", "value": "NY"}, "disabled"),
            ({"op": "fill", "selector": "#file", "files": list(map(str, files))}, "File operation failed"),
            ({"op": "fill", "selector": "#file", "value": str(files[0])}, "Use an upload step"),
        ):
            with pytest.raises(RuntimeError, match=error):
                rt.execute({**req, "steps": [step, {"click": "#pay-btn"}]})
        with pytest.raises(RuntimeError, match="editable"):
            tab.fill("#text", "dummy").click("#pay-btn").evalValue("document.title")
        for name, child, error in (
            ("missing", {**fill, "selector": "#absent"}, "not found"),
            ("wrongOrigin", {**fill, "targetOrigin": "http://127.0.0.1:1"}, "origin mismatch"),
        ):
            rt.execute({**req, "saveMacro": {"name": name, "domain": checkout_origin, "steps": [child]}})
            with pytest.raises(RuntimeError, match=error):
                rt.execute({**req, "steps": [{"op": "callTool", "name": name}, {"click": "#pay-btn"}]})
        assert tab.evalValue("window.clicks") == 0
        assert tab.evalValue("document.querySelector('#st').value") == ""
    finally:
        rt.shutdown()


def test_form_steps_check_origin_and_stop_before_submit(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", f"{checkout_origin}/checkout.html")
        req = {"session": tab.tab_id, "mode": "headless", "targetOrigin": checkout_origin}
        fill = {"op": "fill", "selector": "#fn", "value": "dummy"}
        submit = {"op": "click", "selector": "#pay-btn"}
        with pytest.raises(RuntimeError, match="origin mismatch"):
            rt.execute({**req, "targetOrigin": "http://127.0.0.1:1", "steps": [fill, submit]})
        assert tab.evalValue("document.querySelector('#fn').value") == ""
        with pytest.raises(RuntimeError, match="not found"):
            rt.execute({"session": tab.tab_id, "mode": "headless", "steps": [{**fill, "selector": "#missing"}, submit]})
        for step in ({"set": {"selector": "#missing", "value": "dummy"}},
                     {"op": "select", "selector": "#st", "value": "missing"}):
            with pytest.raises(RuntimeError, match="not found"):
                rt.execute({**req, "steps": [fill, step, submit]})
        assert tab.evalValue("document.querySelector('#fn').value") == "dummy"
        assert tab.evalValue("!!window.__submitted") is False
    finally:
        rt.shutdown()


def test_queued_fill_and_autofill_keep_original_origin(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        tab = rt.cua.createBrowserTab("headless", f"{checkout_origin}/checkout.html")
        plan = tab.prepareAutofill(targetOrigin=checkout_origin)
        rows = [{"uid": plan["fields"][0]["uid"], "field_id": "fn", "status": "matched"}]
        tab.fill("#fn", "dummy").click("#pay-btn")
        other = checkout_origin.replace("127.0.0.1", "localhost")
        rt.execute({"session": tab.tab_id, "mode": "headless", "url": f"{other}/checkout.html"})
        with pytest.raises(RuntimeError, match="origin mismatch"):
            tab.evalValue("document.querySelector('form').requestSubmit()")
        with pytest.raises(RuntimeError, match="origin mismatch"):
            tab.applyAutofill(rows, {"fn": "dummy"}).click("#pay-btn").diff()
        with pytest.raises(ValueError, match="conflicting"):
            tab.applyAutofill(rows, {"fn": {"value": "dummy", "provenance": {"target_origin": other}}})
        assert tab.evalValue("document.querySelector('#fn').value") == ""
        assert tab.evalValue("!!window.__submitted") is False
    finally:
        rt.shutdown()


def test_runtime_repl_and_headless_live_dom_roundtrip(checkout_origin: str) -> None:
    checkout_url = f"{checkout_origin}/checkout.html"
    rt = FasterMacUseRuntime()
    rt._is_mcp_stdio = False
    try:
        # Turn 1: Fused createBrowserTab + prepareAutofill
        raw_plan = rt.execute(
            {
                "code": (
                    f'const tab = await cua.createBrowserTab("headless", {json.dumps(checkout_url)});\n'
                    f'return await tab.prepareAutofill({{ purpose: "checkout", targetOrigin: {json.dumps(checkout_origin)} }});'
                )
            }
        )
        plan = json.loads(raw_plan)
        assert plan["target_origin"] == checkout_origin
        assert plan["match_form_fields_args"]["target_origin"] == checkout_origin
        assert plan["purpose"] == "checkout"
        fields = plan["fields"]
        assert len(fields) == 3
        fn_field, st_field, otp_field = fields
        assert fn_field["section"] == "shipping"
        assert fn_field["autocomplete"] == "shipping given-name"
        assert st_field["type"] == "select"
        assert plan["otp_handoff"]["detected"] is True
        assert plan["otp_handoff"]["fields"][0]["uid"] == otp_field["uid"]
        assert len(plan["submit_controls"]) == 1
        pay_uid = plan["submit_controls"][0]["uid"]
        assert plan["confirmation_gate"]["must_confirm_before_click"] == [pay_uid]

        # Turn 2: Batch-fill via tab.applyAutofill(...) + otpCode (with realistic transient row from match_form_fields)
        matched_rows = [
            {
                "uid": fn_field["uid"],
                "field_id": "fn",
                "status": "matched",
                "matched_field_ids": ["home_first_name"],
                "locator_hints": {"uid": fn_field["uid"], "type": "text"},
            },
            {
                "uid": st_field["uid"],
                "field_id": "st",
                "status": "matched",
                "matched_field_ids": ["home_state"],
                "locator_hints": {"uid": st_field["uid"], "type": "select", "role": "combobox"},
            },
            {
                "uid": otp_field["uid"],
                "field_id": "otp",
                "label": "Verification Code",
                "status": "transient",
                "locator_hints": {"uid": otp_field["uid"], "autocomplete": "one-time-code", "type": "text"},
            },
        ]
        vals = {"home_first_name": "Ada", "home_state": "CA"}
        diff_out = rt.execute(
            {
                "code": (
                    'const tab = await cua.getTab("t1");\n'
                    f"return await tab.applyAutofill({json.dumps(matched_rows)}, {json.dumps(vals)}, {{ otpCode: '839201', submitUids: [{json.dumps(pay_uid)}] }}).diff();"
                )
            }
        )
        assert "Ada" in diff_out
        assert "CA" in diff_out

        verify_json = rt.execute(
            {
                "code": (
                    'const tab = await cua.getTab("t1");\n'
                    "return JSON.stringify(await tab.eval(() => ({\n"
                    "  fn: document.getElementById('fn').value,\n"
                    "  st: document.getElementById('st').value,\n"
                    "  otp: document.getElementById('otp').value,\n"
                    "  submitted: Boolean(window.__submitted)\n"
                    "})));"
                )
            }
        )
        dom_state = json.loads(verify_json)
        assert dom_state == {
            "fn": "Ada",
            "st": "CA",
            "otp": "839201",
            "submitted": False,
        }

        with pytest.raises(ValueError, match="Requested target_origin does not match the live tab origin"):
            rt.execute(
                {
                    "code": (
                        'const tab = await cua.getTab("t1");\n'
                        'return await tab.prepareAutofill({ targetOrigin: "https://shop.example.test" });'
                    )
                }
            )
    finally:
        rt.shutdown()


def test_cross_repo_contract_with_agent_autofill_broker_when_available() -> None:
    sibling = ROOT.parent / "agent-autofill"
    if sibling.is_dir() and str(sibling) not in sys.path:
        sys.path.insert(0, str(sibling))
    af_service = pytest.importorskip("agent_autofill.service")
    af_storage = pytest.importorskip("agent_autofill.storage")

    broker = af_service.Broker(af_storage.Store(":memory:", key=b"k" * 32))
    broker.create_agent("service:antigravity")
    broker.enable_trusted_local("service:antigravity")
    prov = {
        "source": "chrome-structured-address",
        "source_profile_id": "default",
        "source_guid_hash": "home",
        "group_label": "Home",
        "is_primary": True,
    }
    broker.put_profile("h_email", "contact", "Email address", "ada@example.test", provenance={**prov, "field_type": "email"})
    broker.put_profile("h_street", "address", "Street address", "100 Analytical Way", provenance={**prov, "field_type": "street"})
    broker.put_profile("h_zip", "address", "Postal code", "94041", provenance={**prov, "field_type": "postcode"})

    html = """
    <form>
      <label for="em">Email address *</label><input id="em" name="email" type="email" autocomplete="email" required>
      <label for="st">Shipping Street Address *</label><input id="st" name="street" autocomplete="shipping address-line1" required>
      <label for="zp">Shipping ZIP *</label><input id="zp" name="zip" autocomplete="shipping postal-code" required>
      <label for="otp">Verification Code</label><input id="otp" name="otp" autocomplete="one-time-code" maxlength="6">
      <button type="submit">Place Order</button>
    </form>
    """
    plan = autofill_bridge.prepare_autofill_plan(
        html,
        target_origin="https://merchant.example.test/checkout",
        purpose="checkout",
    )
    matched_rows = broker.match_form_fields(**plan["match_form_fields_args"])
    assert [r["uid"] for r in matched_rows] == ["@u1", "@u2", "@u3", "@u4"]
    assert [r["status"] for r in matched_rows] == ["matched", "matched", "matched", "transient"]

    fids = [r["matched_field_ids"][0] for r in matched_rows if r["status"] == "matched"]
    approved_vals = broker.request_profile_fields(
        "service:antigravity",
        fids,
        target_origin=plan["target_origin"],
        purpose=plan["purpose"],
    )
    steps = autofill_bridge.build_autofill_steps(
        matched_rows,
        approved_vals,
        otp_code={"code": "774109", "source_id": "messages"},
        submit_uids=plan["confirmation_gate"]["must_confirm_before_click"],
    )
    assert steps == [
        {"op": "fill", "uid": f"@u{i}", "value": value, "targetOrigin": plan["target_origin"]}
        for i, value in enumerate(("ada@example.test", "100 Analytical Way", "94041", "774109"), 1)
    ]


def test_handoff_core_router_fallback_for_credential_and_financial_routes() -> None:
    assert not hasattr(autofill_bridge, "_AUTOFILL_CORE_DIRECT_TOOLS")

    ordinary_plan = autofill_bridge.prepare_autofill_plan(
        '<form><label for="s">Street address</label><input id="s" autocomplete="street-address" value="100 Private Ln"></form>',
        target_origin="https://profile.example.test",
    )
    assert "100 Private Ln" not in json.dumps(ordinary_plan)
    assert ordinary_plan["credential_handoff"] == {
        "detected": False,
        "mode": "none",
        "fields": [],
        "recommended_tools": [],
    }
    assert ordinary_plan["financial_handoff"] == {
        "detected": False,
        "fields": [],
        "hosted_iframes": [],
        "recommended_tools": [],
    }
    assert "tool_router" not in ordinary_plan["otp_handoff"]

    login_plan = autofill_bridge.prepare_autofill_plan(
        """
        <form>
          <input id="u" name="username" autocomplete="username" value="ada@example.test" required>
          <input id="p" name="password" type="password" autocomplete="current-password" value="pw-never-echo" required>
          <button type="submit">Sign in</button>
        </form>
        """,
        target_origin="https://login.example.test",
    )
    login_serialized = json.dumps(login_plan)
    assert "ada@example.test" not in login_serialized
    assert "pw-never-echo" not in login_serialized
    assert login_plan["credential_handoff"]["detected"] is True
    assert login_plan["credential_handoff"]["mode"] == "login"
    assert login_plan["credential_handoff"]["recommended_tools"] == [
        "match_credentials",
        "request_credential",
    ]
    assert "tool_router" not in login_plan["credential_handoff"]
    assert "tool_router" not in login_plan["financial_handoff"]
    assert "tool_router" not in login_plan["otp_handoff"]
    assert login_plan["confirmation_gate"]["routine_login_only"] is True

    signup_plan = autofill_bridge.prepare_autofill_plan(
        """
        <form>
          <input id="em" name="email" type="email" autocomplete="email" value="signup-user@example.test" required>
          <input id="np" name="password" type="password" autocomplete="new-password" value="secret-never-echo" required>
          <button type="submit">Create account</button>
        </form>
        """,
        target_origin="https://signup.example.test",
    )
    signup_serialized = json.dumps(signup_plan)
    assert "signup-user@example.test" not in signup_serialized
    assert "secret-never-echo" not in signup_serialized
    cred_handoff = signup_plan["credential_handoff"]
    assert cred_handoff["detected"] is True
    assert cred_handoff["mode"] == "signup_or_change"
    assert cred_handoff["recommended_tools"] == ["generate_and_store_password", "write_records"]
    cred_router = cred_handoff["tool_router"]
    assert set(cred_router) == {"tool", "operations", "list", "describe", "note"}
    assert "call" not in cred_router
    assert cred_router["tool"] == "autofill_tools"
    assert cred_router["operations"] == ["generate_and_store_password"]
    assert cred_router["list"] == {"action": "list"}
    assert cred_router["describe"] == [
        {"action": "describe", "name": "generate_and_store_password"},
    ]
    assert "Core" in cred_router["note"]
    assert "full" in cred_router["note"]
    assert "schema-valid" in cred_router["note"]
    assert "confirmation" in cred_router["note"]
    assert signup_plan["confirmation_gate"]["required"] is True
    assert signup_plan["confirmation_gate"]["routine_login_only"] is False

    card_plan = autofill_bridge.prepare_autofill_plan(
        """
        <form>
          <label for="cn">Card Number</label>
          <input id="cn" name="cardnumber" autocomplete="cc-number" value="4111-1111">
          <label for="cv">CVV</label>
          <input id="cv" name="cvc" autocomplete="cc-csc" value="123">
          <button type="submit">Pay now</button>
        </form>
        """,
        target_origin="https://pay.example.test",
    )
    card_serialized = json.dumps(card_plan)
    assert "4111-1111" not in card_serialized
    assert '"123"' not in card_serialized
    fin_handoff = card_plan["financial_handoff"]
    assert fin_handoff["detected"] is True
    assert fin_handoff["recommended_tools"] == [
        "match_financial_records",
        "request_financial_fields",
    ]
    fin_router = fin_handoff["tool_router"]
    assert set(fin_router) == {"tool", "operations", "list", "describe", "note"}
    assert "call" not in fin_router
    assert fin_router["tool"] == "autofill_tools"
    assert fin_router["operations"] == ["match_financial_records", "request_financial_fields"]
    assert fin_router["list"] == {"action": "list"}
    assert fin_router["describe"] == [
        {"action": "describe", "name": "match_financial_records"},
        {"action": "describe", "name": "request_financial_fields"},
    ]
    assert "Core" in fin_router["note"]
    assert "full" in fin_router["note"]
    assert "schema-valid" in fin_router["note"]
    assert "confirmation" in fin_router["note"]
    assert card_plan["confirmation_gate"]["financial_confirmation_mandatory"] is True
    assert card_plan["confirmation_gate"]["required"] is True

    iframe_plan = autofill_bridge.prepare_autofill_plan(
        '@u1 iframe "Secure card input" origin="https://js.stripe.com"\n@u2 button "Pay"\n',
        target_origin="https://checkout.example.test",
    )
    assert iframe_plan["financial_handoff"]["detected"] is True
    assert iframe_plan["financial_handoff"]["recommended_tools"] == [
        "match_financial_records",
        "request_financial_fields",
    ]
    assert iframe_plan["financial_handoff"]["tool_router"] == fin_router

    otp_plan = autofill_bridge.prepare_autofill_plan(
        '<form><input id="otp" autocomplete="one-time-code" maxlength="6" inputmode="numeric" value="998877"></form>',
        target_origin="https://auth.example.test",
    )
    assert "998877" not in json.dumps(otp_plan)
    assert otp_plan["otp_handoff"]["recommended_tools"] == [
        "request_messages_auth_code",
        "request_auth_code_for_recipient",
    ]
    assert "tool_router" not in otp_plan["otp_handoff"]
    assert "tool_router" not in otp_plan["credential_handoff"]
    assert "tool_router" not in otp_plan["financial_handoff"]


def test_setup_installed_autofill_templates_cover_core_router_and_full_clients(
    tmp_path: Path,
) -> None:
    home_clients = tmp_path / "clients"
    rc = setup_cmd.run_setup(
        ["--antigravity", "--claude", "--codex", "--cursor", "--with-autofill", "--home", str(home_clients)],
        which_fn=lambda cmd: "/usr/bin/uvx" if cmd == "uvx" else None,
    )
    assert rc == 0

    home_shared = tmp_path / "shared"
    rc_shared = setup_cmd.run_setup(
        ["--skill-only", "--with-autofill", "--home", str(home_shared)],
        which_fn=lambda cmd: "/usr/bin/uvx" if cmd == "uvx" else None,
    )
    assert rc_shared == 0

    rule_path = home_clients / ".gemini" / "config" / "plugins" / "agent-autofill" / "rules" / "AGENTS.md"
    skill_paths = [
        home_clients / ".gemini" / "config" / "plugins" / "agent-autofill" / "skills" / "agent-autofill" / "SKILL.md",
        home_clients / ".claude" / "skills" / "agent-autofill" / "SKILL.md",
        home_clients / ".codex" / "skills" / "agent-autofill" / "SKILL.md",
        home_clients / ".cursor" / "skills" / "agent-autofill" / "SKILL.md",
        home_shared / ".agents" / "skills" / "agent-autofill" / "SKILL.md",
    ]
    rule_text = rule_path.read_text(encoding="utf-8")
    assert rule_text == setup_cmd.AUTOFILL_ANTIGRAVITY_RULE
    for sp in skill_paths:
        assert sp.read_text(encoding="utf-8") == setup_cmd.AUTOFILL_FORM_MEMORY_SKILL

    required_ops = (
        "match_form_fields",
        "request_profile_fields",
        "request_credential",
        "match_financial_records",
        "request_financial_fields",
        "request_messages_auth_code",
        "request_auth_code_for_recipient",
        "write_records",
        "record_form_mapping_feedback",
        "generate_and_store_password",
        "autofill_tools",
    )
    for text in (rule_text, skill_paths[0].read_text(encoding="utf-8")):
        for op in required_ops:
            assert op in text
        assert '{"action":"list"}' in text
        assert '{"action":"describe","name":"<operation>"}' in text
        assert '{"action":"call","name":"<operation>","arguments":{...}}' in text
        assert "schema-valid, approved, scoped arguments" in text
        assert "--profile full" in text
        assert "confirmation" in text

    # Existing user-edited rule/skill files remain preserved on repeat setup runs.
    rule_path.write_text("# Custom rule\n", encoding="utf-8")
    skill_paths[0].write_text("# Custom skill\n", encoding="utf-8")
    assert (
        setup_cmd.run_setup(
            ["--antigravity", "--with-autofill", "--home", str(home_clients)],
            which_fn=lambda cmd: "/usr/bin/uvx" if cmd == "uvx" else None,
        )
        == 0
    )
    assert rule_path.read_text(encoding="utf-8") == "# Custom rule\n"
    assert skill_paths[0].read_text(encoding="utf-8") == "# Custom skill\n"


def test_cross_repo_core_contract_matches_agent_autofill_catalog_when_available() -> None:
    sibling = ROOT.parent / "agent-autofill"
    if sibling.is_dir() and str(sibling) not in sys.path:
        sys.path.insert(0, str(sibling))
    af_catalog = pytest.importorskip("agent_autofill.catalog")
    af_server = pytest.importorskip("agent_autofill.server")
    af_service = pytest.importorskip("agent_autofill.service")
    af_storage = pytest.importorskip("agent_autofill.storage")

    core_tools = af_catalog.core_tools()
    assert {t["name"]: t for t in af_catalog.TOOLS} == af_catalog.TOOLS_BY_NAME
    assert len({t["name"] for t in core_tools}) == len(core_tools)
    assert af_catalog.ROUTER == autofill_bridge._AUTOFILL_TOOLS_ROUTER == "autofill_tools"

    core_direct_names = {t["name"] for t in core_tools} - {af_catalog.ROUTER}
    assert {"match_form_fields"} <= core_direct_names <= set(af_catalog.TOOLS_BY_NAME)
    router_spec = next(t for t in core_tools if t["name"] == af_catalog.ROUTER)
    router_props = set(router_spec["inputSchema"]["properties"])
    router_actions = set(router_spec["inputSchema"]["properties"]["action"]["enum"])
    assert router_actions == {"list", "describe", "call"}

    plans = [
        autofill_bridge.prepare_autofill_plan(
            '<form><input name="u" autocomplete="username"><input type="password" autocomplete="current-password"></form>',
            target_origin="https://login.example.test",
        ),
        autofill_bridge.prepare_autofill_plan(
            '<form><input type="email" autocomplete="email"><input type="password" autocomplete="new-password"></form>',
            target_origin="https://signup.example.test",
        ),
        autofill_bridge.prepare_autofill_plan(
            '<form><input name="cc" autocomplete="cc-number"><input name="otp" autocomplete="one-time-code"></form>',
            target_origin="https://checkout.example.test",
        ),
    ]
    for plan in plans:
        for key in ("otp_handoff", "credential_handoff", "financial_handoff"):
            handoff = plan[key]
            rec = handoff["recommended_tools"]
            assert all(op in af_catalog.TOOLS_BY_NAME for op in rec)
            expected_routed = [op for op in rec if op not in core_direct_names]
            if expected_routed:
                router = handoff["tool_router"]
                assert "call" not in router
                assert router["tool"] == af_catalog.ROUTER
                assert router["operations"] == expected_routed
                assert all(op in af_catalog.TOOLS_BY_NAME and op not in core_direct_names for op in router["operations"])
                assert router["list"] == {"action": "list"}
                assert set(router["list"]) <= router_props
                assert router["describe"] == [{"action": "describe", "name": op} for op in expected_routed]
                for desc_req in router["describe"]:
                    assert set(desc_req) == {"action", "name"}
                    assert set(desc_req) <= router_props
                    assert desc_req["name"] in af_catalog.TOOLS_BY_NAME
            else:
                assert "tool_router" not in handoff

    # Every agent-autofill MCP operation named in generated templates must exist in Core/full catalog.
    op_re = re.compile(
        r"\b(?:autofill_tools|(?:list|match|request|write|update|record|generate|get|search)_[a-z_]+)\b"
    )
    valid_names = set(af_catalog.TOOLS_BY_NAME) | {af_catalog.ROUTER}
    plan_field_keys = {"match_form_fields_args"}
    for template in (setup_cmd.AUTOFILL_ANTIGRAVITY_RULE, setup_cmd.AUTOFILL_FORM_MEMORY_SKILL):
        found = set(op_re.findall(template)) - plan_field_keys
        assert found
        assert found <= valid_names

    # Isolated in-memory Broker checks: grants and confirmation requirements remain strictly enforced.
    broker = af_service.Broker(af_storage.Store(":memory:", key=b"f" * 32))
    untrusted_token = broker.create_agent("remote:untrusted")
    trusted_token = broker.create_agent("service:antigravity")
    broker.enable_trusted_local("service:antigravity")

    # Missing authentication / missing grant / missing confirmation are all rejected without side effects.
    with pytest.raises(af_service.BrokerError):
        af_server._call(broker, "match_financial_records", {"card_suffix": "4242"})
    with pytest.raises(af_service.BrokerError):
        af_server._call(
            broker,
            "generate_and_store_password",
            {
                "agent_id": "remote:untrusted",
                "agent_token": untrusted_token,
                "origin": "https://signup.example.test",
                "username": "ada@example.test",
                "confirmed": True,
            },
        )
    with pytest.raises(af_service.BrokerError):
        af_server._call(
            broker,
            "generate_and_store_password",
            {"agent_id": "service:antigravity", "agent_token": trusted_token},
        )
    with pytest.raises(af_service.BrokerError):
        af_server._call(
            broker,
            "generate_and_store_password",
            {
                "agent_id": "service:antigravity",
                "agent_token": trusted_token,
                "origin": "https://signup.example.test",
                "username": "ada@example.test",
                "confirmed": False,
            },
        )
    with pytest.raises(af_service.BrokerError):
        af_server._call(
            broker,
            "write_records",
            {
                "agent_id": "service:antigravity",
                "agent_token": trusted_token,
                "target_origin": "https://signup.example.test",
                "purpose": "signup",
                "confirmed": False,
                "entries": [],
            },
        )
    assert broker.list_credentials() == []
    assert broker.list_profile_fields() == []

    # Scoped metadata lookup with explicit filter works cleanly without returning secret card numbers.
    matched_fin = af_server._call(
        broker,
        "match_financial_records",
        {"agent_id": "service:antigravity", "agent_token": trusted_token, "card_suffix": "4242"},
    )
    assert matched_fin == []



def test_handle_targets_keep_capabilities_and_values_out_of_steps():
    plan = autofill_bridge.prepare_autofill_plan("""
        <input name="email" autocomplete="username"><input type="password">
        <input autocomplete="one-time-code"><input name="card_number" autocomplete="cc-number">
        <button type="submit">Pay</button>""", target_origin="https://shop.test")
    ref = {"handle": "afh_v1_" + "a" * 64, "fields": ["username", "password"], "expires_in": 60}
    assert autofill_bridge.build_autofill_steps(plan, ref) == [
        {"op": "autofill", "uid": "@u1", "field": "username"},
        {"op": "autofill", "uid": "@u2", "field": "password"},
    ]
    otp = {**ref, "fields": ["code"]}
    assert autofill_bridge.build_autofill_steps(plan, otp_code=otp) == [
        {"op": "autofill", "uid": "@u3", "field": "code"}
    ]
    assert autofill_bridge.build_autofill_steps(plan, {**ref, "fields": ["card_number"]}) == [
        {"op": "autofill", "uid": "@u4", "field": "card_number"}
    ]
    assert plan["confirmation_gate"]["financial_confirmation_mandatory"]
    with pytest.raises(ValueError):
        autofill_bridge.build_autofill_steps(plan, otp_code=otp, otp_uid=plan["submit_controls"][0]["uid"])
    with pytest.raises(ValueError):
        autofill_bridge.build_autofill_steps(plan, {"@u2": ref})
    with pytest.raises(ValueError):
        autofill_bridge.build_autofill_steps(plan, ref, otp_code=otp)
    with pytest.raises(ValueError):
        autofill_bridge.build_autofill_steps(plan, ref, submit_uids=["@u2"])
    with pytest.raises(ValueError):
        autofill_bridge.build_autofill_steps([*plan["fields"], {"type": "password", "uid": "@u5"}], ref)


def test_form_fingerprint_cache_hit_invalidation_and_value_isolation(checkout_origin: str) -> None:
    rt = FasterMacUseRuntime()
    try:
        url = checkout_origin + "/checkout.html"
        tab = rt.cua.createBrowserTab("headless", url)
        page = rt.browser._tabs[tab.tab_id]._raw_page
        # Instrument document.querySelectorAll directly on the page so evalValue's
        # own executeBatch scaffolding does not pollute prepareAutofill's scan count.
        rt.browser._run_sync(lambda: page.evaluate("""() => {
          window.__qsaCount = 0;
          const orig = Document.prototype.querySelectorAll;
          Document.prototype.querySelectorAll = function(...args) {
            window.__qsaCount++;
            return orig.apply(this, args);
          };
        }"""))
        def qsa_count() -> int:
            return rt.browser._run_sync(lambda: page.evaluate("window.__qsaCount"))

        def reset_qsa() -> None:
            rt.browser._run_sync(lambda: page.evaluate("window.__qsaCount = 0"))

        cold = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        cold_qsa = qsa_count()
        assert cold["cacheHit"] is False and cold["structureUnchanged"] is False
        assert isinstance(cold["formFingerprint"], str) and len(cold["formFingerprint"]) == 16
        assert cold_qsa > 0

        # Repeat prepareAutofill without form mutations must hit cache with 0 DOM scans.
        reset_qsa()
        warm = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert qsa_count() == 0
        assert warm["cacheHit"] is True and warm["structureUnchanged"] is True
        for key in ("formFingerprint", "formDocument", "documentToken", "formFields", "fields"):
            assert warm[key] == cold[key]

        # Unrelated DOM mutation outside forms/labels keeps cache valid (0 DOM scans).
        rt.browser._run_sync(lambda: page.evaluate("""() => {
          const d = document.createElement('div');
          d.textContent = 'Live banner update';
          document.body.appendChild(d);
          window.__qsaCount = 0;
        }"""))
        still_warm = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert qsa_count() == 0
        assert still_warm["cacheHit"] is True and still_warm["formFingerprint"] == cold["formFingerprint"]

        # Typing secret values into inputs / wrapped controls / contenteditable must NOT leak into fingerprint.
        secret = "TOP_SECRET_VALUE_987654321"
        rt.browser._run_sync(lambda: page.evaluate(f"""() => {{
          document.querySelector('#fn').value = {json.dumps(secret)};
          document.querySelector('#fn').setAttribute('value', {json.dumps(secret)});
          window.__qsaCount = 0;
        }}"""))
        after_type = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert qsa_count() == 0
        assert after_type["cacheHit"] is True
        assert after_type["formFingerprint"] == cold["formFingerprint"]
        assert secret not in json.dumps(after_type)
        assert after_type["fields"][0].get("value_state") == "page_default"

        # Force a fresh scan while secret value is populated: fingerprint must remain identical to empty form!
        rt.browser._run_sync(lambda: page.evaluate("window.dispatchEvent(new Event('resize')); window.__qsaCount = 0;"))
        rescanned_with_value = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert rescanned_with_value["cacheHit"] is False
        assert qsa_count() > 0
        assert rescanned_with_value["formFingerprint"] == cold["formFingerprint"]
        assert secret not in json.dumps(rescanned_with_value)

        # Attribute mutation (name/required/visibility) invalidates cache and changes formFingerprint.
        tab.evalValue("document.querySelector('#fn').required = !document.querySelector('#fn').required")
        mut_attr = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert mut_attr["cacheHit"] is False and mut_attr["structureUnchanged"] is False
        assert mut_attr["formFingerprint"] != cold["formFingerprint"]

        # Label text mutation invalidates cache and changes formFingerprint.
        tab.evalValue("document.querySelector('label[for=\"fn\"]').textContent = 'Given Name'")
        mut_label = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert mut_label["cacheHit"] is False and mut_label["structureUnchanged"] is False
        assert mut_label["formFingerprint"] != mut_attr["formFingerprint"]

        # Multi-step wizard mutation (adding a field + input[type=submit] caption) invalidates cache.
        tab.evalValue("""() => {
          const f = document.querySelector('form');
          const wrap = document.createElement('div');
          wrap.innerHTML = '<label for="step2_zip">Postal Code</label><input id="step2_zip" name="postal_code">'
            + '<input type="submit" value="Continue Step 2">'
            + '<div contenteditable="true" aria-label="Notes">Editable secret note</div>';
          f.appendChild(wrap);
        }""")
        step2 = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert step2["cacheHit"] is False and step2["structureUnchanged"] is False
        assert step2["formFingerprint"] != mut_label["formFingerprint"]
        assert any(c["label"] == "Continue Step 2" for c in step2["submit_controls"])
        assert "Editable secret note" not in json.dumps(step2)

        # Typing into contenteditable does NOT change fingerprint even after rescan.
        tab.evalValue("""() => {
          document.querySelector('[contenteditable]').textContent = 'ANOTHER_SECRET_NOTE';
          window.dispatchEvent(new Event('resize'));
        }""")
        step2_rescan = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert step2_rescan["cacheHit"] is False
        assert step2_rescan["formFingerprint"] == step2["formFingerprint"]
        assert "ANOTHER_SECRET_NOTE" not in json.dumps(step2_rescan)

        # Same-task synchronous mutation (via takeRecords) invalidates cache immediately.
        sync_hit = tab.evalValue("""() => {
          window.__fmu.prepareAutofill({selector: ""});
          const inp = document.createElement("input");
          inp.name = "sync_added";
          document.querySelector("form").appendChild(inp);
          return window.__fmu.prepareAutofill({selector: ""}).cacheHit;
        }""")
        assert sync_hit is False

        # SPA history.pushState invalidates cache and rotates documentToken so stale plans fail fast.
        pre_spa = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        tab.evalValue("history.pushState({}, '', '/checkout.html?wizard=2')")
        with pytest.raises(RuntimeError, match="document changed"):
            tab.applyAutofill(pre_spa, {pre_spa["fields"][0]["uid"]: "Ada"}).diff()
        post_spa = tab.prepareAutofill("checkout", targetOrigin=checkout_origin)
        assert post_spa["cacheHit"] is False and post_spa["structureUnchanged"] is False
        assert post_spa["documentToken"] != pre_spa["documentToken"]

        # Cross-origin navigation to identical HTML yields a DIFFERENT formFingerprint (origin is hashed).
        other_origin = checkout_origin.replace("127.0.0.1", "localhost")
        tab.goto(other_origin + "/checkout.html").diff()
        other_plan = tab.prepareAutofill("checkout", targetOrigin=other_origin)
        assert other_plan["cacheHit"] is False and other_plan["structureUnchanged"] is False
        assert other_plan["formFingerprint"] != cold["formFingerprint"]
        with pytest.raises(ValueError, match="target origins"):
            tab.applyAutofill(cold, {cold["fields"][0]["uid"]: "Ada"}, targetOrigin=other_origin).diff()
        with pytest.raises(ValueError, match="target origins"):
            tab.applyAutofill(cold, {cold["fields"][0]["uid"]: "Ada"}).diff()
    finally:
        rt.shutdown()
