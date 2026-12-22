# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Offline mocked tests for Item 209 permission onboarding (FMU-T1..FMU-T7) and /setup workbench."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

import pytest

from fmu import __version__, mac_engine, onboarding, permissions, setup_web

ROOT = Path(__file__).resolve().parents[1]


def _mock_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    *,
    menubar_status: str = '# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted=false screenCapture=false pid=4242',
    ax_req_result: tuple[str, str] = ("requested", ""),
    cap_req_result: tuple[str, str] = ("requested", ""),
    bridge_status: dict | None = None,
    menubar_side_effect=None,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FMU_CALLER_HOST", raising=False)
    monkeypatch.delenv("FMU_AX_PARENT_HOST", raising=False)
    status = bridge_status or {"connected": False, "runtimeVersion": __version__}
    menubar_kwargs = (
        {"side_effect": menubar_side_effect}
        if menubar_side_effect is not None
        else {"return_value": menubar_status}
    )
    with (
        patch.object(onboarding, "_bridge", return_value=status) as bridge_mock,
        patch("fmu.mac_engine.get_menubar_status", **menubar_kwargs) as menubar_mock,
        patch("fmu.mac_engine.request_accessibility_permission", return_value=ax_req_result) as ax_req_mock,
        patch("fmu.mac_engine.request_screen_capture_permission", return_value=cap_req_result) as cap_req_mock,
        patch("fmu.permissions._read_process_ancestry", return_value=[]),
        patch("playwright.sync_api.sync_playwright") as pw_mock,
        patch.object(subprocess, "run") as subproc_mock,
    ):
        pw_mock.return_value.__enter__.return_value.chromium.launch.return_value.version = "test-chromium"
        rc = onboarding.run_onboarding("doctor", argv, Path("fmu"))
    return rc, {
        "bridge": bridge_mock,
        "menubar": menubar_mock,
        "ax_req": ax_req_mock,
        "cap_req": cap_req_mock,
        "playwright": pw_mock,
        "subprocess": subproc_mock,
    }


# ---------------------------------------------------------------------------
# FMU-T1: No-prompt detection invariant & task isolation
# ---------------------------------------------------------------------------


