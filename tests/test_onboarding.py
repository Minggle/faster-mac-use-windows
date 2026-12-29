# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Onboarding, daemon request and console script contracts."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

import pytest

from fmu import __version__, cli, onboarding, setup_cmd, update


@pytest.mark.parametrize("name", ["fmu", "faster-mac-use"])
def test_installed_commands(name):
    executable = Path(sys.executable).with_name(name)
    result = subprocess.check_output([executable, "--help"], text=True)
    assert "fmu doctor" in result and "fmu open" in result
    request = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
    response = subprocess.check_output([executable, "mcp"], input=request, text=True)
    assert json.loads(response)["result"]["serverInfo"]["version"] == __version__


def test_shell_flow(tmp_path, request):
    # macOS limits Unix socket paths to 103 bytes, shorter than many pytest temp roots.
    scratch = tempfile.TemporaryDirectory(dir="/tmp")
    request.addfinalizer(scratch.cleanup)
    env = dict(
        os.environ,
        FMU_RUNTIME_SOCK=str(Path(scratch.name) / "cli.sock"),
        FMU_BRIDGE_PORT="0",
        FMU_LOG_DIR=str(tmp_path / "logs"),
        FMU_NO_UPDATE_CHECK="1",
    )
    binary = Path(__file__).resolve().parents[1] / "bin" / "fmu"

    def run(*args, rc=0):
        result = subprocess.run(
            [sys.executable, binary, *args],
            text=True,
            capture_output=True,
            env=env,
            timeout=30,
        )
        assert result.returncode == rc, result.stdout + result.stderr
        return result.stderr if rc else result.stdout

    try:
        page = 'data:text/html,<h1>Queue</h1><input placeholder="Query"><button onclick="this.innerText=42">Run</button>'
        assert "Queue" in run("open", page, "--headless")
        snapshot = run("snapshot")
        assert "Run" in snapshot and "Queue" in snapshot
        controls = run("snap", "-i")
        assert "Queue" not in controls and "Query" in controls
        uid = next(line.split()[0] for line in controls.splitlines() if "Query" in line)
        assert "abc" in run("fill", uid, "abc")
        assert "42" in run("click", "Run")
        assert "unchanged" in run("diff")
        assert "not found" in run("click", "missing", rc=1)
        assert "closed" in run("close")
        assert "fmu open" in run("snapshot", rc=1)
    finally:
        run("--shutdown")


