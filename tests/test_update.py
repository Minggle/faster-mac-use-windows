# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Unit tests for fmu auto-update check, install detection, CLI, and MCP integration."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fmu import __version__, cli, update  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_update_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in (
        "FMU_NO_UPDATE_CHECK",
        "FMU_NO_AUTO_UPDATE",
        "DISABLE_AUTOUPDATER",
        "NO_UPDATE_NOTIFIER",
        "CI",
        "FMU_VERSION_CHECK_URL",
        "UV_CACHE_DIR",
        "UV_TOOL_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FMU_CACHE_DIR", str(tmp_path / "cache"))


def test_parse_version_tuple() -> None:
    assert update.parse_version_tuple("0.5.10") == (0, 5, 10)
    assert update.parse_version_tuple("v0.6.1") == (0, 6, 1)
    assert update.parse_version_tuple("1.2") == (1, 2, 0)
    assert update.parse_version_tuple("2") == (2, 0, 0)
    assert update.parse_version_tuple("0.6.0rc1") == (0, 6, 0)
    assert update.parse_version_tuple("") == (0, 0, 0)
    assert update.parse_version_tuple(None) == (0, 0, 0)
    assert update.parse_version_tuple("not-a-version") == (0, 0, 0)
    assert update.parse_version_tuple("0.5.11") > update.parse_version_tuple("0.5.10")
    assert update.parse_version_tuple("0.10.0") > update.parse_version_tuple("0.5.10")


def test_parse_remote_version_payload_pypi_and_pyproject(monkeypatch: pytest.MonkeyPatch) -> None:
    pypi_payload = json.dumps({"info": {"version": "0.6.0", "name": "faster-mac-use"}})
    assert update._parse_remote_version_payload(pypi_payload) == "0.6.0"

    simple_json = json.dumps({"latest_version": "0.7.1"})
    assert update._parse_remote_version_payload(simple_json) == "0.7.1"

    toml_payload = '[build-system]\nrequires = ["setuptools"]\n\n[project]\nname = "faster-mac-use"\nversion = "0.6.2"\n'
    assert update._parse_remote_version_payload(toml_payload) == "0.6.2"

    # Python 3.10 regex fallback when tomllib is absent
    monkeypatch.setattr(update, "tomllib", None)
    assert update._parse_remote_version_payload(toml_payload) == "0.6.2"

    assert update._parse_remote_version_payload("") is None
    assert update._parse_remote_version_payload("{bad json") is None
    assert update._parse_remote_version_payload("[other]\nversion = '9.9.9'\n") is None


def test_cache_ttl_and_atomic_write(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    calls: list[str] = []
    clock = [1_700_000_000.0]

    def fake_fetch(url: str, timeout: float) -> str | None:
        calls.append(url)
        assert timeout == update.UPDATE_HTTP_TIMEOUT_SECONDS
        return json.dumps({"info": {"version": "0.9.0"}})

    st1 = update.get_update_status(
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="uv_tool",
        fetcher=fake_fetch,
        now_fn=lambda: clock[0],
    )
    assert st1.update_available is True
    assert st1.latest_version == "0.9.0"
    assert st1.should_notify is True
    assert len(calls) == 1
    assert calls[0] == update.PYPI_VERSION_URL
    assert cache_path.is_file()
    # Atomic write must not leave stray temp files
    assert list(cache_path.parent.glob("*.tmp")) == []

    # Within 12h TTL: must use cache without calling fetcher
    clock[0] += update.UPDATE_CHECK_TTL_SECONDS - 60
    st2 = update.get_update_status(
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="uv_tool",
        fetcher=fake_fetch,
        now_fn=lambda: clock[0],
    )
    assert st2.latest_version == "0.9.0"
    assert len(calls) == 1

    # Past 12h TTL: refreshes
    clock[0] += 120
    st3 = update.get_update_status(
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="uv_tool",
        fetcher=fake_fetch,
        now_fn=lambda: clock[0],
    )
    assert st3.latest_version == "0.9.0"
    assert len(calls) == 2


def test_pypi_fallback_to_raw_pyproject_and_failure_backoff(tmp_path: Path) -> None:
    cache_path = tmp_path / "update-check.json"
    calls: list[str] = []
    clock = [1_700_000_000.0]

    def fallback_fetch(url: str, _timeout: float) -> str | None:
        calls.append(url)
        if url == update.PYPI_VERSION_URL:
            return None
        if url == update.RAW_PYPROJECT_URL:
            return '[project]\nname = "faster-mac-use"\nversion = "0.8.0"\n'
        return None

    st = update.get_update_status(
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=fallback_fetch,
        now_fn=lambda: clock[0],
    )
    assert calls == [update.PYPI_VERSION_URL, update.RAW_PYPROJECT_URL]
    assert st.latest_version == "0.8.0"
    assert st.update_available is True

    # Now test failure backoff on a fresh cache
    fail_cache = tmp_path / "fail-cache.json"
    fail_calls: list[str] = []

    def always_fail(url: str, _timeout: float) -> str | None:
        fail_calls.append(url)
        return None

    st_fail1 = update.get_update_status(
        allow_in_tests=True,
        cache_path=fail_cache,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=always_fail,
        now_fn=lambda: clock[0],
    )
    assert st_fail1.latest_version is None
    assert st_fail1.update_available is False
    assert len(fail_calls) == 2

    # Within backoff window: zero network attempts
    clock[0] += update.UPDATE_FAILURE_BACKOFF_SECONDS - 10
    update.get_update_status(
        allow_in_tests=True,
        cache_path=fail_cache,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=always_fail,
        now_fn=lambda: clock[0],
    )
    assert len(fail_calls) == 2

    # After backoff expires: retries network
    clock[0] += 20
    update.get_update_status(
        allow_in_tests=True,
        cache_path=fail_cache,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=always_fail,
        now_fn=lambda: clock[0],
    )
    assert len(fail_calls) == 4


def test_24h_per_version_notification_snooze(tmp_path: Path) -> None:
    cache_path = tmp_path / "snooze.json"
    clock = [1_700_000_000.0]

    def fetch_v(ver: str):
        return lambda _url, _timeout: json.dumps({"info": {"version": ver}})

    st1 = update.get_update_status(
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=fetch_v("0.6.0"),
        now_fn=lambda: clock[0],
    )
    assert st1.should_notify is True

    update.mark_update_notified("0.6.0", cache_path=cache_path, now_fn=lambda: clock[0])

    # Within 24h for same version -> snoozed
    clock[0] += update.UPDATE_NOTIFY_SNOOZE_SECONDS - 60
    st2 = update.get_update_status(
        cached_only=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="pip",
        now_fn=lambda: clock[0],
    )
    assert st2.update_available is True
    assert st2.should_notify is False

    # After 24h -> notify again
    clock[0] += 120
    st3 = update.get_update_status(
        cached_only=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="pip",
        now_fn=lambda: clock[0],
    )
    assert st3.should_notify is True

    # Snooze 0.6.0 again, then publish 0.6.1 -> notifies immediately
    update.mark_update_notified("0.6.0", cache_path=cache_path, now_fn=lambda: clock[0])
    st4 = update.get_update_status(
        force_refresh=True,
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=fetch_v("0.6.1"),
        now_fn=lambda: clock[0],
    )
    assert st4.latest_version == "0.6.1"
    assert st4.should_notify is True


@pytest.mark.parametrize("env_var", ["FMU_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"])
def test_opt_out_env_vars_and_pytest_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_var: str
) -> None:
    # PYTEST_CURRENT_TEST is set by pytest -> disabled unless allow_in_tests=True
    assert update.is_update_check_disabled() is True
    assert update.is_update_check_disabled(allow_in_tests=True) is False

    monkeypatch.setenv(env_var, "1")
    assert update.is_update_check_disabled(allow_in_tests=True) is True

    called = False

    def fail_if_called(_url: str, _timeout: float) -> str | None:
        nonlocal called
        called = True
        return json.dumps({"info": {"version": "9.9.9"}})

    cache_path = tmp_path / "optout.json"
    cache_path.write_text(json.dumps({"latest_version": "9.9.9", "checked_ts": 0.0}), encoding="utf-8")
    st = update.get_update_status(
        allow_in_tests=True,
        cache_path=cache_path,
        current_version="0.5.10",
        install_kind="pip",
        fetcher=fail_if_called,
    )
    assert called is False
    assert st.should_notify is False


