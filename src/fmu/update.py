# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Explicit package upgrades and cached release hints for the CLI and MCP."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

from fmu import __version__

PYPI_VERSION_URL = "https://pypi.org/pypi/faster-mac-use/json"
MCP_RELOAD_HINT = "Restart the faster-mac-use MCP server in your AI client to load the new version."
CHROME_EXTENSION_HINT = "Reload Faster Mac Use — Agent Bridge at chrome://extensions."


def _cache_path() -> Path:
    directory = os.environ.get("FMU_CACHE_DIR") or Path.home() / ".cache" / "faster-mac-use"
    return Path(directory).expanduser() / "update-check.json"


def _checks_enabled() -> bool:
    return not any(
        os.environ.get(key, "").strip().lower() in {"1", "true", "yes"}
        for key in ("FMU_NO_UPDATE_CHECK", "NO_UPDATE_NOTIFIER", "CI")
    )


def _newer(version: str) -> bool:
    return tuple(map(int, version.split("."))) > tuple(map(int, __version__.split(".")))


def update_hint() -> str | None:
    """Ordinary commands only read the last successful explicit check."""
    if not _checks_enabled():
        return None
    try:
        latest = json.loads(_cache_path().read_text(encoding="utf-8"))["latest_version"]
        if re.fullmatch(r"\d+\.\d+\.\d+", latest) and _newer(latest):
            return f"Update available: faster-mac-use v{__version__} -> v{latest}. Run fmu update."
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _check_release() -> dict[str, Any]:
    from http.client import HTTPException
    from urllib.request import urlopen

    url = os.environ.get("FMU_VERSION_CHECK_URL") or PYPI_VERSION_URL
    try:
        with urlopen(url, timeout=1.5) as response:
            data = json.load(response)
        latest = data.get("info", data).get("version") or data.get("latest_version")
        if not re.fullmatch(r"\d+\.\d+\.\d+", latest):
            raise ValueError("Invalid release version")
        release = {"latest_version": latest, "checked_at": datetime.now(timezone.utc).isoformat()}
        available = _newer(latest)
    except (OSError, HTTPException, ValueError, TypeError, AttributeError):
        return {"latest_version": None, "update_available": False}
    try:
        cache = _cache_path()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(release), encoding="utf-8")
    except OSError:
        pass
    return {**release, "update_available": available}


def find_git_repo_root(package_file: Path) -> Path | None:
    package = package_file.resolve()
    root = package.parents[2]
    project = root / "pyproject.toml"
    if package.parent.parent.name == "src" and (root / ".git").exists() and project.is_file():
        if re.search(r'(?m)^\[project\]\s+name\s*=\s*"faster-mac-use"', project.read_text(encoding="utf-8")):
            return root
    return None


def detect_install_kind() -> str:
    package = Path(__file__)
    if find_git_repo_root(package):
        return "git"
    paths = (sys.prefix.replace("\\", "/").lower(), str(package).replace("\\", "/").lower())
    for key, kind in (("UV_TOOL_DIR", "uv_tool"), ("UV_CACHE_DIR", "uvx")):
        directory = os.environ.get(key, "").replace("\\", "/").lower()
        if directory and any(Path(path).is_relative_to(directory) for path in paths):
            return kind
    for path in paths:
        if "/uv/tools/" in path:
            return "uv_tool"
        if "/uv/archive-v" in path or "/uv/environments-v" in path:
            return "uvx"
        if "/cellar/faster-mac-use/" in path or "/opt/faster-mac-use/" in path:
            return "homebrew"
        if "/pipx/venvs/" in path:
            return "pipx"
    return "pip"


def _upgrade_commands(kind: str) -> list[tuple[str, list[str]]]:
    if kind == "git":
        root = str(Path(__file__).resolve().parents[2])
        sync = [sys.executable, "-m", "pip", "install", "-e", root]
        if shutil.which("uv"):
            sync = ["uv", "pip", "install", "--python", sys.executable, "-e", root]
        return [("git_pull", ["git", "-C", root, "pull", "--ff-only"]), ("install", sync)]
    commands = {
        "uvx": ("uvx_refresh", [
            "uvx", "--refresh-package", "faster-mac-use", "--from", "faster-mac-use", "fmu", "--version",
        ]),
        "uv_tool": ("uv_tool_upgrade", ["uv", "tool", "upgrade", "faster-mac-use"]),
        "homebrew": ("brew_upgrade", ["brew", "upgrade", "faster-mac-use"]),
        "pipx": ("pipx_upgrade", ["pipx", "upgrade", "faster-mac-use"]),
        "pip": ("pip_upgrade", [sys.executable, "-m", "pip", "install", "-U", "faster-mac-use"]),
    }
    return [commands[kind]]