def test_older_release_daemon_is_replaced_before_first_request():
    import socket
    import threading

    binary = Path(__file__).resolve().parents[1] / "bin" / "fmu"
    received = []
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = str(Path(tmp) / "old.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen()
        server.settimeout(10)

        def old_daemon():
            with server:
                while True:
                    conn, _ = server.accept()
                    with conn:
                        raw = conn.recv(4096)
                        if not raw:
                            continue
                        req = json.loads(raw)
                        received.append(req)
                        if req.get("shutdown_daemon"):
                            conn.sendall(b"# fmu daemon stopped\n")
                            return
                        conn.sendall(json.dumps({"runtimeVersion": "0.9.0"}).encode() + b"\n")

        thread = threading.Thread(target=old_daemon, daemon=True)
        thread.start()
        try:
            status = {"bridgeStatus": True, "format": "json"}
            first = json.loads(cli.execute_via_daemon(status, binary, path))
            thread.join(timeout=2)
            assert not thread.is_alive()
            assert received[-1] == {"shutdown_daemon": True, "clientVersion": __version__}
            assert all(req.get("runtimeHandshake") for req in received[:-1])
            assert first["runtimeVersion"] == __version__
            assert json.loads(cli.execute_via_daemon(status, binary, path))["port"] == first["port"]
        finally:
            cli.execute_via_daemon({"shutdown_daemon": True, "force": True}, binary, path)


def test_daemon_downgrade_refused_and_force_shutdown_honored():
    import socket
    import threading

    binary = Path(__file__).resolve().parents[1] / "bin" / "fmu"
    # Pure policy checks
    assert cli.allow_daemon_shutdown({"shutdown_daemon": True}, "1.0.3")[0] is False
    assert cli.allow_daemon_shutdown({"shutdown_daemon": True, "clientVersion": "1.0.2"}, "1.0.3")[0] is False
    assert cli.allow_daemon_shutdown({"shutdown_daemon": True, "clientVersion": "1.0.3"}, "1.0.3") == (True, None)
    assert cli.allow_daemon_shutdown({"shutdown_daemon": True, "clientVersion": "1.0.4"}, "1.0.3") == (True, None)
    assert cli.allow_daemon_shutdown({"shutdown_daemon": True, "force": True}, "1.0.3") == (True, None)

    # Live daemon socket must refuse unversioned/older shutdown and stay alive until force=True
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = str(Path(tmp) / "live.sock")
        status = {"bridgeStatus": True, "format": "json"}
        try:
            first = json.loads(cli.execute_via_daemon(status, binary, path))
            assert first["runtimeVersion"] == __version__
            refused_unver = cli.execute_via_daemon({"shutdown_daemon": True}, binary, path)
            assert "refused shutdown_daemon" in refused_unver
            refused_old = cli.execute_via_daemon({"shutdown_daemon": True, "clientVersion": "0.9.0"}, binary, path)
            assert "refused shutdown_daemon" in refused_old
            # Daemon is still alive on the exact same port!
            second = json.loads(cli.execute_via_daemon(status, binary, path))
            assert second["port"] == first["port"]
        finally:
            stopped = cli.execute_via_daemon({"shutdown_daemon": True, "force": True}, binary, path)
            assert "stopped" in stopped

    # Older client must NOT attempt to shut down a newer running daemon
    seen: list[dict] = []
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = str(Path(tmp) / "newer.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen()
        server.settimeout(10)

        def newer_daemon():
            with server:
                for _ in range(2):
                    conn, _ = server.accept()
                    with conn:
                        raw = conn.recv(4096)
                        if not raw:
                            continue
                        req = json.loads(raw)
                        seen.append(req)
                        if req.get("runtimeHandshake"):
                            conn.sendall(json.dumps({"runtimeVersion": "9.9.9", "conditionWaits": True, "formTargets": True}).encode() + b"\n")
                        else:
                            conn.sendall(json.dumps({"runtimeVersion": "9.9.9", "connected": False}).encode() + b"\n")

        thread = threading.Thread(target=newer_daemon, daemon=True)
        thread.start()
        reply = json.loads(cli.execute_via_daemon({"bridgeStatus": True, "format": "json"}, binary, path))
        thread.join(timeout=2)
        assert reply["runtimeVersion"] == "9.9.9"
        assert not any(req.get("shutdown_daemon") for req in seen), seen


def test_setup_preserves_installed_bin_and_skips_duplicate_gemini_skill(tmp_path):
    # 1. Existing installed-binary mcp_config.json is preserved even when use_installed_bin=False
    plugin_dir = tmp_path / ".gemini" / "config" / "plugins" / "faster-mac-use"
    mcp_cfg = plugin_dir / "mcp_config.json"
    mcp_cfg.parent.mkdir(parents=True, exist_ok=True)
    mcp_cfg.write_text(json.dumps({
        "mcpServers": {"faster-mac-use": {"command": "/Users/lfan/.local/bin/fmu", "args": ["mcp"]}}
    }), encoding="utf-8")

    # 2. Separate ~/.gemini/skills/browser-routing (distinct from ~/.agents/skills) prevents duplicate plugin skill
    gemini_skill = tmp_path / ".gemini" / "skills" / "browser-routing" / "SKILL.md"
    gemini_skill.parent.mkdir(parents=True, exist_ok=True)
    gemini_skill.write_text("# existing\n", encoding="utf-8")

    assert setup_cmd.run_setup(["--antigravity", "--home", str(tmp_path)]) == 0
    preserved = json.loads(mcp_cfg.read_text(encoding="utf-8"))
    assert preserved["mcpServers"]["faster-mac-use"] == {"command": "/Users/lfan/.local/bin/fmu", "args": ["mcp"]}
    assert not (plugin_dir / "skills" / "browser-routing" / "SKILL.md").exists()

    # 3. _running_from_installed_fmu_bin returns True for installed binary outside uvx cache, False for uvx cache
    fake_bin = tmp_path / ".local" / "bin" / "fmu"
    fake_bin.parent.mkdir(parents=True, exist_ok=True)
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    assert setup_cmd._running_from_installed_fmu_bin(str(fake_bin), "/usr/bin/python3") is True
    assert setup_cmd._running_from_installed_fmu_bin(str(fake_bin), "/Users/demo/Library/Caches/uv/archive-v0/abc/bin/python") is False


def test_shell_native_batch_and_chrome():
    entry = Path("fmu")
    with patch.object(cli, "execute_via_daemon", return_value="ok") as execute:
        cli._run_shell(
            "app", ["Calculator", "click", "7", "Multiply", "6", "Equals"], entry
        )
        request = execute.call_args.args[0]
        assert request["app"] == "Calculator"
        assert [s["name"] for s in request["steps"]] == ["7", "Multiply", "6", "Equals"]
        cli._run_shell("open", ["https://example.com", "--chrome"], entry)
        assert execute.call_args.args[0]["mode"] == "extension"
        with pytest.raises(SystemExit) as err:
            cli._run_shell("fill", ["@u1"], entry)
        assert err.value.code == 2 and execute.call_count == 2


def test_extension_setup_and_resync(tmp_path):
    manifest = tmp_path / ".fmu" / "extension" / "manifest.json"
    args = ["--all", "--home", str(tmp_path)]
    assert setup_cmd.run_setup([*args, "--dry-run"]) == 0
    assert not manifest.exists()
    assert setup_cmd.run_setup(args) == 0
    assert (manifest.parent / "lib" / "state.js").is_file()
    manifest.write_text("{}")
    for command in update._setup_args(tmp_path):
        assert setup_cmd.run_setup(command[1:]) == 0
    assert json.loads(manifest.read_text())["version"] == __version__


def test_extension_waits_for_bridge(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("FMU_CWS_EXTENSION_URL", raising=False)
    monkeypatch.setattr(onboarding, "CWS_EXTENSION_URL", "")
    status = {
        "connected": True,
        "clients": [
            {"isDefault": True, "profileLabel": "Work", "version": __version__}
        ],
        "wsUrl": "ws://127.0.0.1:19222/ext",
    }
    with (
        patch.object(onboarding, "_bridge", side_effect=[{"connected": False}, status]),
        patch.object(subprocess, "run") as launch,
    ):
        assert onboarding.run_onboarding("extension", ["install"], Path("fmu")) == 0
    assert launch.call_args_list[0].args[0][-1] == "chrome://extensions"
    assert launch.call_args_list[1].args[0] == [
        "open",
        "-R",
        str(tmp_path / ".fmu" / "extension"),
    ]
    out = capsys.readouterr().out
    assert "Load unpacked" in out and "Work" in out


@pytest.mark.parametrize("override", [True, False])
def test_extension_install_prefers_store(tmp_path, monkeypatch, capsys, override):
    monkeypatch.setenv("HOME", str(tmp_path))
    url = "https://chromewebstore.google.com/detail/fmu/" + "a" * 32
    monkeypatch.setattr(onboarding, "CWS_EXTENSION_URL", url)
    monkeypatch.delenv("FMU_CWS_EXTENSION_URL", raising=False)
    if override:
        url = "https://chromewebstore.google.com/detail/" + "b" * 32
        monkeypatch.setenv("FMU_CWS_EXTENSION_URL", url)
    status = {"connected": True, "clients": [], "wsUrl": "ws://127.0.0.1:19222/ext"}
    with (
        patch.object(onboarding, "_bridge", return_value=status) as bridge,
        patch.object(subprocess, "run") as launch,
    ):
        assert onboarding.run_onboarding("extension", ["install"], Path("fmu")) == 0
    launch.assert_called_once_with(["open", "-a", "Google Chrome", url], check=True)
    bridge.assert_called_once_with(Path("fmu"))
    assert not (tmp_path / ".fmu/extension").exists()
    out = capsys.readouterr().out
    assert "Add to Chrome" in out and url in out and "Developer mode" not in out


@pytest.mark.parametrize("url", [
    "https://chromewebstore.google.com.invalid/detail/fmu",
    "https://chromewebstore.google.com/detail/",
    "file:///tmp/extension",
])
def test_extension_rejects_invalid_store_url(monkeypatch, capsys, url):
    monkeypatch.setenv("FMU_CWS_EXTENSION_URL", url)
    with patch.object(subprocess, "run") as launch:
        assert onboarding.run_onboarding("extension", ["install"], Path("fmu")) == 1
    launch.assert_not_called()
    assert "FMU_CWS_EXTENSION_URL" in capsys.readouterr().err


@pytest.mark.parametrize("url,expected", [
    ("", "Load unpacked"),
    ("https://chromewebstore.google.com/detail/" + "a" * 32, "Add to Chrome"),
])
def test_extension_dry_run(tmp_path, monkeypatch, capsys, url, expected):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FMU_CWS_EXTENSION_URL", url)
    with patch.object(subprocess, "run") as launch, patch.object(onboarding, "_bridge") as bridge:
        assert onboarding.run_onboarding("extension", ["install", "--dry-run"], Path("fmu")) == 0
    launch.assert_not_called()
    bridge.assert_not_called()
    assert not (tmp_path / ".fmu/extension").exists()
    assert expected in capsys.readouterr().out


def _run_doctor_isolated(
    tmp_path,
    monkeypatch,
    argv,
    *,
    menubar_status='# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted=false',
    request_result=("requested", ""),
    request_side_effect=None,
    bridge_status=None,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    status = bridge_status or {"connected": False, "runtimeVersion": __version__}
    req_kwargs = (
        {"side_effect": request_side_effect}
        if request_side_effect is not None
        else {"return_value": request_result}
    )
    with (
        patch.object(onboarding, "_bridge", return_value=status),
        patch("fmu.mac_engine.get_menubar_status", return_value=menubar_status) as menubar,
        patch("fmu.mac_engine.request_accessibility_permission", **req_kwargs) as req_ax,
        patch("playwright.sync_api.sync_playwright") as pw,
        patch.object(subprocess, "run") as launch,
    ):
        pw.return_value.__enter__.return_value.chromium.launch.return_value.version = (
            "test"
        )
        rc = onboarding.run_onboarding("doctor", argv, Path("fmu"))
    return rc, menubar, req_ax, launch


def test_doctor_without_fix_never_requests_permission_or_opens_settings(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path, monkeypatch, ["--json"]
    )
    assert rc == 0
    req_ax.assert_not_called()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert result["checks"]["Runtime"]["ok"]
    assert result["checks"]["Swift AX"]["ok"]
    assert not result["checks"]["Accessibility"]["ok"]
    assert "fmu doctor --fix" in result["checks"]["Accessibility"]["detail"]


def test_doctor_json_and_fix_requests_via_helper_respects_async_result(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        request_result=("requested", ""),
    )
    assert rc == 1
    req_ax.assert_called_once_with()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert result["checks"]["Runtime"]["ok"]
    assert result["checks"]["Swift AX"]["ok"]
    assert not result["checks"]["Chrome MV3"]["ok"]
    assert not result["checks"]["Accessibility"]["ok"]
    detail = result["checks"]["Accessibility"]["detail"]
    assert "fmu-ax" in detail
    assert "async" in detail
    assert "may not show a dialog" in detail
    assert "System & App Protection Overrides if macOS routes there" in detail
    assert "only if trusted" in detail
    assert "27.3" not in detail
    assert "fmu doctor --fix" not in detail
    assert "fmu doctor" in detail


def test_doctor_fix_already_trusted_does_not_prompt(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        menubar_status='# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted=true',
    )
    assert rc == 0
    req_ax.assert_not_called()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert result["checks"]["Accessibility"] == {"ok": True, "detail": "granted"}


def test_doctor_fix_succeeds_when_helper_reports_trusted(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        request_result=("trusted", ""),
    )
    assert rc == 0
    req_ax.assert_called_once_with()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert result["checks"]["Accessibility"] == {"ok": True, "detail": "granted"}


@pytest.mark.parametrize(
    "malformed_status",
    [
        '# fmu-menubar state="idle" title="fmu Idle" stopped=false',
        '# fmu-menubar state="working" title="axTrusted=false" target="axTrusted=true" stopped=false',
        '# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted=maybe',
        '# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted=',
        '# fmu-menubar state="idle" title="fmu Idle" stopped=false axTrusted="false"',
        "axTrusted=false",
        '# fmu-menubar state="idle" stopped=false\naxTrusted=false',
    ],
)
def test_doctor_fix_ignores_missing_quoted_or_malformed_ax_trusted(
    capsys, tmp_path, monkeypatch, malformed_status
):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        menubar_status=malformed_status,
    )
    assert rc == 1
    req_ax.assert_not_called()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert not result["checks"]["Swift AX"]["ok"]
    assert not result["checks"]["Accessibility"]["ok"]
    assert "fmu doctor --fix" not in result["checks"]["Accessibility"]["detail"]

    rc_no_fix, _, req_ax2, launch2 = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json"],
        menubar_status=malformed_status,
    )
    assert rc_no_fix == 0
    req_ax2.assert_not_called()
    launch2.assert_not_called()
    capsys.readouterr()


def test_doctor_fix_parses_real_ax_trusted_field_not_quoted_substrings(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "platform", "darwin")
    # Quoted false inside title/target, actual field true -> trusted, never requests
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        menubar_status=(
            '# fmu-menubar state="working" title="axTrusted=false" '
            'target="foo axTrusted=false" stopped=false axTrusted=true'
        ),
    )
    assert rc == 0
    req_ax.assert_not_called()
    launch.assert_not_called()
    assert json.loads(capsys.readouterr().out)["checks"]["Accessibility"]["ok"]

    # Quoted true inside title/target, actual field false -> untrusted, requests once
    rc2, _, req_ax2, launch2 = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        menubar_status=(
            '# fmu-menubar state="working" title="axTrusted=true" '
            'target="bar axTrusted=true" stopped=false axTrusted=false'
        ),
        request_result=("requested", ""),
    )
    assert rc2 == 1
    req_ax2.assert_called_once_with()
    launch2.assert_not_called()
    assert not json.loads(capsys.readouterr().out)["checks"]["Accessibility"]["ok"]