def test_version_check_url_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    custom_url = "https://example.invalid/custom-fmu-version.json"
    monkeypatch.setenv("FMU_VERSION_CHECK_URL", custom_url)
    seen: list[str] = []

    def fake_fetch(url: str, _timeout: float) -> str | None:
        seen.append(url)
        return json.dumps({"latest_version": "1.2.3"})

    st = update.get_update_status(
        allow_in_tests=True,
        cache_path=tmp_path / "override.json",
        current_version="0.5.10",
        install_kind="pip",
        fetcher=fake_fetch,
    )
    assert seen == [custom_url]
    assert st.latest_version == "1.2.3"
    assert st.update_available is True


def test_install_kind_detection_and_upgrade_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 1. git checkout
    git_repo = tmp_path / "repo"
    (git_repo / ".git").mkdir(parents=True)
    (git_repo / "pyproject.toml").write_text('[project]\nname = "faster-mac-use"\n', encoding="utf-8")
    pkg = git_repo / "src" / "fmu" / "update.py"
    pkg.parent.mkdir(parents=True)
    pkg.write_text("", encoding="utf-8")
    assert update.detect_install_kind(package_file=pkg, executable="/usr/bin/python3", sys_prefix="/usr") == "git"
    assert "git -C" in update.format_upgrade_command("git", repo_dir=git_repo)
    assert "pull --ff-only" in update.format_upgrade_command("git", repo_dir=git_repo)

    # 2. uvx ephemeral cache (macOS & Linux)
    uvx_mac = Path("/Users/alice/Library/Caches/uv/archive-v0/abc123/fmu/update.py")
    assert update.detect_install_kind(package_file=uvx_mac, executable="/usr/bin/python3", sys_prefix="/usr") == "uvx"
    uvx_linux = Path("/home/alice/.cache/uv/environments-v2/faster-mac-use-xyz/lib/python3.12/site-packages/fmu/update.py")
    assert update.detect_install_kind(package_file=uvx_linux, executable="/usr/bin/python3", sys_prefix="/usr") == "uvx"
    assert (
        update.format_upgrade_command("uvx")
        == "uvx --refresh-package faster-mac-use --from faster-mac-use fmu --version"
    )

    uv_tool_pkg = Path("/Users/alice/.local/share/uv/tools/faster-mac-use/lib/python3.12/site-packages/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=uv_tool_pkg,
            executable="/Users/alice/.local/share/uv/tools/faster-mac-use/bin/python",
            sys_prefix="/Users/alice/.local/share/uv/tools/faster-mac-use",
        )
        == "uv_tool"
    )
    assert update.format_upgrade_command("uv_tool") == "uv tool upgrade faster-mac-use"

    brew_pkg = Path("/opt/homebrew/Cellar/faster-mac-use/0.5.10/libexec/lib/python3.12/site-packages/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=brew_pkg,
            executable="/opt/homebrew/Cellar/faster-mac-use/0.5.10/libexec/bin/python",
            sys_prefix="/opt/homebrew/Cellar/faster-mac-use/0.5.10/libexec",
        )
        == "homebrew"
    )
    assert update.format_upgrade_command("homebrew") == "brew upgrade faster-mac-use"

    # Non-formula Homebrew python (e.g., miniconda under /opt/homebrew/Caskroom) must resolve to pip, not homebrew
    conda_pkg = Path("/opt/homebrew/Caskroom/miniconda/base/lib/python3.13/site-packages/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=conda_pkg,
            executable="/opt/homebrew/Caskroom/miniconda/base/bin/python3",
            sys_prefix="/opt/homebrew/Caskroom/miniconda/base",
        )
        == "pip"
    )

    pipx_pkg = Path("/Users/alice/.local/pipx/venvs/faster-mac-use/lib/python3.12/site-packages/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=pipx_pkg,
            executable="/Users/alice/.local/pipx/venvs/faster-mac-use/bin/python",
            sys_prefix="/Users/alice/.local/pipx/venvs/faster-mac-use",
        )
        == "pipx"
    )
    assert update.format_upgrade_command("pipx") == "pipx upgrade faster-mac-use"

    # 6. plain pip venv
    venv_pkg = Path("/tmp/myvenv/lib/python3.12/site-packages/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=venv_pkg,
            executable="/tmp/myvenv/bin/python",
            sys_prefix="/tmp/myvenv",
        )
        == "pip"
    )
    assert update.format_upgrade_command("pip") == "pip install -U faster-mac-use"

    # Custom UV_CACHE_DIR / UV_TOOL_DIR overrides
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "custom-tools"))
    custom_tool = tmp_path / "custom-tools" / "faster-mac-use" / "lib" / "fmu" / "update.py"
    assert update.detect_install_kind(package_file=custom_tool, executable="/usr/bin/python3", sys_prefix="/usr") == "uv_tool"


