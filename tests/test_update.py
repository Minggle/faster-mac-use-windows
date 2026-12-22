# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Offline tests for explicit upgrades and cached CLI/MCP hints."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from fmu import __version__, cli, update

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("FMU_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI", "UV_CACHE_DIR", "UV_TOOL_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("FMU_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("FMU_VERSION_CHECK_URL", (tmp_path / "release.json").as_uri())


def release(tmp_path: Path, version: str) -> None:
    (tmp_path / "release.json").write_text(json.dumps({"info": {"version": version}}))


@pytest.mark.parametrize("version, newer", [("9.9.9", True), (__version__, False), ("0.9.10", False)])
def test_explicit_check_and_cached_hint(tmp_path: Path, version: str, newer: bool) -> None:
    release(tmp_path, version)
    with patch.object(subprocess, "run") as run:
        result = update.run_update(check_only=True)
        run.assert_not_called()
    assert result["ok"] and result["check_only"] and result["steps"] == []
    assert result["current_version"] == __version__
    assert result["latest_version"] == version
    assert result["update_available"] is newer
    assert bool(update.update_hint()) is newer
    assert "pull --ff-only" in result["upgrade_command"]
    assert result["update"]["checked_at"]


def test_check_refreshes_and_reports_failure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    release(tmp_path, "9.9.9")
    assert cli._run_update_cli(["--check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["update_available"]
    (tmp_path / "release.json").write_text("not json")
    assert cli._run_update_cli(["--check"]) == 1
    assert "could not check" in capsys.readouterr().out
    assert "9.9.9" in (update.update_hint() or "")
    release(tmp_path, __version__)
    assert cli._run_update_cli(["--check"]) == 0
    assert "up to date" in capsys.readouterr().out
    assert not update.update_hint()


@pytest.mark.parametrize("bad", ["not json", "null", "{}", '{"latest_version": "abc"}', '{"latest_version": 7}'])
def test_bad_cache_is_quiet(tmp_path: Path, bad: str) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "update-check.json").write_text(bad)
    assert update.update_hint() is None


@pytest.mark.parametrize("key", ["FMU_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI"])
def test_opt_out_still_allows_explicit_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    release(tmp_path, "9.9.9")
    monkeypatch.setenv(key, "1")
    assert update.run_update(check_only=True)["update_available"]
    assert update.update_hint() is None
    with patch.object(update, "_check_release") as check:
        assert update.get_update_status()["latest_version"] is None
        check.assert_not_called()


def test_cli_and_mcp_only_read_cached_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    release(tmp_path, "9.9.9")
    update.run_update(check_only=True)
    monkeypatch.setattr(sys, "argv", ["fmu", "--version"])
    with (
        patch.object(update, "_check_release") as check,
        patch.object(subprocess, "run") as run,
        patch.object(subprocess, "Popen") as spawn,
    ):
        with patch.object(sys.stderr, "isatty", return_value=True):
            cli.main()
            assert not cli._should_emit_tty_update_notice(["fmu", "--perf", "--json"])
            assert not cli._should_emit_tty_update_notice(["fmu", "update"])
        out, err = capsys.readouterr()
        assert f"faster-mac-use {__version__}" in out
        assert "9.9.9" in err and "fmu update" in err
        with patch.object(sys.stderr, "isatty", return_value=False):
            cli.main()
        assert capsys.readouterr().err == ""

        request = '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'
        monkeypatch.setattr(sys, "stdin", io.StringIO(request))
        cli._serve_mcp_loop(None)
        result = json.loads(capsys.readouterr().out)["result"]
        assert result["serverInfo"]["version"] == __version__
        assert "9.9.9" in result["instructions"] and "fmu update" in result["instructions"]
        check.assert_not_called()
        run.assert_not_called()
        spawn.assert_not_called()


def test_cli_status_json_and_text(tmp_path: Path, capsys) -> None:
    release(tmp_path, "9.9.9")
    with (
        patch("fmu.mac_engine.get_menubar_status", return_value="# fmu-menubar"),
        patch.object(cli, "can_connect_runtime_daemon", return_value=False),
    ):
        cli._run_status_cli(["--json"])
        status = json.loads(capsys.readouterr().out)
        assert status["version"] == __version__
        assert status["update"]["update_available"]
        cli._run_status_cli([])
        assert 'latest="9.9.9" available=true' in capsys.readouterr().out


@pytest.mark.parametrize(("prefix", "kind", "command"), [
    ("/Users/me/.local/share/uv/tools/faster-mac-use", "uv_tool", ["uv", "tool", "upgrade", "faster-mac-use"]),
    ("/home/me/.cache/uv/environments-v2/pkg", "uvx", ["uvx", "--refresh-package", "faster-mac-use"]),
    ("/Users/me/Library/Caches/uv/archive-v0/pkg", "uvx", ["uvx", "--refresh-package", "faster-mac-use"]),
    ("/opt/homebrew/Cellar/faster-mac-use/1.0.1/libexec", "homebrew", ["brew", "upgrade", "faster-mac-use"]),
    ("/home/me/.local/pipx/venvs/faster-mac-use", "pipx", ["pipx", "upgrade", "faster-mac-use"]),
    ("/opt/homebrew/Caskroom/miniconda/base", "pip", [sys.executable, "-m", "pip", "install", "-U", "faster-mac-use"]),
])
def test_explicit_upgrade_uses_own_manager(prefix, kind, command, monkeypatch) -> None:
    monkeypatch.setattr(sys, "prefix", prefix)
    monkeypatch.setattr(update, "__file__", prefix + "/lib/site-packages/fmu/update.py")
    with patch.object(subprocess, "run") as run:
        run.return_value.stdout = "faster-mac-use 9.9.9\nBased on Faster Mac Use\n"
        result = update.run_update()
    assert result["ok"] and result["install_kind"] == kind and result["version"] == "9.9.9"
    assert run.call_args_list[0].args[0][:len(command)] == command
    assert run.call_args.args[0][-1] == "--version"
    assert run.call_count == (1 if kind == "uvx" else 2)


def test_git_update_stops_at_failed_pull(capsys) -> None:
    failure = subprocess.CalledProcessError(1, "git", stderr="not a fast-forward")
    with patch.object(subprocess, "run", side_effect=failure) as run:
        assert cli._run_update_cli(["--json"]) == 1
    run.assert_called_once()
    assert run.call_args.args[0] == ["git", "-C", str(ROOT), "pull", "--ff-only"]
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and result["error"] == failure.stderr
    assert result["steps"][0]["step"] == "git_pull"


def test_setup_failure_reports_installed_version(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".fmu/extension").mkdir(parents=True)
    (tmp_path / ".fmu/extension/manifest.json").touch()
    monkeypatch.setattr(update, "detect_install_kind", lambda: "uvx")
    with patch.object(subprocess, "run", side_effect=[
        subprocess.CompletedProcess(["uvx"], 0, "faster-mac-use 9.9.9\n"),
        subprocess.CalledProcessError(1, "setup", stderr="setup failed"),
    ]) as run:
        result = update.run_update()
    assert run.call_args.args[0] == [
        "uvx", "--from", "faster-mac-use", "fmu", "setup", "--home", str(tmp_path), "--extension",
    ]
    assert not result["ok"] and result["error"] == "setup failed" and result["version"] == "9.9.9"


def test_resync_only_existing_targets(tmp_path: Path, monkeypatch) -> None:
    shared = tmp_path / ".agents/skills/browser-routing/SKILL.md"
    shared.parent.mkdir(parents=True)
    shared.touch()
    extension = tmp_path / ".fmu/extension/manifest.json"
    extension.parent.mkdir(parents=True)
    extension.write_text("{}")
    (tmp_path / ".codex").mkdir()
    monkeypatch.setattr(update, "detect_install_kind", lambda: "pip")
    real_run = subprocess.run

    def simulate_upgrade(cmd, **kwargs):
        if cmd[1:3] == ["-m", "pip"]:
            return subprocess.CompletedProcess(cmd, 0)
        assert cmd[:3] == [sys.executable, "-m", "fmu.cli"]
        return real_run(cmd, **kwargs)

    with patch.object(subprocess, "run", side_effect=simulate_upgrade):
        assert update.run_update(resync_setup=False)["ok"]
        assert not shared.read_text() and extension.read_text() == "{}"
        result = update.run_update()
    assert result["ok"] and result["version"] == __version__
    assert json.loads(extension.read_text())["version"] == __version__
    assert "browser-routing" in shared.read_text()
    assert not (tmp_path / ".codex/skills").exists()


def test_existing_dsh_setup_preserves_installed_binary(tmp_path: Path) -> None:
    patch_file = tmp_path / ".dsh/profiles/desktop/cordis.patch.yml"
    patch_file.parent.mkdir(parents=True)
    patch_file.write_text('mcp-faster-mac-use:\n  command: "fmu"\n')
    assert update._setup_args(tmp_path) == [["setup", "--home", str(tmp_path), "--dsh", "--use-installed-bin"]]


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
        "args": ["faster-mac-use", "mcp"],
    }
    assert "@latest" not in json.dumps(plugin["mcpServers"])
    for skill_rel in plugin["skills"]:
        assert (ROOT / skill_rel / "SKILL.md").is_file()

    assert marketplace["name"] == "faster-mac-use"
    assert marketplace["plugins"][0]["name"] == "faster-mac-use"
    assert marketplace["plugins"][0]["version"] == __version__
    assert marketplace["plugins"][0]["source"] == "./"