@pytest.mark.parametrize(
    ("request_result", "expected_snippet"),
    [
        (
            ("unsupported_helper", "Error: missing `app` parameter"),
            "does not support Accessibility requests",
        ),
        (
            ("missing_helper", "swiftc not found"),
            "swiftc not found",
        ),
        (
            ("untrusted", ""),
            "Still untrusted",
        ),
    ],
)
def test_doctor_fix_handles_old_missing_and_denied_helpers(
    capsys, tmp_path, monkeypatch, request_result, expected_snippet
):
    monkeypatch.setattr(sys, "platform", "darwin")
    rc, _, req_ax, launch = _run_doctor_isolated(
        tmp_path,
        monkeypatch,
        ["--json", "--fix"],
        request_result=request_result,
    )
    assert rc == 1
    req_ax.assert_called_once_with()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert not result["checks"]["Accessibility"]["ok"]
    detail = result["checks"]["Accessibility"]["detail"]
    assert expected_snippet in detail
    assert "27.3" not in detail
    assert "fmu doctor --fix" not in detail


def test_doctor_non_darwin_skips_ax_helper_and_prompt(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    rc, menubar, req_ax, launch = _run_doctor_isolated(
        tmp_path, monkeypatch, ["--json", "--fix"]
    )
    assert rc == 1
    menubar.assert_not_called()
    req_ax.assert_not_called()
    launch.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert not result["checks"]["Swift AX"]["ok"]
    assert "macOS only" in result["checks"]["Accessibility"]["detail"]


def test_star_hint_tty_once_and_strict_suppression(capsys, tmp_path, monkeypatch):
    for var in ("CI", "GITHUB_ACTIONS", "BUILDKITE", "JENKINS_URL", "FMU_NO_STAR_HINT"):
        monkeypatch.delenv(var, raising=False)

    # 1. Suppressed in non-TTY pipes (default under pytest capture)
    with patch.object(sys.stdout, "isatty", return_value=False), patch.object(
        sys.stdin, "isatty", return_value=False
    ):
        assert not onboarding.maybe_print_star_hint(home=tmp_path)
    assert capsys.readouterr() == ("", "")
    assert not (tmp_path / ".fmu" / ".star_hint_shown").exists()

    # 2. Suppressed in --json, --dry-run, CI, and FMU_NO_STAR_HINT even on a TTY
    with patch.object(sys.stdout, "isatty", return_value=True), patch.object(
        sys.stdin, "isatty", return_value=True
    ):
        assert not onboarding.maybe_print_star_hint(home=tmp_path, is_json=True)
        assert not onboarding.maybe_print_star_hint(home=tmp_path, dry_run=True)
        monkeypatch.setenv("CI", "true")
        assert not onboarding.maybe_print_star_hint(home=tmp_path)
        monkeypatch.delenv("CI")
        monkeypatch.setenv("FMU_NO_STAR_HINT", "1")
        assert not onboarding.maybe_print_star_hint(home=tmp_path)
        monkeypatch.delenv("FMU_NO_STAR_HINT")
        assert capsys.readouterr() == ("", "")

        # 3. Shown once on a human TTY (stderr only), creates marker, suppressed on repeat
        assert onboarding.maybe_print_star_hint(home=tmp_path)
        out1, err1 = capsys.readouterr()
        assert out1 == ""
        assert "github.com/lifan-builds/faster-mac-use" in err1
        assert (tmp_path / ".fmu" / ".star_hint_shown").is_file()
        assert not onboarding.maybe_print_star_hint(home=tmp_path)
        assert capsys.readouterr() == ("", "")

    # 4. Never emitted in MCP stdio JSON-RPC responses
    binary = Path(__file__).resolve().parents[1] / "bin" / "fmu"
    req = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
    res = subprocess.check_output(
        [sys.executable, str(binary), "mcp"],
        input=req,
        text=True,
        env={**os.environ, "HOME": str(tmp_path / "mcp-home")},
    )
    assert "star it" not in res
    assert json.loads(res)["result"]["serverInfo"]["name"] == "faster-mac-use"

    # 4. Never emitted in MCP stdio JSON-RPC responses
    binary = Path(__file__).resolve().parents[1] / "bin" / "fmu"
    req = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
    res = subprocess.check_output(
        [sys.executable, str(binary), "mcp"],
        input=req,
        text=True,
        env={**os.environ, "HOME": str(tmp_path / "mcp-home"), "USERPROFILE": str(tmp_path / "mcp-home")},
    )
    assert "star it" not in res
    assert json.loads(res)["result"]["serverInfo"]["name"] == "faster-mac-use"


def _bench_cli(monkeypatch, tmp_path, report, argv):
    from fmu import site_bench

    for var in ("CI", "GITHUB_ACTIONS", "BUILDKITE", "JENKINS_URL", "FMU_NO_STAR_HINT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(site_bench, "bench_site", lambda *a, **k: report)
    monkeypatch.setattr(site_bench, "render_scorecard", lambda report, color=False: "SCORECARD")
    monkeypatch.setattr(site_bench, "render_markdown", lambda report: "MARKDOWN")
    with patch.object(sys.stdout, "isatty", return_value=True), patch.object(
        sys.stdin, "isatty", return_value=True
    ):
        return site_bench.run_bench_cli(argv)


def test_star_hint_fires_once_on_first_verified_bench_then_stays_silent(capsys, tmp_path, monkeypatch):
    marker = tmp_path / ".fmu" / ".star_hint_shown"
    ok = {"ok": True}

    assert _bench_cli(monkeypatch, tmp_path, ok, ["hn-algolia", "front_page"]) == 0
    out, err = capsys.readouterr()
    assert out.strip() == "SCORECARD"
    assert err.count("github.com/lifan-builds/faster-mac-use") == 1
    assert marker.is_file()

    assert _bench_cli(monkeypatch, tmp_path, ok, ["hn-algolia", "front_page"]) == 0
    assert capsys.readouterr() == ("SCORECARD\n", "")


def test_star_hint_not_consumed_by_failed_or_machine_readable_bench(capsys, tmp_path, monkeypatch):
    marker = tmp_path / ".fmu" / ".star_hint_shown"

    assert _bench_cli(monkeypatch, tmp_path, {"ok": False}, ["hn-algolia", "front_page"]) == 1
    assert capsys.readouterr().err == ""
    assert not marker.exists()

    assert _bench_cli(monkeypatch, tmp_path, {"ok": True}, ["hn-algolia", "front_page", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == {"ok": True}
    assert err == ""
    assert not marker.exists()

    assert _bench_cli(monkeypatch, tmp_path, {"ok": True}, ["hn-algolia", "front_page", "--markdown"]) == 0
    assert "star it" not in capsys.readouterr().err
    assert not marker.exists()



def test_execute_via_daemon_tolerates_enotconn_on_shutdown_wr():
    import errno
    import socket as socket_mod

    class _FastCloseSocket:
        def __init__(self) -> None:
            self._chunks = [b"Error: run fmu open first\n", b""]

        def settimeout(self, _timeout: float) -> None:
            pass

        def connect(self, _path: str) -> None:
            pass

        def sendall(self, _data: bytes) -> None:
            pass

        def shutdown(self, _how: int) -> None:
            raise OSError(errno.ENOTCONN, "Socket is not connected")

        def recv(self, _size: int) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

        def close(self) -> None:
            pass

    with (
        patch.object(cli, "_daemon_handshake", return_value=(__version__, 42)),
        patch("fmu.request.peer_pid", return_value=42),
        patch.object(socket_mod, "socket", return_value=_FastCloseSocket()),
    ):
        out = cli.execute_via_daemon({"code": "tab.snapshot()"}, Path("fmu"), "/tmp/fake-fmu.sock")
    assert out == "Error: run fmu open first"