def test_run_update_check_only(tmp_path: Path) -> None:
    cache_path = tmp_path / "check.json"
    res = update.run_update(
        check_only=True,
        install_kind="uv_tool",
        cache_path=cache_path,
        allow_in_tests=True,
        fetcher=lambda _u, _t: json.dumps({"info": {"version": "9.9.9"}}),
    )
    assert res["ok"] is True
    assert res["check_only"] is True
    assert res["update_available"] is True
    assert res["latest_version"] == "9.9.9"
    assert res["upgrade_command"] == "uv tool upgrade faster-mac-use"
    assert res["mcp_reload_hint"] == update.MCP_RELOAD_HINT
    assert res["chrome_extension_hint"] == update.CHROME_EXTENSION_HINT


def test_run_update_uvx_runs_refresh_package(tmp_path: Path) -> None:
    commands_seen: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> tuple[int, str, str]:
        commands_seen.append(cmd)
        if "--refresh-package" in cmd:
            return 0, "faster-mac-use 0.9.1\nBased on Faster Mac Use", ""
        return 0, "ok", ""

    cache_path = tmp_path / "update-check.json"
    cache_path.write_text(json.dumps({"latest_version": "0.9.1"}), encoding="utf-8")
    with (
        patch.object(update, "_run_subprocess", side_effect=fake_run),
        patch.object(update.shutil, "which", return_value="/usr/local/bin/uvx"),
        patch.object(update, "_can_connect_socket", return_value=False),
    ):
        res = update.run_update(
            install_kind="uvx",
            home=tmp_path / "empty-home",
            socket_path=str(tmp_path / "fmu.sock"),
            cache_path=cache_path,
        )

    assert res["ok"] is True
    assert res.get("action_required") is None
    assert res["install_kind"] == "uvx"
    assert res["version"] == "0.9.1"
    assert not cache_path.exists()
    assert commands_seen[0] == [
        "/usr/local/bin/uvx",
        "--refresh-package",
        "faster-mac-use",
        "--from",
        "faster-mac-use",
        "fmu",
        "--version",
    ]
    assert res["steps"][0]["step"] == "uvx_refresh"
    assert res["mcp_reload_hint"] == update.MCP_RELOAD_HINT
    assert res["chrome_extension_hint"] == update.CHROME_EXTENSION_HINT


@pytest.mark.parametrize(
    ("kind", "expected_step", "expected_subcmd"),
    [
        ("uv_tool", "uv_tool_upgrade", ["tool", "upgrade", "faster-mac-use"]),
        ("homebrew", "brew_upgrade", ["upgrade", "faster-mac-use"]),
        ("pipx", "pipx_upgrade", ["upgrade", "faster-mac-use"]),
        ("pip", "pip_upgrade", ["-m", "pip", "install", "-U", "faster-mac-use"]),
    ],
)
def test_run_update_package_managers_resync_and_cache_clear(
    tmp_path: Path, kind: str, expected_step: str, expected_subcmd: list[str]
) -> None:
    fake_home = tmp_path / "home"
    ag_dir = fake_home / ".gemini" / "config" / "plugins" / "faster-mac-use"
    ag_dir.mkdir(parents=True)
    (ag_dir / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"faster-mac-use": {"command": "fmu", "args": ["mcp"]}}}),
        encoding="utf-8",
    )
    shared_skill = fake_home / ".agents" / "skills" / "browser-routing" / "SKILL.md"
    shared_skill.parent.mkdir(parents=True)
    shared_skill.write_text("# skill\n", encoding="utf-8")

    cache_path = tmp_path / "update-check.json"
    cache_path.write_text(json.dumps({"latest_version": "9.9.9"}), encoding="utf-8")

    commands_seen: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> tuple[int, str, str]:
        commands_seen.append(cmd)
        if any("from fmu import __version__" in part for part in cmd):
            return 0, "0.6.0", ""
        return 0, "ok", ""

    with (
        patch.object(update, "_run_subprocess", side_effect=fake_run),
        patch.object(update, "_can_connect_socket", return_value=False),
    ):
        res = update.run_update(
            install_kind=kind,
            home=fake_home,
            socket_path=str(tmp_path / "fmu-runtime.sock"),
            cache_path=cache_path,
        )

    assert res["ok"] is True
    assert res["version"] == "0.6.0"
    assert not cache_path.exists()
    assert res["mcp_reload_hint"] == update.MCP_RELOAD_HINT
    assert res["chrome_extension_hint"] == update.CHROME_EXTENSION_HINT

    # Verify the upgrade command was invoked
    assert commands_seen[0][-len(expected_subcmd) :] == expected_subcmd
    step_names = [s["step"] for s in res["steps"]]
    assert expected_step in step_names
    assert "resync_setup" in step_names
    assert "daemon_restart" in step_names

    # Verify --antigravity --use-installed-bin and --skill-only were both resynced
    setup_cmds = [c for c in commands_seen if any("run_setup" in part for part in c)]
    assert len(setup_cmds) == 2
    assert "--antigravity" in setup_cmds[0]
    assert "--use-installed-bin" in setup_cmds[0]
    assert "--skill-only" in setup_cmds[1]