def test_fmu_t1_task_web_never_starts_fmu_ax_or_prompts(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, mocks = _mock_doctor(tmp_path, monkeypatch, ["--task", "web", "--json"])
    assert rc == 0
    mocks["menubar"].assert_not_called()
    mocks["ax_req"].assert_not_called()
    mocks["cap_req"].assert_not_called()
    mocks["subprocess"].assert_not_called()
    mocks["playwright"].assert_called_once()
    data = json.loads(capsys.readouterr().out)
    assert data["task"] == "web"
    assert data["permissions"]["accessibility"]["state"] == "not_needed"
    assert data["permissions"]["screen_capture"]["state"] == "not_needed"
    assert data["permissions"]["apple_events"]["state"] == "not_needed"
    assert "Swift AX" not in data["checks"]
    assert data["checks"]["Headless Chromium"]["ok"] is True


def test_fmu_t1_task_chrome_never_starts_fmu_ax_or_playwright(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, mocks = _mock_doctor(
        tmp_path,
        monkeypatch,
        ["--task", "chrome", "--json"],
        bridge_status={
            "connected": True,
            "runtimeVersion": __version__,
            "wsUrl": "ws://127.0.0.1:19222/ext",
            "clients": [{"isDefault": True, "profileLabel": "Work", "version": __version__}],
        },
    )
    assert rc == 0
    mocks["menubar"].assert_not_called()
    mocks["playwright"].assert_not_called()
    mocks["ax_req"].assert_not_called()
    mocks["cap_req"].assert_not_called()
    mocks["subprocess"].assert_not_called()
    data = json.loads(capsys.readouterr().out)
    assert data["permissions"]["chrome_mv3"]["state"] == "ready"
    assert data["permissions"]["accessibility"]["state"] == "not_needed"


def test_fmu_t1_task_native_and_capture_never_launch_playwright_or_prompt(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "platform", "darwin")
    for task_name in ("native", "capture"):
        rc, mocks = _mock_doctor(tmp_path, monkeypatch, ["--task", task_name, "--json"])
        assert rc == 1
        mocks["playwright"].assert_not_called()
        mocks["bridge"].assert_not_called()
        mocks["ax_req"].assert_not_called()
        mocks["cap_req"].assert_not_called()
        mocks["subprocess"].assert_not_called()
        data = json.loads(capsys.readouterr().out)
        assert data["task"] == task_name
        assert data["permissions"]["headless_chromium"]["state"] == "not_needed"
        assert data["permissions"]["apple_events"]["state"] == "not_needed"


# ---------------------------------------------------------------------------
# FMU-T2: Explicit single-shot request separation & _allow_capture_prompt guard
# ---------------------------------------------------------------------------


def test_fmu_t2_fix_only_ax_vs_capture_strict_separation(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")

    rc_ax, mocks_ax = _mock_doctor(
        tmp_path, monkeypatch, ["--task", "all", "--fix", "--only", "ax", "--json"]
    )
    assert rc_ax == 1
    mocks_ax["ax_req"].assert_called_once_with()
    mocks_ax["cap_req"].assert_not_called()
    mocks_ax["subprocess"].assert_not_called()
    data_ax = json.loads(capsys.readouterr().out)
    assert data_ax["permissions"]["accessibility"]["state"] == "requested_pending"
    assert data_ax["permissions"]["screen_capture"]["state"] == "needs_action"

    rc_cap, mocks_cap = _mock_doctor(
        tmp_path, monkeypatch, ["--task", "capture", "--fix", "--only", "capture", "--json"]
    )
    assert rc_cap == 1
    mocks_cap["cap_req"].assert_called_once_with()
    mocks_cap["ax_req"].assert_not_called()
    mocks_cap["subprocess"].assert_not_called()
    data_cap = json.loads(capsys.readouterr().out)
    assert data_cap["permissions"]["screen_capture"]["state"] == "requested_pending"


def test_fmu_t2_execute_strips_request_screen_capture_without_explicit_guard():
    received: list[dict] = []
    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        sock_path = str(Path(td) / "ax.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(4)

        def _serve() -> None:
            for _ in range(2):
                conn, _ = srv.accept()
                with conn:
                    raw = conn.recv(4096).decode("utf-8").strip()
                    payload = json.loads(raw)
                    received.append(payload)
                    if payload.get("requestScreenCapture"):
                        conn.sendall(b"# fmu-ax screenCapture granted=false requested=true\n")
                    else:
                        conn.sendall(b"Error: missing `app` parameter\n")

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        try:
            eng = mac_engine.MacNativeEngine(socket_path=sock_path)
            with patch.object(eng, "ensure_daemon", return_value=False):
                # Without _allow_capture_prompt=True -> stripped
                out1 = eng.execute({"requestScreenCapture": True})
                assert "missing `app`" in out1
                assert "requestScreenCapture" not in received[0]

                # With _allow_capture_prompt=True -> allowed
                out2 = eng.execute({"requestScreenCapture": True}, _allow_capture_prompt=True)
                assert out2 == "# fmu-ax screenCapture granted=false requested=true"
                assert received[1].get("requestScreenCapture") is True
        finally:
            t.join(timeout=2)
            srv.close()


@pytest.mark.parametrize(
    ("raw_resp", "expected"),
    [
        ("# fmu-ax screenCapture granted=true requested=false", ("granted", "")),
        ("# fmu-ax screenCapture granted=false requested=true", ("requested", "")),
        ("# fmu-ax screenCapture granted=false requested=false", ("denied", "")),
        ("Error: missing `app` parameter", ("unsupported_helper", "Error: missing `app` parameter")),
    ],
)
def test_fmu_t2_request_screen_capture_helper_parsing(raw_resp, expected):
    with patch.object(mac_engine.MacNativeEngine, "execute", return_value=raw_resp) as exec_mock:
        res = mac_engine.request_screen_capture_permission()
    assert res == expected
    exec_mock.assert_called_once_with(
        {"requestScreenCapture": True}, _allow_capture_prompt=True
    )


# ---------------------------------------------------------------------------
# FMU-T3: Strict unquoted statusLine() parsing + missing screenCapture => unknown
# ---------------------------------------------------------------------------


def test_fmu_t3_strict_status_line_anti_injection_and_unknown_semantics(
    capsys, tmp_path, monkeypatch
):
    # Quoted spoofed values inside title/target must be ignored
    spoof_false = (
        '# fmu-menubar state="working" title="axTrusted=true screenCapture=true" '
        'target="screenCapture=true" stopped=false axTrusted=false screenCapture=false pid=77'
    )
    assert mac_engine.parse_menubar_ax_trusted(spoof_false) is False
    assert mac_engine.parse_menubar_screen_capture(spoof_false) is False
    assert mac_engine.parse_menubar_pid(spoof_false) == 77

    spoof_true = (
        '# fmu-menubar state="working" title="axTrusted=false screenCapture=false" '
        'stopped=false axTrusted=true screenCapture=true'
    )
    assert mac_engine.parse_menubar_ax_trusted(spoof_true) is True
    assert mac_engine.parse_menubar_screen_capture(spoof_true) is True

    # Missing or malformed screenCapture => None => state="unknown" (NEVER "denied")
    for malformed in (
        '# fmu-menubar state="idle" title="screenCapture=true" stopped=false axTrusted=true',
        '# fmu-menubar state="idle" stopped=false axTrusted=true screenCapture="true"',
        '# fmu-menubar state="idle" stopped=false axTrusted=true screenCapture=maybe',
        '# fmu-menubar state="idle" stopped=false axTrusted=true\nscreenCapture=true',
    ):
        assert mac_engine.parse_menubar_screen_capture(malformed) is None

    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _ = _mock_doctor(
        tmp_path,
        monkeypatch,
        ["--task", "capture", "--json"],
        menubar_status='# fmu-menubar state="idle" title="screenCapture=true" stopped=false axTrusted=true',
    )
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data["permissions"]["screen_capture"]["state"] == "unknown"
    assert data["permissions"]["screen_capture"]["state"] != "denied"


# ---------------------------------------------------------------------------
# FMU-T4: Screen Recording denial, Item 179 fallback, and unified host copy
# ---------------------------------------------------------------------------


def test_fmu_t4_swift_screen_recording_copy_unified_and_exposes_preflight():
    swift_src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")

    # statusLine() exposes no-prompt screenCapture= via CGPreflightScreenCaptureAccess()
    status_idx = swift_src.index("func statusLine() -> String")
    status_end = swift_src.index("private func refreshUIAsync", status_idx)
    status_body = swift_src[status_idx:status_end]
    assert 'screenCapture=\\(CGPreflightScreenCaptureAccess() ? "true" : "false")' in status_body

    # Old contradictory Live View copy is gone
    assert "Grant Screen Recording permission to fmu-ax" not in swift_src

    # Both axTextFallback and Live View empty state share b4a4bc0-aligned host attribution copy
    fb_idx = swift_src.index("func axTextFallback(")
    fb_end = swift_src.index("func performWindowOCRDetailed(", fb_idx)
    fb_body = swift_src[fb_idx:fb_end]
    assert "@ax-text" in fb_body
    assert "AX fallback (partial)" in fb_body
    assert "verify the app macOS identifies and allow it only if trusted" in fb_body
    assert "fmu --reset" in fb_body

    lv_idx = swift_src.index('if surface == "app" && !CGPreflightScreenCaptureAccess()')
    lv_body = swift_src[lv_idx : lv_idx + 400]
    assert "verify the app macOS identifies and allow it only if trusted" in lv_body
    assert "fmu --reset" in lv_body


# ---------------------------------------------------------------------------
# FMU-T5: host_mismatch and restart_required states
# ---------------------------------------------------------------------------


def test_fmu_t5_host_mismatch_detects_caller_vs_fmu_ax_parent(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FMU_CALLER_HOST", "Cursor")
    monkeypatch.setenv("FMU_AX_PARENT_HOST", "Terminal")

    with (
        patch(
            "fmu.mac_engine.get_menubar_status",
            return_value='# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted=false screenCapture=false pid=888',
        ),
        patch("fmu.mac_engine.request_accessibility_permission") as req_ax,
        patch("fmu.mac_engine.request_screen_capture_permission") as req_cap,
    ):
        rc_native = onboarding.run_onboarding("doctor", ["--task", "native", "--json"], Path("fmu"))
        out_native = json.loads(capsys.readouterr().out)
        rc_cap = onboarding.run_onboarding("doctor", ["--task", "capture", "--json"], Path("fmu"))
        out_cap = json.loads(capsys.readouterr().out)

    assert rc_native == 1 and rc_cap == 1
    req_ax.assert_not_called()
    req_cap.assert_not_called()

    assert out_native["caller_host"] == "Cursor"
    assert out_native["fmu_ax_parent"] == "Terminal"
    ax_perm = out_native["permissions"]["accessibility"]
    assert ax_perm["state"] == "host_mismatch"
    assert "Cursor" in ax_perm["detail"] and "Terminal" in ax_perm["detail"]
    assert "only if trusted" in ax_perm["detail"]

    cap_perm = out_cap["permissions"]["screen_capture"]
    assert cap_perm["state"] == "host_mismatch"
    assert "Cursor" in cap_perm["detail"] and "Terminal" in cap_perm["detail"]


def test_fmu_t5_detect_fmu_ax_parent_via_ancestry_probe():
    parent = permissions.detect_fmu_ax_parent(
        500,
        env={},
        ancestry_fn=lambda pid: ["fmu-ax", "launchctl", "zsh", "Terminal"],
    )
    assert parent == "Terminal"
    assert permissions.hosts_mismatch("Cursor", parent) is True
    assert permissions.hosts_mismatch("Terminal", parent) is False


def test_fmu_t5_capture_wait_timeout_yields_restart_required(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FMU_CALLER_HOST", raising=False)
    monkeypatch.delenv("FMU_AX_PARENT_HOST", raising=False)

    now = [0.0]

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(dt: float) -> None:
        now[0] += dt

    with (
        patch(
            "fmu.mac_engine.get_menubar_status",
            return_value='# fmu-menubar state="idle" stopped=false axTrusted=true screenCapture=false',
        ),
        patch(
            "fmu.mac_engine.request_screen_capture_permission",
            return_value=("requested", ""),
        ),
    ):
        report, ok = onboarding.collect_doctor_report(
            Path("fmu"),
            task="capture",
            fix=True,
            only="capture",
            wait=True,
            home=tmp_path,
            clock=fake_clock,
            sleep_fn=fake_sleep,
        )
    assert ok is False
    cap_perm = report["permissions"]["screen_capture"]
    assert cap_perm["state"] == "restart_required"
    assert "fmu --reset" in cap_perm["detail"]
    assert "restart" in cap_perm["detail"].lower()
    assert "macOS 15+" in cap_perm["detail"]
    assert report["refresh"]["probes"] <= 15
    assert report["refresh"]["elapsed_s"] <= 30.0


# ---------------------------------------------------------------------------
# FMU-T6: Bounded Refresh convergence with mock step clock
# ---------------------------------------------------------------------------


def test_fmu_t6_bounded_refresh_succeeds_on_third_probe_and_bounds_timeout():
    now = [0.0]
    calls = [0]

    def clock() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def probe_third_ok() -> bool:
        calls[0] += 1
        return calls[0] >= 3

    res_ok = permissions.bounded_refresh(probe_third_ok, clock=clock, sleep_fn=sleep)
    assert res_ok.ready is True
    assert res_ok.probes == 3
    assert res_ok.timed_out is False
    assert res_ok.elapsed_s <= 30.0

    # Persistent false stops at <=30s and <=15 probes
    now2 = [0.0]
    res_timeout = permissions.bounded_refresh(
        lambda: False,
        clock=lambda: now2[0],
        sleep_fn=lambda dt: now2.__setitem__(0, now2[0] + dt),
    )
    assert res_timeout.ready is False
    assert res_timeout.timed_out is True
    assert res_timeout.probes <= 15
    assert res_timeout.elapsed_s <= 30.0

    # Interactive TTY skip exits cleanly after 1 probe
    res_skip = permissions.bounded_refresh(
        lambda: False,
        clock=lambda: 0.0,
        interactive_tty=True,
        key_reader=lambda _wait: "s",
    )
    assert res_skip.ready is False
    assert res_skip.timed_out is False
    assert res_skip.user_action == "skip"
    assert res_skip.probes == 1


def test_fmu_t6_doctor_wait_exits_zero_when_third_probe_turns_trusted(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FMU_CALLER_HOST", raising=False)
    monkeypatch.delenv("FMU_AX_PARENT_HOST", raising=False)
    now = [0.0]
    statuses = iter(
        [
            '# fmu-menubar state="idle" stopped=false axTrusted=false',  # initial doctor check
            '# fmu-menubar state="idle" stopped=false axTrusted=false',  # probe 1
            '# fmu-menubar state="idle" stopped=false axTrusted=false',  # probe 2
            '# fmu-menubar state="idle" stopped=false axTrusted=true',   # probe 3 -> ready!
        ]
    )
    with (
        patch("fmu.mac_engine.get_menubar_status", side_effect=lambda: next(statuses)),
        patch("fmu.mac_engine.request_accessibility_permission", return_value=("requested", "")),
    ):
        report, ok = onboarding.collect_doctor_report(
            Path("fmu"),
            task="native",
            fix=True,
            only="ax",
            wait=True,
            home=tmp_path,
            clock=lambda: now[0],
            sleep_fn=lambda dt: now.__setitem__(0, now[0] + dt),
        )
    assert ok is True
    assert report["permissions"]["accessibility"]["state"] == "ready"
    assert report["refresh"]["ready"] is True
    assert report["refresh"]["probes"] == 3


# ---------------------------------------------------------------------------
# FMU-T7: Native UI icons, copy redlines, and zero hardcoded "27.3"
# ---------------------------------------------------------------------------


def test_fmu_t7_native_menu_icon_and_copy_redlines():
    swift_src = (ROOT / "src" / "fmu" / "native" / "fmu_ax.swift").read_text(encoding="utf-8")
    assert 'addAction("Permissions & Diagnostics…", .shield, #selector(menuPermissionsClicked))' in swift_src
    assert "case .shield:" in swift_src
    assert "Apple Events (Automation): Not used" in swift_src

    pictograph_re = re.compile(
        "[\U0001F000-\U0001FAFF\u2194-\u21FF\u2300-\u23FF\u25A0-\u25FF\u2600-\u27BF\u2900-\u297F\u2B00-\u2BFF\uFE0F]"
    )
    assert pictograph_re.search(swift_src) is None

    for rel in (
        "src/fmu/permissions.py",
        "src/fmu/onboarding.py",
        "src/fmu/setup_web.py",
        "src/fmu/native/fmu_ax.swift",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "27.3" not in text, f"Hardcoded macOS 27.3 assertion found in {rel}"

    assert "only if trusted" in permissions.build_ax_requested_detail()
    assert "only if trusted" in permissions.build_capture_requested_detail()
    assert "only if trusted" in permissions.build_host_mismatch_detail(
        "Accessibility", "Cursor", "Terminal", permissions.AX_SETTINGS_HINT
    )


# ---------------------------------------------------------------------------
# fmu onboard CLI & Loopback /setup Workbench (CSRF, Origin, Host, State Machine)
# ---------------------------------------------------------------------------


def test_onboard_cli_task_first_and_json(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    rc = onboarding.run_onboarding("onboard", ["--json"], Path("fmu"))
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert [t["id"] for t in payload["tasks"]] == ["web", "chrome", "native", "capture"]
    assert any("Apple Events" in g["title"] for g in payload["scope_guarantees"])


@pytest.mark.parametrize("during_fetch", ["ready", "stop", "restart"])
def test_setup_web_pending_probe(during_fetch):
    html = setup_web.render_setup_html({}, "fixture")
    refresh = html[html.index("  function showNotice"):html.index("  async function postAction")]
    script = """
    const assert = require("node:assert/strict");
    const elements = {}, timers = new Set();
    const document = {getElementById(id) {
      return elements[id] ??= {classList: {add(){}, remove(){}}};
    }};
    let state = {}, refreshTimer = null, refreshState = null, resolveStatus;
    function setTimeout(fn) { timers.add(fn); return fn; }
    function clearTimeout(fn) { timers.delete(fn); }
    function render() {}
    async function fetch() {
      return {ok: true, json: () => new Promise(resolve => { resolveStatus = resolve; })};
    }
    """ + refresh + """
    (async () => {
      startBoundedRefresh("accessibility");
      const [probe] = timers;
      timers.delete(probe);
      const pending = probe();
      await Promise.resolve();
      const action = process.argv[1];
      if (action === "stop") stopBoundedRefresh();
      if (action === "restart") startBoundedRefresh("screen_capture");
      resolveStatus({permissions: {accessibility: {state: "ready"}}});
      await pending;
      if (action === "ready") {
        assert.equal(elements["notice-bar"].textContent, "accessibility is now ready.");
      } else {
        assert.deepEqual(state, {});
      }
      assert.equal(timers.size, action === "restart" ? 1 : 0);
    })();
    """
    subprocess.run(["node", "-e", script, during_fetch], check=True, timeout=5)


def test_setup_web_rejects_non_loopback_hosts():
    for ok_host in ("127.0.0.1", "localhost", "::1"):
        assert setup_web.validate_loopback_host(ok_host) == ok_host
    for bad_host in ("0.0.0.0", "::", "192.168.1.5", "example.com", ""):
        with pytest.raises(ValueError):
            setup_web.validate_loopback_host(bad_host)


def test_setup_web_routes_csrf_origin_host_and_click_actions():
    action_calls: list[tuple[str, dict]] = []

    def synthetic_status(selected_task: str) -> dict:
        return {
            "version": __version__,
            "task": "all",
            "caller_host": "Cursor",
            "fmu_ax_parent": "Terminal",
            "fmu_ax_path": "/opt/homebrew/bin/fmu-ax",
            "checks": {},
            "permissions": {
                "runtime": permissions.build_permission_entry(
                    state="ready", ok=True, detail="/tmp/fmu-runtime.sock · ok"
                ),
                "headless_chromium": permissions.build_permission_entry(
                    state="ready", ok=True, detail="Chromium 135 (0 macOS TCC)"
                ),
                "chrome_mv3": permissions.build_permission_entry(
                    state="needs_action",
                    ok=False,
                    optional=True,
                    detail="Run fmu extension install in your chosen Chrome profile.",
                ),
                "accessibility": permissions.build_permission_entry(
                    state="host_mismatch",
                    ok=False,
                    detail=permissions.build_host_mismatch_detail(
                        "Accessibility", "Cursor", "Terminal", permissions.AX_SETTINGS_HINT
                    ),
                    settings_path=permissions.AX_SETTINGS_HINT,
                    extra={"caller_host": "Cursor", "fmu_ax_parent": "Terminal"},
                ),
                "screen_capture": permissions.build_permission_entry(
                    state="restart_required",
                    ok=False,
                    optional=True,
                    detail=permissions.build_capture_requested_detail(after_wait=True),
                    settings_path=permissions.CAPTURE_SETTINGS_HINT,
                ),
                "apple_events": permissions.build_permission_entry(
                    state="not_needed",
                    ok=True,
                    optional=True,
                    detail=permissions.APPLE_EVENTS_NOTE,
                ),
            },
        }

    def fake_action(action: str, payload: dict) -> dict:
        action_calls.append((action, payload))
        return {
            "ok": False,
            "action": action,
            "state": "requested_pending",
            "message": "Single explicit request dispatched.",
            "start_bounded_refresh": True,
        }

    ctrl = setup_web.SetupWorkbenchController(
        entry=Path("fmu"),
        status_provider=synthetic_status,
        action_handler=fake_action,
    )
    server = setup_web.create_setup_server(ctrl, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

        # 1. GET / redirects to /setup
        conn.request("GET", "/")
        r_root = conn.getresponse()
        r_root.read()
        assert r_root.status == 302
        assert r_root.getheader("Location") == "/setup"

        # 2. GET /setup renders Light/Dark workbench without triggering any actions
        conn.request("GET", "/setup")
        r_setup = conn.getresponse()
        html = r_setup.read().decode("utf-8")
        assert r_setup.status == 200
        assert r_setup.getheader("Cache-Control") == "no-store"
        assert r_setup.getheader("X-Frame-Options") == "DENY"
        assert "Content-Security-Policy" in dict(r_setup.getheaders())
        assert "No Apple Events" in html
        assert "Public Web / Local Dev" in html
        assert "data-theme-choice" in html
        assert "visibilitychange" in html
        assert action_calls == []

        # 3. GET /api/status returns synthetic 10-state JSON with zero action side effects
        conn.request("GET", "/api/status")
        r_stat = conn.getresponse()
        stat_data = json.loads(r_stat.read().decode("utf-8"))
        assert r_stat.status == 200
        assert stat_data["permissions"]["accessibility"]["state"] == "host_mismatch"
        assert stat_data["permissions"]["screen_capture"]["state"] == "restart_required"
        assert stat_data["permissions"]["apple_events"]["state"] == "not_needed"
        assert action_calls == []

        # 4. POST /api/action without CSRF -> 403
        conn.request(
            "POST",
            "/api/action",
            body=json.dumps({"action": "request_ax"}),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
            },
        )
        r_no_csrf = conn.getresponse()
        r_no_csrf.read()
        assert r_no_csrf.status == 403
        assert action_calls == []

        # 5. POST /api/action with bad Origin -> 403
        conn.request(
            "POST",
            "/api/action",
            body=json.dumps({"action": "request_ax"}),
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
                "X-FMU-CSRF": ctrl.csrf_token,
            },
        )
        r_bad_origin = conn.getresponse()
        r_bad_origin.read()
        assert r_bad_origin.status == 403
        assert action_calls == []

        # 6. GET /api/status with spoofed non-loopback Host header -> 403
        conn.request("GET", "/api/status", headers={"Host": "evil.example:9999"})
        r_bad_host = conn.getresponse()
        r_bad_host.read()
        assert r_bad_host.status == 403

        # 7. POST /api/action with valid CSRF + loopback Origin -> 200 single action
        conn.request(
            "POST",
            "/api/action",
            body=json.dumps({"action": "select_task", "task": "native"}),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-FMU-CSRF": ctrl.csrf_token,
            },
        )
        r_sel = conn.getresponse()
        sel_data = json.loads(r_sel.read().decode("utf-8"))
        assert r_sel.status == 200
        assert sel_data["status"]["selected_task"] == "native"

        conn.request(
            "POST",
            "/api/action",
            body=json.dumps({"action": "request_capture"}),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-FMU-CSRF": ctrl.csrf_token,
            },
        )
        r_cap = conn.getresponse()
        cap_data = json.loads(r_cap.read().decode("utf-8"))
        assert r_cap.status == 200
        assert cap_data["start_bounded_refresh"] is True
        assert [c[0] for c in action_calls] == ["request_capture"]
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
