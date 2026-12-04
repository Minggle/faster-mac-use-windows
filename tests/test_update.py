# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Unit tests for fmu auto-update check, install detection, CLI, and MCP integration."""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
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
        "NO_UPDATE_NOTIFIER",
        "CI",
        "FMU_VERSION_CHECK_URL",
        "UV_CACHE_DIR",
        "UV_TOOL_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("FMU_CACHE_DIR", str(tmp_path / "cache"))


# ---------------------------------------------------------------------------
# Version & payload parsing
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Cache TTL, fallback URL, failure backoff, 24h snooze, and opt-out env vars
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Install-kind detection & upgrade commands
# ---------------------------------------------------------------------------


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
    assert update.format_upgrade_command("uvx") == "uvx --refresh --from faster-mac-use@latest fmu --version"

    # 3. uv_tool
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

    # 4. homebrew Cellar / opt/homebrew formula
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

    # 5. pipx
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


# ---------------------------------------------------------------------------
# run_update flows (mocked subprocess & socket — zero real network calls)
# ---------------------------------------------------------------------------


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


def test_run_update_uvx_returns_refresh_command_cleanly() -> None:
    with patch.object(update, "_run_subprocess") as mock_sub:
        res = update.run_update(install_kind="uvx")
    mock_sub.assert_not_called()
    assert res["ok"] is True
    assert res["action_required"] is True
    assert res["install_kind"] == "uvx"
    assert "--refresh" in res["upgrade_command"]
    assert "faster-mac-use@latest" in res["upgrade_command"]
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


# ---------------------------------------------------------------------------
# CLI & MCP integration
# ---------------------------------------------------------------------------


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

    with patch.object(update.urllib.request, "urlopen", return_value=_FakeResp(200, b'{"info":{"version":"1.0.0"}}')):
        assert update._fetch_url_text("https://example.invalid/pypi.json") == '{"info":{"version":"1.0.0"}}'

    with patch.object(update.urllib.request, "urlopen", return_value=_FakeResp(503, b"unavailable")):
        assert update._fetch_url_text("https://example.invalid/pypi.json") is None

    with patch.object(update.urllib.request, "urlopen", side_effect=urllib.error.URLError("offline")):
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
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # uvx action_required -> exit 0
    with patch.object(update, "_run_subprocess"):
        with patch.object(update, "detect_install_kind", return_value="uvx"):
            monkeypatch.setattr(sys, "argv", ["fmu", "update"])
            cli.main()
    out, err = capsys.readouterr()
    assert err == ""
    assert "uvx --refresh --from faster-mac-use@latest fmu --version" in out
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