def test_run_update_git_checkout_and_no_setup(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "uv.lock").write_text("", encoding="utf-8")
    commands_seen: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> tuple[int, str, str]:
        commands_seen.append(cmd)
        if any("from fmu import __version__" in part for part in cmd):
            return 0, __version__, ""
        return 0, "ok", ""

    with (
        patch.object(update, "_run_subprocess", side_effect=fake_run),
        patch.object(update.shutil, "which", return_value="/usr/local/bin/uv"),
        patch.object(update, "_can_connect_socket", return_value=False),
    ):
        res = update.run_update(
            install_kind="git",
            repo_dir=repo,
            resync_setup=False,
            home=tmp_path / "empty-home",
            socket_path=str(tmp_path / "fmu.sock"),
            cache_path=tmp_path / "cache.json",
        )

    assert res["ok"] is True
    assert commands_seen[0] == ["git", "-C", str(repo.resolve()), "pull", "--ff-only"]
    assert commands_seen[1] == ["/usr/local/bin/uv", "--directory", str(repo.resolve()), "sync"]
    assert [s["step"] for s in res["steps"]] == ["git_pull", "uv_sync", "daemon_restart"]


def test_run_update_git_pull_failure_aborts_cleanly(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    with patch.object(update, "_run_subprocess", return_value=(1, "", "Not possible to fast-forward")):
        res = update.run_update(install_kind="git", repo_dir=repo, cache_path=tmp_path / "c.json")
    assert res["ok"] is False
    assert "fast-forward" in res["error"]
    assert len(res["steps"]) == 1
    assert res["steps"][0]["step"] == "git_pull"


def test_run_update_restarts_active_warm_daemon(tmp_path: Path) -> None:
    sock_path = str(tmp_path / "fmu-runtime.sock")
    fake_sock = MagicMock()
    fake_sock.recv.return_value = b"# fmu daemon stopped\n"
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None

    # First check active (True), then wait-for-stop sees False, then wait-for-ready sees True
    connect_states = iter([True, False, True])

    with (
        patch.object(update, "_can_connect_socket", side_effect=lambda _s: next(connect_states)),
        patch.object(update.socket, "socket", return_value=fake_sock),
        patch.object(update.subprocess, "Popen", return_value=fake_proc) as mock_popen,
    ):
        step = update._restart_warm_daemon(sock_path)

    assert step["ok"] is True
    assert step["restarted"] is True
    fake_sock.sendall.assert_called_once_with(b'{"shutdown_daemon": true}\n')
    mock_popen.assert_called_once()
    popen_cmd = mock_popen.call_args.args[0]
    assert "--daemon" in popen_cmd
    assert sock_path in popen_cmd


def test_cli_update_check_json_and_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_result = {
        "ok": True,
        "check_only": True,
        "current_version": "0.5.10",
        "latest_version": "0.6.0",
        "update_available": True,
        "install_kind": "uv_tool",
        "upgrade_command": "uv tool upgrade faster-mac-use",
        "mcp_reload_hint": update.MCP_RELOAD_HINT,
        "chrome_extension_hint": update.CHROME_EXTENSION_HINT,
        "update": {"update_available": True, "latest_version": "0.6.0"},
        "steps": [],
    }
    with patch.object(update, "run_update", return_value=fake_result) as mock_upd:
        monkeypatch.setattr(sys, "argv", ["fmu", "update", "--check", "--json", "--no-setup"])
        cli.main()
    mock_upd.assert_called_once_with(check_only=True, resync_setup=False)
    out, err = capsys.readouterr()
    assert err == ""
    parsed = json.loads(out)
    assert parsed["update_available"] is True
    assert parsed["latest_version"] == "0.6.0"

    with patch.object(update, "run_update", return_value=fake_result):
        monkeypatch.setattr(sys, "argv", ["fmu", "update", "--check"])
        cli.main()
    out2, err2 = capsys.readouterr()
    assert err2 == ""
    assert "Update available: faster-mac-use v0.5.10 -> v0.6.0" in out2
    assert "uv tool upgrade faster-mac-use" in out2


def test_cli_status_includes_structured_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache_path = Path(tmp_path / "cache" / "update-check.json")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps({"latest_version": "9.9.9", "checked_ts": 1_700_000_000.0, "checked_at": "2026-12-01T00:00:00Z"}),
        encoding="utf-8",
    )

    with (
        patch("fmu.mac_engine.get_menubar_status", return_value='# fmu-menubar state="idle" title="fmu Idle" stopped=false'),
        patch.object(cli, "can_connect_runtime_daemon", return_value=False),
    ):
        monkeypatch.setattr(sys, "argv", ["fmu", "status", "--json"])
        cli.main()
        out_json, err_json = capsys.readouterr()
        assert err_json == ""
        data = json.loads(out_json)
        assert data["version"] == __version__
        assert data["update"]["latest_version"] == "9.9.9"
        assert data["update"]["update_available"] is True

        monkeypatch.setattr(sys, "argv", ["fmu", "--status"])
        cli.main()
        out_txt, err_txt = capsys.readouterr()
        assert err_txt == ""
        assert "# fmu-menubar" in out_txt
        assert '# fmu-update current="' in out_txt
        assert 'latest="9.9.9"' in out_txt
        assert "available=true" in out_txt

    # Text status marked version notified
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved.get("last_notified_version") == "9.9.9"


def test_tty_stderr_notice_and_suppression(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps({"latest_version": "9.9.9", "checked_ts": 9_999_999_999.0}),
        encoding="utf-8",
    )

    # Interactive TTY stderr -> prints concise notice to stderr and marks notified
    monkeypatch.setattr(sys, "argv", ["fmu", "--version"])
    with patch.object(sys.stderr, "isatty", return_value=True):
        cli.main()
    out, err = capsys.readouterr()
    assert f"faster-mac-use {__version__}" in out
    assert "Update available:" not in out
    assert f"Update available: faster-mac-use v{__version__} -> v9.9.9" in err

    # Second run immediately after -> snoozed (no duplicate notice)
    with patch.object(sys.stderr, "isatty", return_value=True):
        cli.main()
    out2, err2 = capsys.readouterr()
    assert f"faster-mac-use {__version__}" in out2
    assert err2 == ""

    # Reset snooze, verify non-TTY suppresses notice
    cache_path.write_text(
        json.dumps({"latest_version": "9.9.9", "checked_ts": 9_999_999_999.0}),
        encoding="utf-8",
    )
    with patch.object(sys.stderr, "isatty", return_value=False):
        cli.main()
    _, err3 = capsys.readouterr()
    assert err3 == ""

    # Verify --json suppresses notice even on TTY
    assert cli._should_emit_tty_update_notice(["fmu", "--perf", "--json"]) is False
    assert cli._should_emit_tty_update_notice(["fmu", "mcp"]) is False
    assert cli._should_emit_tty_update_notice(["fmu", "update"]) is False