def get_update_status(*, explicit: bool = False) -> dict[str, Any]:
    kind = detect_install_kind()
    release = _check_release() if explicit or _checks_enabled() else {
        "latest_version": None, "update_available": False,
    }
    return {
        "current_version": __version__,
        "install_kind": kind,
        "upgrade_command": " && ".join(shlex.join(cmd) for _, cmd in _upgrade_commands(kind)),
        "mcp_reload_hint": MCP_RELOAD_HINT,
        "chrome_extension_hint": CHROME_EXTENSION_HINT,
        **release,
    }


def _detect_installed_setup_targets(home: Path) -> dict[str, bool]:
    antigravity_dir = home / ".gemini" / "config" / "plugins" / "faster-mac-use"
    dsh_patch = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    try:
        dsh_text = dsh_patch.read_text(encoding="utf-8")
    except OSError:
        dsh_text = ""

    try:
        config = json.loads((antigravity_dir / "mcp_config.json").read_text(encoding="utf-8"))
        command = config["mcpServers"]["faster-mac-use"]["command"]
    except (OSError, ValueError, KeyError, TypeError):
        command = None

    return {
        "antigravity": antigravity_dir.is_dir(),
        "dsh": "faster-mac-use" in dsh_text,
        "claude": (home / ".claude" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "codex": (home / ".codex" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "cursor": (home / ".cursor" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "shared_skill": (home / ".agents" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "use_installed_bin": command == "fmu" or 'command: "fmu"' in dsh_text or "command: fmu" in dsh_text,
    }


def _setup_args(home: Path) -> list[list[str]]:
    targets = _detect_installed_setup_targets(home)
    flags = [f"--{name}" for name in ("antigravity", "claude", "codex", "cursor", "dsh") if targets[name]]
    if (home / ".fmu/extension/manifest.json").is_file():
        flags.append("--extension")
    if flags and targets["use_installed_bin"]:
        flags.append("--use-installed-bin")
    groups = [flags] if flags else []
    if targets["shared_skill"] and not targets["dsh"]:
        groups.append(["--skill-only"])
    return [["setup", "--home", str(home), *group] for group in groups]


def run_update(*, check_only: bool = False, resync_setup: bool = True) -> dict[str, Any]:
    if check_only:
        status = get_update_status(explicit=True)
        return {"ok": bool(status["latest_version"]), "check_only": True, **status, "update": status, "steps": []}

    kind = detect_install_kind()
    commands = _upgrade_commands(kind)
    steps: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "ok": False,
        "previous_version": __version__,
        "install_kind": kind,
        "upgrade_command": " && ".join(shlex.join(cmd) for _, cmd in commands),
        "mcp_reload_hint": MCP_RELOAD_HINT,
        "chrome_extension_hint": CHROME_EXTENSION_HINT,
        "steps": steps,
    }
    # Run setup from the upgraded package, including a refreshed uvx environment.
    cli = [sys.executable, "-m", "fmu.cli"]
    if kind == "uvx":
        cli = ["uvx", "--from", "faster-mac-use", "fmu"]
    else:
        if kind == "homebrew":
            cli = ["fmu"]
        commands.append(("version", [*cli, "--version"]))
    if resync_setup:
        commands.extend(("resync_setup", [*cli, *args]) for args in _setup_args(Path.home()))

    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": 300,
        "check": True,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    for step, cmd in commands:
        try:
            proc = subprocess.run(cmd, **run_kwargs)
        except (OSError, subprocess.SubprocessError) as exc:
            error = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
            steps.append({"step": step, "ok": False, "stderr": error})
            return {**result, "error": error}
        if step in ("version", "uvx_refresh"):
            match = re.search(r"^faster-mac-use (\S+)", proc.stdout, re.MULTILINE)
            if not match:
                steps.append({"step": step, "ok": False})
                return {**result, "error": "Could not read the installed version."}
            result["version"] = match[1]
        steps.append({"step": step, "ok": True})
    result["ok"] = True
    return result