def test_mcp_initialize_instructions_when_update_available(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps({"latest_version": "9.9.9", "checked_ts": 9_999_999_999.0}),
        encoding="utf-8",
    )

    init_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
    fake_in = io.StringIO(init_req)
    fake_out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", fake_in)
    monkeypatch.setattr(sys, "stdout", fake_out)

    with patch.object(update, "_fetch_url_text", side_effect=AssertionError("must not call network")):
        cli.serve_mcp()

    replies = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
    assert len(replies) == 1
    result = replies[0]["result"]
    assert result["serverInfo"]["version"] == __version__
    assert "instructions" in result
    assert "v9.9.9" in result["instructions"]
    assert update.MCP_RELOAD_HINT in result["instructions"]

    # When already up to date -> no instructions field
    cache_path.write_text(
        json.dumps({"latest_version": __version__, "checked_ts": 9_999_999_999.0}),
        encoding="utf-8",
    )
    fake_in2 = io.StringIO(init_req)
    fake_out2 = io.StringIO()
    monkeypatch.setattr(sys, "stdin", fake_in2)
    monkeypatch.setattr(sys, "stdout", fake_out2)
    cli.serve_mcp()
    replies2 = [json.loads(line) for line in fake_out2.getvalue().splitlines() if line.strip()]
    assert len(replies2) == 1
    assert "instructions" not in replies2[0]["result"]


def test_fetch_url_text_handles_http_status_and_errors() -> None:
    import urllib.error
    import urllib.request

    class _FakeResp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    with patch.object(urllib.request, "urlopen", return_value=_FakeResp(200, b'{"info":{"version":"1.0.0"}}')):
        assert update._fetch_url_text("https://example.invalid/pypi.json") == '{"info":{"version":"1.0.0"}}'

    with patch.object(urllib.request, "urlopen", return_value=_FakeResp(503, b"unavailable")):
        assert update._fetch_url_text("https://example.invalid/pypi.json") is None

    with patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")):
        assert update._fetch_url_text("https://example.invalid/pypi.json") is None


def test_resync_setup_dsh_and_empty_home(tmp_path: Path) -> None:
    # No installed targets -> skipped cleanly
    empty_home = tmp_path / "empty"
    empty_home.mkdir()
    with patch.object(update, "_run_subprocess") as mock_sub:
        step = update._resync_installed_setup(empty_home)
    mock_sub.assert_not_called()
    assert step["ok"] is True
    assert step["skipped"] is True

    # DSH + shared skill -> single --dsh --use-installed-bin call (no redundant --skill-only)
    dsh_home = tmp_path / "dsh-home"
    patch_file = dsh_home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    patch_file.parent.mkdir(parents=True)
    patch_file.write_text('serverName: "faster-mac-use"\ncommand: "fmu"\n', encoding="utf-8")
    shared = dsh_home / ".agents" / "skills" / "browser-routing" / "SKILL.md"
    shared.parent.mkdir(parents=True)
    shared.write_text("# skill\n", encoding="utf-8")

    seen: list[list[str]] = []
    with patch.object(update, "_run_subprocess", side_effect=lambda cmd, **_kw: (seen.append(cmd) or (0, "ok", ""))):
        step2 = update._resync_installed_setup(dsh_home)
    assert step2["ok"] is True
    assert len(seen) == 1
    assert "--dsh" in seen[0]
    assert "--use-installed-bin" in seen[0]


def test_cli_update_uvx_success_and_failure_exit_codes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # uvx refresh succeeds -> exit 0 and reports updated version
    with (
        patch.object(
            update,
            "_run_subprocess",
            return_value=(0, "faster-mac-use 0.9.5\n", ""),
        ),
        patch.object(update, "detect_install_kind", return_value="uvx"),
        patch.object(update, "_can_connect_socket", return_value=False),
        patch.object(update.Path, "home", return_value=tmp_path / "empty-home"),
    ):
        monkeypatch.setattr(sys, "argv", ["fmu", "update"])
        cli.main()
    out, err = capsys.readouterr()
    assert err == ""
    assert "faster-mac-use updated — v0.9.5 (uvx)" in out
    assert "uvx_refresh: OK" in out
    assert "Next:" in out

    # Failure -> exit 1 and stderr message
    fail_res = {
        "ok": False,
        "error": "brew upgrade failed",
        "install_kind": "homebrew",
        "steps": [{"step": "brew_upgrade", "ok": False}],
    }
    with patch.object(update, "run_update", return_value=fail_res):
        monkeypatch.setattr(sys, "argv", ["fmu", "update"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
    assert exc.value.code == 1
    out_f, err_f = capsys.readouterr()
    assert "Update failed: brew upgrade failed" in err_f
    assert "brew_upgrade: FAILED" in out_f


def test_corrupted_cache_recovers_gracefully(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("{not valid json", encoding="utf-8")

    st = update.get_update_status(cached_only=True, cache_path=cache_path, install_kind="pip")
    assert st.latest_version is None
    assert st.update_available is False
    assert st.should_notify is False


@pytest.mark.parametrize(
    "env_var",
    ["FMU_NO_AUTO_UPDATE", "DISABLE_AUTOUPDATER", "FMU_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"],
)
def test_auto_update_opt_out_env_vars_and_pytest_guard(
    monkeypatch: pytest.MonkeyPatch, env_var: str
) -> None:
    assert update.is_auto_update_disabled() is True
    assert update.is_auto_update_disabled(allow_in_tests=True) is False
    monkeypatch.setenv(env_var, "1")
    assert update.is_auto_update_disabled(allow_in_tests=True) is True


def test_is_auto_updatable_install_kind_and_package_manager_guards(tmp_path: Path) -> None:
    assert update.is_auto_updatable_install_kind("uvx") is True
    assert update.is_auto_updatable_install_kind("uv_tool") is True
    assert update.is_auto_updatable_install_kind("pipx") is True
    assert update.is_auto_updatable_install_kind("git") is False
    assert update.is_auto_updatable_install_kind("homebrew") is False

    # Linuxbrew and /usr/local/Cellar detection
    linuxbrew_pkg = Path("/home/linuxbrew/.linuxbrew/Cellar/faster-mac-use/0.5.14/libexec/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=linuxbrew_pkg,
            executable="/home/linuxbrew/.linuxbrew/Cellar/faster-mac-use/0.5.14/libexec/bin/python",
            sys_prefix="/home/linuxbrew/.linuxbrew/Cellar/faster-mac-use/0.5.14/libexec",
        )
        == "homebrew"
    )
    intel_brew = Path("/usr/local/Cellar/faster-mac-use/0.5.14/libexec/fmu/update.py")
    assert (
        update.detect_install_kind(
            package_file=intel_brew,
            executable="/usr/local/Cellar/faster-mac-use/0.5.14/libexec/bin/python",
            sys_prefix="/usr/local/Cellar/faster-mac-use/0.5.14/libexec",
        )
        == "homebrew"
    )

    # Writable pip prefix -> allowed
    venv_dir = tmp_path / "venv"
    site_pkg = venv_dir / "lib" / "python3.12" / "site-packages" / "fmu" / "update.py"
    site_pkg.parent.mkdir(parents=True)
    site_pkg.write_text("", encoding="utf-8")
    exe_file = venv_dir / "bin" / "python"
    exe_file.parent.mkdir(parents=True)
    exe_file.write_text("", encoding="utf-8")
    assert update.is_auto_updatable_install_kind("pip", package_file=site_pkg, executable=str(exe_file)) is True

    # Non-writable pip prefix -> blocked
    with patch.object(update.os, "access", return_value=False):
        assert update.is_auto_updatable_install_kind("pip", package_file=site_pkg, executable=str(exe_file)) is False

    # PEP 668 EXTERNALLY-MANAGED -> blocked
    (venv_dir / "lib" / "python3.12" / "EXTERNALLY-MANAGED").write_text("", encoding="utf-8")
    assert update.is_auto_updatable_install_kind("pip", package_file=site_pkg, executable=str(exe_file)) is False


def test_atomic_lockfile_and_stale_lock_recovery(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    lock_path = update.get_auto_update_lock_path(cache_path)
    clock = [1_700_000_000.0]

    assert update._acquire_auto_update_lock(lock_path, now_ts=clock[0]) is True
    assert lock_path.is_file()

    # Second concurrent attempt fails while fresh (<15 min)
    clock[0] += update.AUTO_UPDATE_LOCK_STALE_SECONDS - 10
    assert update._acquire_auto_update_lock(lock_path, now_ts=clock[0]) is False

    # Past 15 min -> stale lock recovered atomically
    clock[0] += 20
    assert update._acquire_auto_update_lock(lock_path, now_ts=clock[0]) is True
    assert lock_path.is_file()

    update._release_auto_update_lock(lock_path)
    assert not lock_path.exists()


def test_maybe_trigger_auto_update_detached_spawn_cooldown_and_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True)
    clock = [1_700_000_000.0]
    status_v1 = update.UpdateStatus(
        current_version="0.5.14",
        latest_version="0.5.15",
        update_available=True,
        install_kind="uvx",
    )

    # 1. Blocked on git and homebrew
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                update.UpdateStatus(current_version="0.5.14", latest_version="0.5.15", update_available=True, install_kind="git"),
                allow_in_tests=True,
                cache_path=cache_path,
                now_fn=lambda: clock[0],
            )
            is False
        )
        assert (
            update.maybe_trigger_auto_update(
                update.UpdateStatus(current_version="0.5.14", latest_version="0.5.15", update_available=True, install_kind="homebrew"),
                allow_in_tests=True,
                cache_path=cache_path,
                now_fn=lambda: clock[0],
            )
            is False
        )
    mock_popen.assert_not_called()

    # 2. Blocked when opt-out env set
    monkeypatch.setenv("DISABLE_AUTOUPDATER", "1")
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                status_v1, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
            )
            is False
        )
    mock_popen.assert_not_called()
    monkeypatch.delenv("DISABLE_AUTOUPDATER")

    # 3. Spawns detached background worker with anti-recursion env
    with patch.object(update.subprocess, "Popen") as mock_popen:
        triggered = update.maybe_trigger_auto_update(
            status_v1, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
        )
    assert triggered is True
    mock_popen.assert_called_once()
    args, kwargs = mock_popen.call_args
    assert args[0] == [sys.executable, "-m", "fmu.update", "--background-apply"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
    if os.name != "nt":
        assert kwargs["start_new_session"] is True
    child_env = kwargs["env"]
    assert child_env["FMU_NO_AUTO_UPDATE"] == "1"
    assert child_env["FMU_NO_UPDATE_CHECK"] == "1"
    assert child_env["DISABLE_AUTOUPDATER"] == "1"

    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved["auto_update_attempted_version"] == "0.5.15"
    assert saved["auto_update_attempted_ts"] == clock[0]

    # 4. Within 6h cooldown for same version -> skipped
    clock[0] += update.AUTO_UPDATE_RETRY_COOLDOWN_SECONDS - 30
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                status_v1, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
            )
            is False
        )
    mock_popen.assert_not_called()

    # 5. Fresh lock blocks even after 6h cooldown
    clock[0] += 60
    lock_path = update.get_auto_update_lock_path(cache_path)
    assert update._acquire_auto_update_lock(lock_path, now_ts=clock[0]) is True
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                status_v1, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
            )
            is False
        )
    mock_popen.assert_not_called()

    # 6. Stale lock (>15m) allows spawn again
    clock[0] += update.AUTO_UPDATE_LOCK_STALE_SECONDS + 5
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                status_v1, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
            )
            is True
        )
    mock_popen.assert_called_once()
    update._release_auto_update_lock(lock_path)

    # 7. Newer version bypasses previous version's cooldown
    status_v2 = update.UpdateStatus(
        current_version="0.5.14",
        latest_version="0.5.16",
        update_available=True,
        install_kind="uvx",
    )
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                status_v2, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
            )
            is True
        )
    mock_popen.assert_called_once()

    # 8. Already auto_updated_to >= latest_version -> skipped
    cache_path.write_text(
        json.dumps({"latest_version": "0.5.16", "auto_updated_to": "0.5.16"}),
        encoding="utf-8",
    )
    with patch.object(update.subprocess, "Popen") as mock_popen:
        assert (
            update.maybe_trigger_auto_update(
                status_v2, allow_in_tests=True, cache_path=cache_path, now_fn=lambda: clock[0]
            )
            is False
        )
    mock_popen.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "expected_subcmd", "stdout_text", "expected_ver"),
    [
        (
            "uvx",
            ["--refresh-package", "faster-mac-use", "--from", "faster-mac-use", "fmu", "--version"],
            "faster-mac-use 0.9.2\n",
            "0.9.2",
        ),
        ("uv_tool", ["tool", "upgrade", "faster-mac-use"], "Updated faster-mac-use\n", "0.9.2"),
        ("pipx", ["upgrade", "faster-mac-use"], "upgraded package faster-mac-use\n", "0.9.2"),
        (
            "pip",
            ["-m", "pip", "install", "--upgrade", "--quiet", "faster-mac-use"],
            "",
            "0.9.2",
        ),
    ],
)
def test_run_background_auto_update_success_failure_and_lock(
    tmp_path: Path, kind: str, expected_subcmd: list[str], stdout_text: str, expected_ver: str
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps({"latest_version": "0.9.2", "auto_update_error": "old error"}),
        encoding="utf-8",
    )

    venv_dir = tmp_path / "venv"
    site_pkg = venv_dir / "lib" / "python3.12" / "site-packages" / "fmu" / "update.py"
    site_pkg.parent.mkdir(parents=True)
    site_pkg.write_text("", encoding="utf-8")
    exe_file = venv_dir / "bin" / "python"
    exe_file.parent.mkdir(parents=True)
    exe_file.write_text("", encoding="utf-8")

    commands_seen: list[list[str]] = []
    envs_seen: list[dict[str, str] | None] = []

    def fake_run(cmd: list[str], **kwargs: object) -> tuple[int, str, str]:
        commands_seen.append(cmd)
        envs_seen.append(kwargs.get("env"))  # type: ignore[arg-type]
        return 0, stdout_text, ""

    with patch.object(update, "_run_subprocess", side_effect=fake_run):
        res = update.run_background_auto_update(
            cache_path=cache_path,
            install_kind=kind,
            package_file=site_pkg,
            executable=str(exe_file),
            now_fn=lambda: 1_700_000_000.0,
        )

    assert res["ok"] is True
    assert res["auto_updated_to"] == expected_ver
    assert commands_seen[0][-len(expected_subcmd) :] == expected_subcmd
    assert envs_seen[0] is not None
    assert envs_seen[0]["FMU_NO_AUTO_UPDATE"] == "1"
    assert envs_seen[0]["DISABLE_AUTOUPDATER"] == "1"
    assert not update.get_auto_update_lock_path(cache_path).exists()

    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved["auto_updated_to"] == expected_ver
    assert "auto_update_error" not in saved

    # Failure records auto_update_error + keeps attempt timestamp + releases lock
    with patch.object(update, "_run_subprocess", return_value=(1, "", "network timeout")):
        res_fail = update.run_background_auto_update(
            cache_path=cache_path,
            install_kind=kind,
            package_file=site_pkg,
            executable=str(exe_file),
            target_version="0.9.3",
            now_fn=lambda: 1_700_000_500.0,
        )
    assert res_fail["ok"] is False
    assert "network timeout" in res_fail["error"]
    assert not update.get_auto_update_lock_path(cache_path).exists()
    saved_fail = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved_fail["auto_update_error"] == "network timeout"
    assert saved_fail["auto_update_attempted_version"] == "0.9.3"
    assert saved_fail["auto_update_attempted_ts"] == 1_700_000_500.0


def test_run_background_auto_update_skips_when_locked_or_non_updatable_and_main_entry(
    tmp_path: Path,
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    lock_path = update.get_auto_update_lock_path(cache_path)
    clock = [1_700_000_000.0]

    assert update.run_background_auto_update(cache_path=cache_path, install_kind="git")["skipped"] is True
    assert update.run_background_auto_update(cache_path=cache_path, install_kind="homebrew")["skipped"] is True

    assert update._acquire_auto_update_lock(lock_path, now_ts=clock[0]) is True
    with patch.object(update, "_run_subprocess") as mock_sub:
        res_locked = update.run_background_auto_update(
            cache_path=cache_path,
            install_kind="uvx",
            now_fn=lambda: clock[0] + 10,
        )
    assert res_locked["skipped"] is True
    assert res_locked["reason"] == "locked"
    mock_sub.assert_not_called()

    # Stale lock (>15m) recovers cleanly
    with patch.object(update, "_run_subprocess", return_value=(0, "faster-mac-use 0.9.9\n", "")) as mock_sub:
        res_stale = update.run_background_auto_update(
            cache_path=cache_path,
            install_kind="uvx",
            now_fn=lambda: clock[0] + update.AUTO_UPDATE_LOCK_STALE_SECONDS + 10,
        )
    assert res_stale["ok"] is True
    assert res_stale["auto_updated_to"] == "0.9.9"
    mock_sub.assert_called_once()

    # Module CLI entrypoint --background-apply
    with patch.object(update, "run_background_auto_update", return_value={"ok": True}) as mock_bg:
        assert update._main(["--background-apply"]) == 0
    mock_bg.assert_called_once()


def test_maybe_sync_installed_setup_on_version_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    fake_home = tmp_path / "home"
    ag_dir = fake_home / ".gemini" / "config" / "plugins" / "faster-mac-use"
    ag_dir.mkdir(parents=True)
    shared_skill = fake_home / ".agents" / "skills" / "browser-routing" / "SKILL.md"
    shared_skill.parent.mkdir(parents=True)
    shared_skill.write_text("# old skill\n", encoding="utf-8")

    # Skips on git checkout
    with patch.object(update, "_resync_installed_setup") as mock_sync:
        assert (
            update.maybe_sync_installed_setup_on_version_change(
                allow_in_tests=True,
                cache_path=cache_path,
                home=fake_home,
                install_kind="git",
                current_version="0.6.0",
            )
            is False
        )
    mock_sync.assert_not_called()

    # Skips when auto-update disabled
    monkeypatch.setenv("FMU_NO_AUTO_UPDATE", "1")
    with patch.object(update, "_resync_installed_setup") as mock_sync:
        assert (
            update.maybe_sync_installed_setup_on_version_change(
                allow_in_tests=True,
                cache_path=cache_path,
                home=fake_home,
                install_kind="uvx",
                current_version="0.6.0",
            )
            is False
        )
    mock_sync.assert_not_called()
    monkeypatch.delenv("FMU_NO_AUTO_UPDATE")

    # First run on new version refreshes existing installed targets only and stamps synced_setup_version
    seen_cmds: list[list[str]] = []
    with patch.object(
        update, "_run_subprocess", side_effect=lambda cmd, **_kw: (seen_cmds.append(cmd) or (0, "ok", ""))
    ):
        synced = update.maybe_sync_installed_setup_on_version_change(
            allow_in_tests=True,
            cache_path=cache_path,
            home=fake_home,
            install_kind="uvx",
            current_version="0.6.0",
        )
    assert synced is True
    assert len(seen_cmds) == 2
    assert "--antigravity" in seen_cmds[0]
    assert "--claude" not in seen_cmds[0]
    assert "--skill-only" in seen_cmds[1]
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    assert saved["synced_setup_version"] == "0.6.0"

    # Steady-state same version -> immediate no-op without scanning or spawning subprocess
    with patch.object(update, "_resync_installed_setup") as mock_sync:
        assert (
            update.maybe_sync_installed_setup_on_version_change(
                allow_in_tests=True,
                cache_path=cache_path,
                home=fake_home,
                install_kind="uvx",
                current_version="0.6.0",
            )
            is False
        )
    mock_sync.assert_not_called()

    # Empty home -> never installs new targets, still stamps version
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    empty_cache = tmp_path / "cache" / "empty-update-check.json"
    with patch.object(update, "_run_subprocess") as mock_sub:
        assert (
            update.maybe_sync_installed_setup_on_version_change(
                allow_in_tests=True,
                cache_path=empty_cache,
                home=empty_home,
                install_kind="uvx",
                current_version="0.6.1",
            )
            is False
        )
    mock_sub.assert_not_called()
    assert json.loads(empty_cache.read_text(encoding="utf-8"))["synced_setup_version"] == "0.6.1"
    assert not (empty_home / ".agents").exists()


def test_mcp_initialize_auto_updated_instructions_sync_and_bg_trigger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(
            {
                "latest_version": "9.9.9",
                "auto_updated_to": "9.9.9",
                "synced_setup_version": __version__,
                "checked_ts": 9_999_999_999.0,
            }
        ),
        encoding="utf-8",
    )

    init_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
    fake_in = io.StringIO(init_req)
    fake_out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", fake_in)
    monkeypatch.setattr(sys, "stdout", fake_out)

    triggered_event = threading.Event()
    triggered_versions: list[str | None] = []

    def fake_trigger(status: update.UpdateStatus | None = None, **_kw: object) -> bool:
        triggered_versions.append(status.latest_version if status else None)
        triggered_event.set()
        return True

    with (
        patch.object(update, "maybe_sync_installed_setup_on_version_change", return_value=False) as mock_sync,
        patch.object(update, "is_update_check_disabled", return_value=False),
        patch.object(update, "maybe_trigger_auto_update", side_effect=fake_trigger),
        patch.object(update, "_fetch_url_text", side_effect=AssertionError("must not call network")),
    ):
        cli.serve_mcp()
        assert triggered_event.wait(timeout=2.0)

    mock_sync.assert_called_once()
    assert "9.9.9" in triggered_versions

    # stdout must contain strictly valid JSON-RPC (zero stray output)
    replies = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
    assert len(replies) == 1
    result = replies[0]["result"]
    assert "auto-updated to v9.9.9 in the background" in result["instructions"]
    assert update.MCP_RELOAD_HINT in result["instructions"]


def test_update_status_exposes_auto_update_fields_and_tty_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cache_path = tmp_path / "cache" / "update-check.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(
            {
                "latest_version": "9.9.9",
                "auto_updated_to": "9.9.9",
                "synced_setup_version": __version__,
                "checked_ts": 9_999_999_999.0,
            }
        ),
        encoding="utf-8",
    )

    st = update.get_update_status(
        cached_only=True,
        allow_in_tests=True,
        cache_path=cache_path,
        install_kind="uvx",
    )
    d = st.to_dict()
    assert d["auto_update_enabled"] is True
    assert d["auto_updated_to"] == "9.9.9"
    assert d["synced_setup_version"] == __version__

    monkeypatch.setattr(sys, "argv", ["fmu", "--version"])
    with patch.object(sys.stderr, "isatty", return_value=True):
        cli.main()
    out, err = capsys.readouterr()
    assert f"faster-mac-use {__version__}" in out
    assert f"Auto-updated: faster-mac-use v{__version__} -> v9.9.9 in background" in err


def test_claude_plugin_manifests_valid_and_offline_safe() -> None:
    plugin_path = ROOT / ".claude-plugin" / "plugin.json"
    marketplace_path = ROOT / ".claude-plugin" / "marketplace.json"
    assert plugin_path.is_file()
    assert marketplace_path.is_file()

    plugin = json.loads(plugin_path.read_text(encoding="utf-8"))
    marketplace = json.loads(marketplace_path.read_text(encoding="utf-8"))

    assert plugin["name"] == "faster-mac-use"
    assert plugin["version"] == __version__
    assert plugin["mcpServers"]["faster-mac-use"] == {
        "command": "uvx",
        "args": ["--from", "faster-mac-use", "fmu", "mcp"],
    }
    assert "@latest" not in json.dumps(plugin["mcpServers"])
    for skill_rel in plugin["skills"]:
        assert (ROOT / skill_rel / "SKILL.md").is_file()

    assert marketplace["name"] == "faster-mac-use"
    assert marketplace["plugins"][0]["name"] == "faster-mac-use"
    assert marketplace["plugins"][0]["version"] == __version__
    assert marketplace["plugins"][0]["source"] == "./"

