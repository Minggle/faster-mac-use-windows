# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Cached version checks, install-kind detection, and one-command self-update for fmu."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

from fmu import __version__

PYPI_VERSION_URL = "https://pypi.org/pypi/faster-mac-use/json"
RAW_PYPROJECT_URL = "https://raw.githubusercontent.com/lifan-builds/faster-mac-use/main/pyproject.toml"

UPDATE_CHECK_TTL_SECONDS: float = 43200.0  # 12 hours
UPDATE_FAILURE_BACKOFF_SECONDS: float = 1800.0  # 30 minutes
UPDATE_NOTIFY_SNOOZE_SECONDS: float = 86400.0  # 24 hours
UPDATE_HTTP_TIMEOUT_SECONDS: float = 1.5
AUTO_UPDATE_RETRY_COOLDOWN_SECONDS: float = 21600.0  # 6 hours
AUTO_UPDATE_LOCK_STALE_SECONDS: float = 900.0  # 15 minutes

USER_AGENT = f"faster-mac-use/{__version__}"
MCP_RELOAD_HINT = (
    "Restart or toggle the faster-mac-use MCP server in your AI client so the updated version loads."
)
CHROME_EXTENSION_HINT = (
    "If you use logged-in Chrome tabs, reload 'Faster Mac Use — Agent Bridge' at chrome://extensions "
    '(or run `fmu \'{"reloadExtension": true}\'`) so extension updates apply.'
)


@dataclass(frozen=True)
class UpdateStatus:
    current_version: str
    checked_at: str | None = None
    latest_version: str | None = None
    update_available: bool = False
    should_notify: bool = False
    install_kind: str = "pip"
    upgrade_command: str = "pip install -U faster-mac-use"
    mcp_reload_hint: str = MCP_RELOAD_HINT
    chrome_extension_hint: str = CHROME_EXTENSION_HINT
    auto_update_enabled: bool = True
    auto_updated_to: str | None = None
    synced_setup_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_version": self.current_version,
            "checked_at": self.checked_at,
            "latest_version": self.latest_version,
            "update_available": self.update_available,
            "should_notify": self.should_notify,
            "install_kind": self.install_kind,
            "upgrade_command": self.upgrade_command,
            "mcp_reload_hint": self.mcp_reload_hint,
            "chrome_extension_hint": self.chrome_extension_hint,
            "auto_update_enabled": self.auto_update_enabled,
            "auto_updated_to": self.auto_updated_to,
            "synced_setup_version": self.synced_setup_version,
        }


def parse_version_tuple(raw: str | None) -> tuple[int, ...]:
    """Parse a semantic version string like '0.5.10' or 'v1.2' into a comparable int tuple."""
    if not raw:
        return (0, 0, 0)
    match = re.match(r"^\s*v?(\d+(?:\.\d+)*)", raw)
    if not match:
        return (0, 0, 0)
    nums = [int(part) for part in match.group(1).split(".")]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def is_update_notifier_disabled() -> bool:
    return (
        _truthy_env("FMU_NO_UPDATE_CHECK")
        or _truthy_env("NO_UPDATE_NOTIFIER")
        or _truthy_env("CI")
    )


def is_update_check_disabled(*, allow_in_tests: bool = False) -> bool:
    if is_update_notifier_disabled():
        return True
    return not allow_in_tests and bool(os.environ.get("PYTEST_CURRENT_TEST"))


def is_auto_update_disabled(*, allow_in_tests: bool = False) -> bool:
    return (
        is_update_check_disabled(allow_in_tests=allow_in_tests)
        or _truthy_env("FMU_NO_AUTO_UPDATE")
        or _truthy_env("DISABLE_AUTOUPDATER")
    )


def get_cache_dir() -> Path:
    override = os.environ.get("FMU_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".cache" / "faster-mac-use").resolve()


def get_update_check_cache_path(cache_path: Path | None = None) -> Path:
    if cache_path is not None:
        return cache_path
    return get_cache_dir() / "update-check.json"


def get_auto_update_lock_path(cache_path: Path | None = None) -> Path:
    return get_update_check_cache_path(cache_path).parent / "auto-update.lock"


def _norm_posix(path_like: str | Path) -> str:
    return str(path_like).replace("\\", "/").lower()


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


_PYPROJECT_PROJECT_NAME_RE = re.compile(r'^\s*name\s*=\s*["\']([^"\']+)["\']')


def _is_fmu_git_repo(root: Path) -> bool:
    if not (root / ".git").exists():
        return False
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        raw_text = pyproject.read_text(encoding="utf-8")
    except OSError:
        return False
    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw_text)
            proj = parsed.get("project") if isinstance(parsed, dict) else None
            return isinstance(proj, dict) and str(proj.get("name") or "").strip() == "faster-mac-use"
        except tomllib.TOMLDecodeError:
            return False
    in_project = False
    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            m = _PYPROJECT_PROJECT_NAME_RE.match(line)
            if m:
                return m.group(1).strip() == "faster-mac-use"
    return False


def find_git_repo_root(package_file: Path | None = None) -> Path | None:
    """Return the owning faster-mac-use git checkout root when running from source/editable checkout."""
    pkg_file = (package_file or Path(__file__)).resolve()
    for parent in pkg_file.parents[:3]:
        if _is_fmu_git_repo(parent):
            return parent
    return None


def detect_install_kind(
    *,
    package_file: Path | None = None,
    executable: str | None = None,
    sys_prefix: str | None = None,
    repo_dir: Path | None = None,
) -> str:
    """Detect how faster-mac-use is installed: git, uvx, uv_tool, homebrew, pipx, or pip."""
    if repo_dir is not None and _is_fmu_git_repo(repo_dir.resolve()):
        return "git"

    pkg_file = package_file or Path(__file__)
    if package_file is not None:
        for parent in pkg_file.parents[:3]:
            if _is_fmu_git_repo(parent):
                return "git"
    elif find_git_repo_root(pkg_file) is not None:
        return "git"

    candidates = [
        _norm_posix(pkg_file),
        _norm_posix(executable if executable is not None else sys.executable),
        _norm_posix(sys_prefix if sys_prefix is not None else sys.prefix),
    ]

    uv_tool_env = os.environ.get("UV_TOOL_DIR", "").strip()
    uv_tool_norm = _norm_posix(Path(uv_tool_env).expanduser()) if uv_tool_env else ""
    for path_str in candidates:
        if "/uv/tools/" in path_str or (uv_tool_norm and path_str.startswith(uv_tool_norm)):
            return "uv_tool"

    uv_cache_env = os.environ.get("UV_CACHE_DIR", "").strip()
    uv_cache_norm = _norm_posix(Path(uv_cache_env).expanduser()) if uv_cache_env else ""
    for path_str in candidates:
        if (
            "/uv/archive-v" in path_str
            or "/uv/environments-v" in path_str
            or "/caches/uv/" in path_str
            or "/.cache/uv/" in path_str
            or (uv_cache_norm and path_str.startswith(uv_cache_norm))
        ):
            return "uvx"

    for path_str in candidates:
        if "/cellar/faster-mac-use" in path_str or (
            (
                "homebrew" in path_str
                or "linuxbrew" in path_str
                or "/usr/local/opt/" in path_str
                or "/usr/local/cellar/" in path_str
                or "/opt/homebrew/" in path_str
            )
            and "faster-mac-use" in path_str
        ):
            return "homebrew"

    for path_str in candidates:
        if "/pipx/venvs/" in path_str:
            return "pipx"

    return "pip"


def _is_pip_prefix_writable(
    *,
    package_file: Path | None = None,
    executable: str | None = None,
) -> bool:
    pkg_root = (package_file or Path(__file__)).parent.parent
    exe_parent = Path(executable if executable is not None else sys.executable).parent
    if (pkg_root.parent / "EXTERNALLY-MANAGED").exists():
        return False
    return os.access(pkg_root, os.W_OK) and os.access(exe_parent, os.W_OK)


def is_auto_updatable_install_kind(
    install_kind: str,
    *,
    package_file: Path | None = None,
    executable: str | None = None,
) -> bool:
    if install_kind in {"uvx", "uv_tool", "pipx"}:
        return True
    if install_kind == "pip":
        return _is_pip_prefix_writable(package_file=package_file, executable=executable)
    return False


def format_upgrade_command(
    install_kind: str | None = None,
    *,
    repo_dir: Path | None = None,
) -> str:
    kind = install_kind or detect_install_kind(repo_dir=repo_dir)
    if kind == "uvx":
        return "uvx --refresh-package faster-mac-use --from faster-mac-use fmu --version"
    if kind == "uv_tool":
        return "uv tool upgrade faster-mac-use"
    if kind == "homebrew":
        return "brew upgrade faster-mac-use"
    if kind == "pipx":
        return "pipx upgrade faster-mac-use"
    if kind == "git":
        root = (repo_dir or find_git_repo_root() or Path.cwd()).resolve()
        if (root / "uv.lock").is_file() and shutil.which("uv"):
            return f'git -C "{root}" pull --ff-only && uv --directory "{root}" sync'
        return f'git -C "{root}" pull --ff-only && pip install -e "{root}"'
    return "pip install -U faster-mac-use"


def _candidate_version_urls() -> list[str]:
    override = os.environ.get("FMU_VERSION_CHECK_URL", "").strip()
    if override:
        return [override]
    return [PYPI_VERSION_URL, RAW_PYPROJECT_URL]


def _extract_version_from_pyproject_text(text: str) -> str | None:
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            proj = parsed.get("project")
            if isinstance(proj, dict):
                ver = str(proj.get("version") or "").strip()
                if ver:
                    return ver

    in_project = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            in_project = line == "[project]"
            continue
        if in_project:
            match = re.match(r'^version\s*=\s*["\']([^"\']+)["\']', line)
            if match:
                ver = match.group(1).strip()
                if ver:
                    return ver
    return None


def _parse_remote_version_payload(text: str) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except ValueError:
            data = None
        if isinstance(data, dict):
            info = data.get("info")
            if isinstance(info, dict):
                ver = str(info.get("version") or "").strip()
                if ver:
                    return ver
            for key in ("latest_version", "version"):
                ver = str(data.get(key) or "").strip()
                if ver:
                    return ver
        return None
    return _extract_version_from_pyproject_text(stripped)


def _fetch_url_text(url: str, timeout: float = UPDATE_HTTP_TIMEOUT_SECONDS) -> str | None:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status is not None and status >= 400:
                return None
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _read_update_cache_file(cache_path: Path) -> dict[str, Any]:
    if not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_update_cache_file(cache_path: Path, data: dict[str, Any]) -> None:
    import tempfile

    tmp_path: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=cache_path.parent,
            prefix=".update-check-",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
        tmp_path.replace(cache_path)
    except OSError:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        return


def _build_update_status_from_cache(
    cache_data: dict[str, Any],
    *,
    current_version: str,
    install_kind: str,
    upgrade_command: str,
    now_ts: float,
    allow_in_tests: bool = False,
) -> UpdateStatus:
    latest_ver = str(cache_data.get("latest_version") or "").strip() or None
    checked_at = str(cache_data.get("checked_at") or "").strip() or None
    auto_updated_to = str(cache_data.get("auto_updated_to") or "").strip() or None
    synced_setup_version = str(cache_data.get("synced_setup_version") or "").strip() or None

    update_available = bool(
        latest_ver and parse_version_tuple(latest_ver) > parse_version_tuple(current_version)
    )

    notify_target = (
        auto_updated_to
        if (auto_updated_to and parse_version_tuple(auto_updated_to) > parse_version_tuple(current_version))
        else (latest_ver if update_available else None)
    )
    last_notified_ver = str(cache_data.get("last_notified_version") or "").strip()
    last_notified_ts = _safe_float(cache_data.get("last_notified_ts"), 0.0)
    if is_update_notifier_disabled():
        should_notify = False
    elif notify_target:
        should_notify = (
            last_notified_ver != notify_target
            or (now_ts - last_notified_ts) >= UPDATE_NOTIFY_SNOOZE_SECONDS
        )
    else:
        should_notify = False

    auto_enabled = (
        not is_auto_update_disabled(allow_in_tests=allow_in_tests)
        and is_auto_updatable_install_kind(install_kind)
    )

    return UpdateStatus(
        current_version=current_version,
        checked_at=checked_at,
        latest_version=latest_ver,
        update_available=update_available,
        should_notify=should_notify,
        install_kind=install_kind,
        upgrade_command=upgrade_command,
        mcp_reload_hint=MCP_RELOAD_HINT,
        chrome_extension_hint=CHROME_EXTENSION_HINT,
        auto_update_enabled=auto_enabled,
        auto_updated_to=auto_updated_to,
        synced_setup_version=synced_setup_version,
    )


def get_update_status(
    *,
    cached_only: bool = False,
    force_refresh: bool = False,
    allow_in_tests: bool = False,
    cache_path: Path | None = None,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    current_version: str | None = None,
    fetcher: Callable[[str, float], str | None] | None = None,
    now_fn: Callable[[], float] = time.time,
) -> UpdateStatus:
    """Return cached or freshly checked faster-mac-use version freshness."""
    now_ts = now_fn()
    resolved_cache = get_update_check_cache_path(cache_path)
    cached = _read_update_cache_file(resolved_cache)

    kind = install_kind or detect_install_kind(repo_dir=repo_dir)
    upgrade_cmd = format_upgrade_command(kind, repo_dir=repo_dir)
    cur_ver = current_version or __version__

    checked_ts = _safe_float(cached.get("checked_ts"), 0.0)
    failed_ts = _safe_float(cached.get("failed_ts"), 0.0)
    cache_fresh = checked_ts > 0 and (now_ts - checked_ts) < UPDATE_CHECK_TTL_SECONDS
    in_backoff = failed_ts > 0 and (now_ts - failed_ts) < UPDATE_FAILURE_BACKOFF_SECONDS

    if not force_refresh and (
        cached_only
        or is_update_check_disabled(allow_in_tests=allow_in_tests)
        or cache_fresh
        or in_backoff
    ):
        return _build_update_status_from_cache(
            cached,
            current_version=cur_ver,
            install_kind=kind,
            upgrade_command=upgrade_cmd,
            now_ts=now_ts,
            allow_in_tests=allow_in_tests,
        )

    fetch_fn = fetcher or _fetch_url_text
    fetched_version: str | None = None
    for url in _candidate_version_urls():
        raw_text = fetch_fn(url, UPDATE_HTTP_TIMEOUT_SECONDS)
        if not raw_text:
            continue
        parsed_ver = _parse_remote_version_payload(raw_text)
        if parsed_ver:
            fetched_version = parsed_ver
            break

    if fetched_version is not None:
        iso_now = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        updated_cache = {
            **cached,
            "checked_ts": now_ts,
            "checked_at": iso_now,
            "failed_ts": 0.0,
            "latest_version": fetched_version,
        }
        _write_update_cache_file(resolved_cache, updated_cache)
        return _build_update_status_from_cache(
            updated_cache,
            current_version=cur_ver,
            install_kind=kind,
            upgrade_command=upgrade_cmd,
            now_ts=now_ts,
            allow_in_tests=allow_in_tests,
        )

    _write_update_cache_file(resolved_cache, {**cached, "failed_ts": now_ts})
    return _build_update_status_from_cache(
        cached,
        current_version=cur_ver,
        install_kind=kind,
        upgrade_command=upgrade_cmd,
        now_ts=now_ts,
        allow_in_tests=allow_in_tests,
    )


def mark_update_notified(
    latest_version: str,
    *,
    cache_path: Path | None = None,
    now_fn: Callable[[], float] = time.time,
) -> None:
    resolved_cache = get_update_check_cache_path(cache_path)
    cached = _read_update_cache_file(resolved_cache)
    cached["last_notified_version"] = latest_version
    cached["last_notified_ts"] = now_fn()
    _write_update_cache_file(resolved_cache, cached)


def clear_update_check_cache(cache_path: Path | None = None) -> None:
    get_update_check_cache_path(cache_path).unlink(missing_ok=True)


def _detect_installed_setup_targets(home: Path) -> dict[str, bool]:
    antigravity_dir = home / ".gemini" / "config" / "plugins" / "faster-mac-use"
    dsh_patch = home / ".dsh" / "profiles" / "desktop" / "cordis.patch.yml"
    dsh_text = ""
    if dsh_patch.is_file():
        try:
            dsh_text = dsh_patch.read_text(encoding="utf-8")
        except OSError:
            dsh_text = ""

    use_installed_bin = False
    ag_mcp = antigravity_dir / "mcp_config.json"
    if ag_mcp.is_file():
        try:
            ag_data = json.loads(ag_mcp.read_text(encoding="utf-8"))
            cmd = (
                ag_data.get("mcpServers", {})
                .get("faster-mac-use", {})
                .get("command")
            )
            if cmd == "fmu":
                use_installed_bin = True
        except (OSError, ValueError, AttributeError):
            pass
    if 'command: "fmu"' in dsh_text or "command: fmu" in dsh_text:
        use_installed_bin = True

    return {
        "antigravity": antigravity_dir.is_dir(),
        "dsh": bool(dsh_text and ("mcp-faster-mac-use" in dsh_text or "faster-mac-use" in dsh_text)),
        "claude": (home / ".claude" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "codex": (home / ".codex" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "cursor": (home / ".cursor" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "shared_skill": (home / ".agents" / "skills" / "browser-routing" / "SKILL.md").is_file(),
        "use_installed_bin": use_installed_bin,
    }


def _run_subprocess(
    cmd: list[str],
    *,
    timeout: int = 300,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    run_kwargs: dict[str, Any] = {
        "env": env,
        "capture_output": True,
        "text": True,
        "check": False,
        "timeout": timeout,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(cmd, **run_kwargs)
        return proc.returncode, proc.stdout.strip()[-400:], proc.stderr.strip()[-400:]
    except FileNotFoundError:
        return 127, "", f"Executable not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out after {timeout}s: {' '.join(cmd)}"


def _resync_installed_setup(home: Path) -> dict[str, Any]:
    targets = _detect_installed_setup_targets(home)
    agent_flags: list[str] = []
    synced_names: list[str] = []
    for name in ("antigravity", "claude", "codex", "cursor", "dsh"):
        if targets[name]:
            agent_flags.append(f"--{name}")
            synced_names.append(name)

    need_separate_shared = targets["shared_skill"] and not targets["dsh"]
    if targets["shared_skill"]:
        synced_names.append("shared_skill")

    if not synced_names:
        return {
            "step": "resync_setup",
            "ok": True,
            "skipped": True,
            "reason": "no_existing_install",
            "targets": [],
        }

    setup_env = {
        **os.environ,
        "FMU_NO_UPDATE_CHECK": "1",
        "FMU_NO_AUTO_UPDATE": "1",
        "DISABLE_AUTOUPDATER": "1",
    }
    runner = "import sys; from fmu.setup_cmd import run_setup; sys.exit(run_setup(sys.argv[1:]))"
    outputs: list[str] = []
    errors: list[str] = []
    all_ok = True

    if agent_flags:
        cmd = [sys.executable, "-c", runner, *agent_flags, "--home", str(home)]
        if targets["use_installed_bin"]:
            cmd.append("--use-installed-bin")
        rc, out, err = _run_subprocess(cmd, timeout=60, env=setup_env)
        if out:
            outputs.append(out)
        if rc != 0:
            all_ok = False
            errors.append(err or out or f"setup exited with code {rc}")

    if need_separate_shared:
        cmd = [sys.executable, "-c", runner, "--skill-only", "--home", str(home)]
        rc, out, err = _run_subprocess(cmd, timeout=60, env=setup_env)
        if out:
            outputs.append(out)
        if rc != 0:
            all_ok = False
            errors.append(err or out or f"setup --skill-only exited with code {rc}")

    return {
        "step": "resync_setup",
        "ok": all_ok,
        "targets": synced_names,
        "stdout": "\n".join(outputs)[-400:],
        "stderr": "\n".join(errors)[-400:],
    }


def _can_connect_socket(socket_path: str) -> bool:
    if not Path(socket_path).exists():
        return False
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.15)
        sock.connect(socket_path)
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _restart_warm_daemon(socket_path: str) -> dict[str, Any]:
    if not _can_connect_socket(socket_path):
        return {
            "step": "daemon_restart",
            "ok": True,
            "skipped": True,
            "reason": "daemon_not_running",
            "socket": socket_path,
        }

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(1.5)
        sock.connect(socket_path)
        sock.sendall(b'{"shutdown_daemon": true}\n')
        sock.shutdown(socket.SHUT_WR)
        sock.recv(1024)
    except OSError as exc:
        return {
            "step": "daemon_restart",
            "ok": False,
            "socket": socket_path,
            "stderr": str(exc),
        }
    finally:
        sock.close()

    for _ in range(40):
        if not _can_connect_socket(socket_path):
            break
        time.sleep(0.025)

    fmu_bin = None if find_git_repo_root() is not None else shutil.which("fmu")
    if fmu_bin:
        daemon_cmd = [fmu_bin, "--daemon", socket_path]
    else:
        sibling_fmu = Path(sys.executable).parent / "fmu"
        if find_git_repo_root() is None and sibling_fmu.is_file() and os.access(sibling_fmu, os.X_OK):
            daemon_cmd = [str(sibling_fmu), "--daemon", socket_path]
        else:
            daemon_cmd = [sys.executable, "-m", "fmu.cli", "--daemon", socket_path]
    daemon_popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        daemon_popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        daemon_popen_kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            daemon_cmd,
            **daemon_popen_kwargs,
        )
    except OSError as exc:
        return {
            "step": "daemon_restart",
            "ok": False,
            "socket": socket_path,
            "stderr": str(exc),
        }

    try:
        for _ in range(80):
            if _can_connect_socket(socket_path):
                return {
                    "step": "daemon_restart",
                    "ok": True,
                    "restarted": True,
                    "socket": socket_path,
                }
            if proc.poll() is not None:
                return {
                    "step": "daemon_restart",
                    "ok": False,
                    "socket": socket_path,
                    "stderr": f"daemon exited with code {proc.returncode}",
                }
            time.sleep(0.015)
    finally:
        if proc.returncode is None:
            threading.Thread(
                target=proc.wait,
                name="fmu-update-daemon-reaper",
                daemon=True,
            ).start()

    return {
        "step": "daemon_restart",
        "ok": False,
        "socket": socket_path,
        "stderr": "daemon did not become ready after restart",
    }


def _probe_installed_version() -> str:
    rc, out, _ = _run_subprocess(
        [sys.executable, "-c", "from fmu import __version__; print(__version__)"],
        timeout=15,
        env={
            **os.environ,
            "FMU_NO_UPDATE_CHECK": "1",
            "FMU_NO_AUTO_UPDATE": "1",
            "DISABLE_AUTOUPDATER": "1",
        },
    )
    if rc == 0 and out:
        return out.splitlines()[-1].strip()
    return __version__


def _parse_version_output(text: str) -> str | None:
    for line in text.splitlines():
        match = re.search(r"\bfaster-mac-use\s+v?(\d+(?:\.\d+)+)\b", line)
        if match:
            return match.group(1)
    return None


def _is_lock_stale(lock_path: Path, now_ts: float) -> bool:
    try:
        mtime = lock_path.stat().st_mtime
    except OSError:
        return False
    return (now_ts - mtime) >= AUTO_UPDATE_LOCK_STALE_SECONDS


def _is_auto_update_locked(lock_path: Path, now_ts: float) -> bool:
    if not lock_path.exists():
        return False
    return not _is_lock_stale(lock_path, now_ts)


def _acquire_auto_update_lock(lock_path: Path, *, now_ts: float) -> bool:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if attempt == 0 and _is_lock_stale(lock_path, now_ts):
                lock_path.unlink(missing_ok=True)
                continue
            return False
        except OSError:
            return False
        try:
            os.write(fd, f"{os.getpid()}\n{now_ts}\n".encode("ascii"))
        finally:
            os.close(fd)
        try:
            os.utime(lock_path, (now_ts, now_ts))
        except OSError:
            pass
        return True
    return False


def _release_auto_update_lock(lock_path: Path) -> None:
    lock_path.unlink(missing_ok=True)


def _auto_update_child_env(cache_path: Path | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "FMU_NO_AUTO_UPDATE": "1",
        "FMU_NO_UPDATE_CHECK": "1",
        "DISABLE_AUTOUPDATER": "1",
    }
    if cache_path is not None:
        env["FMU_CACHE_DIR"] = str(cache_path.parent)
    return env


def _build_auto_update_command(kind: str) -> list[str] | None:
    if kind == "uvx":
        uvx_exe = shutil.which("uvx") or "uvx"
        return [uvx_exe, "--refresh-package", "faster-mac-use", "--from", "faster-mac-use", "fmu", "--version"]
    if kind == "uv_tool":
        uv_exe = shutil.which("uv") or "uv"
        return [uv_exe, "tool", "upgrade", "faster-mac-use"]
    if kind == "pipx":
        pipx_exe = shutil.which("pipx") or "pipx"
        return [pipx_exe, "upgrade", "faster-mac-use"]
    if kind == "pip":
        return [sys.executable, "-m", "pip", "install", "--upgrade", "--quiet", "faster-mac-use"]
    return None


def maybe_trigger_auto_update(
    status: UpdateStatus | None = None,
    *,
    allow_in_tests: bool = False,
    cache_path: Path | None = None,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    package_file: Path | None = None,
    executable: str | None = None,
    now_fn: Callable[[], float] = time.time,
) -> bool:
    """Spawn a detached background auto-update worker when an update is available and allowed."""
    if is_auto_update_disabled(allow_in_tests=allow_in_tests):
        return False

    resolved_cache = get_update_check_cache_path(cache_path)
    now_ts = now_fn()
    upd = status or get_update_status(
        cached_only=True,
        allow_in_tests=allow_in_tests,
        cache_path=resolved_cache,
        repo_dir=repo_dir,
        install_kind=install_kind,
        now_fn=now_fn,
    )
    if not upd.update_available or not upd.latest_version:
        return False

    kind = install_kind or upd.install_kind
    if not is_auto_updatable_install_kind(kind, package_file=package_file, executable=executable):
        return False

    cached = _read_update_cache_file(resolved_cache)
    auto_updated_to = str(cached.get("auto_updated_to") or "").strip()
    if auto_updated_to and parse_version_tuple(auto_updated_to) >= parse_version_tuple(upd.latest_version):
        return False

    attempted_ver = str(cached.get("auto_update_attempted_version") or "").strip()
    attempted_ts = _safe_float(cached.get("auto_update_attempted_ts"), 0.0)
    if (
        attempted_ver == upd.latest_version
        and attempted_ts > 0
        and (now_ts - attempted_ts) < AUTO_UPDATE_RETRY_COOLDOWN_SECONDS
    ):
        return False

    lock_path = get_auto_update_lock_path(resolved_cache)
    if _is_auto_update_locked(lock_path, now_ts):
        return False

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": _auto_update_child_env(resolved_cache if cache_path is not None else None),
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        popen_kwargs["start_new_session"] = True

    try:
        subprocess.Popen(
            [sys.executable, "-m", "fmu.update", "--background-apply"],
            **popen_kwargs,
        )
    except OSError:
        return False

    _write_update_cache_file(
        resolved_cache,
        {
            **cached,
            "auto_update_attempted_version": upd.latest_version,
            "auto_update_attempted_ts": now_ts,
        },
    )
    return True


def run_background_auto_update(
    *,
    cache_path: Path | None = None,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    package_file: Path | None = None,
    executable: str | None = None,
    target_version: str | None = None,
    now_fn: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Apply a pending background upgrade under an atomic lockfile and update cache state."""
    kind = install_kind or detect_install_kind(
        package_file=package_file,
        executable=executable,
        repo_dir=repo_dir,
    )
    if not is_auto_updatable_install_kind(kind, package_file=package_file, executable=executable):
        return {
            "ok": False,
            "skipped": True,
            "reason": "non_auto_updatable",
            "install_kind": kind,
        }

    resolved_cache = get_update_check_cache_path(cache_path)
    lock_path = get_auto_update_lock_path(resolved_cache)
    now_ts = now_fn()
    if not _acquire_auto_update_lock(lock_path, now_ts=now_ts):
        return {
            "ok": False,
            "skipped": True,
            "reason": "locked",
            "install_kind": kind,
        }

    try:
        cached = _read_update_cache_file(resolved_cache)
        latest_ver = (
            (target_version or "").strip()
            or str(cached.get("latest_version") or "").strip()
            or None
        )
        cmd = _build_auto_update_command(kind)
        if not cmd:
            return {
                "ok": False,
                "skipped": True,
                "reason": "unsupported_install_kind",
                "install_kind": kind,
            }

        attempt_cache = dict(cached)
        if latest_ver:
            attempt_cache["auto_update_attempted_version"] = latest_ver
        attempt_cache["auto_update_attempted_ts"] = now_ts
        _write_update_cache_file(resolved_cache, attempt_cache)

        rc, out, err = _run_subprocess(cmd, timeout=180, env=_auto_update_child_env(resolved_cache))
        latest_cached = _read_update_cache_file(resolved_cache)
        if rc == 0:
            updated_ver = (
                (_parse_version_output(out) if kind == "uvx" else None)
                or latest_ver
                or _probe_installed_version()
            )
            next_cache = {
                **latest_cached,
                "auto_updated_to": updated_ver,
                "auto_update_attempted_version": updated_ver,
                "auto_update_attempted_ts": now_ts,
            }
            next_cache.pop("auto_update_error", None)
            _write_update_cache_file(resolved_cache, next_cache)
            return {
                "ok": True,
                "install_kind": kind,
                "auto_updated_to": updated_ver,
                "command": cmd,
            }

        error_msg = (err or out or f"background auto-update exited with code {rc}")[:400]
        next_cache = {
            **latest_cached,
            "auto_update_attempted_ts": now_ts,
            "auto_update_error": error_msg,
        }
        if latest_ver:
            next_cache["auto_update_attempted_version"] = latest_ver
        _write_update_cache_file(resolved_cache, next_cache)
        return {
            "ok": False,
            "install_kind": kind,
            "target_version": latest_ver,
            "error": error_msg,
            "command": cmd,
        }
    finally:
        _release_auto_update_lock(lock_path)


def maybe_sync_installed_setup_on_version_change(
    *,
    allow_in_tests: bool = False,
    cache_path: Path | None = None,
    home: Path | None = None,
    repo_dir: Path | None = None,
    install_kind: str | None = None,
    current_version: str | None = None,
) -> bool:
    """Refresh already-installed skills/plugins once per new fmu version (<1ms steady state)."""
    if is_auto_update_disabled(allow_in_tests=allow_in_tests):
        return False

    cur_ver = current_version or __version__
    resolved_cache = get_update_check_cache_path(cache_path)
    cached = _read_update_cache_file(resolved_cache)
    if str(cached.get("synced_setup_version") or "").strip() == cur_ver:
        return False

    kind = install_kind or detect_install_kind(repo_dir=repo_dir)
    if kind == "git":
        return False

    resolved_home = (home or Path.home()).expanduser().resolve()
    step = _resync_installed_setup(resolved_home)
    if not step.get("ok"):
        return False

    latest_cached = _read_update_cache_file(resolved_cache)
    latest_cached["synced_setup_version"] = cur_ver
    _write_update_cache_file(resolved_cache, latest_cached)
    return not bool(step.get("skipped"))


def run_update(
    *,
    check_only: bool = False,
    resync_setup: bool = True,
    repo_dir: Path | None = None,
    home: Path | None = None,
    socket_path: str | None = None,
    install_kind: str | None = None,
    cache_path: Path | None = None,
    allow_in_tests: bool = False,
    fetcher: Callable[[str, float], str | None] | None = None,
) -> dict[str, Any]:
    """Check for updates or upgrade faster-mac-use, resync installed skills/plugins, and restart daemon."""
    kind = install_kind or detect_install_kind(repo_dir=repo_dir)
    upgrade_cmd = format_upgrade_command(kind, repo_dir=repo_dir)

    if check_only:
        status = get_update_status(
            force_refresh=True,
            allow_in_tests=allow_in_tests,
            cache_path=cache_path,
            repo_dir=repo_dir,
            install_kind=kind,
            fetcher=fetcher,
        )
        return {
            "ok": True,
            "check_only": True,
            "current_version": status.current_version,
            "latest_version": status.latest_version,
            "update_available": status.update_available,
            "install_kind": status.install_kind,
            "upgrade_command": status.upgrade_command,
            "mcp_reload_hint": status.mcp_reload_hint,
            "chrome_extension_hint": status.chrome_extension_hint,
            "update": status.to_dict(),
            "steps": [],
        }

    steps: list[dict[str, Any]] = []
    uvx_version: str | None = None
    if kind == "uvx":
        uvx_exe = shutil.which("uvx") or "uvx"
        rc, out, err = _run_subprocess(
            [uvx_exe, "--refresh-package", "faster-mac-use", "--from", "faster-mac-use", "fmu", "--version"]
        )
        steps.append({"step": "uvx_refresh", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "uvx --refresh-package faster-mac-use failed.",
            }
        uvx_version = _parse_version_output(out)
    elif kind == "git":
        git_root = (repo_dir or find_git_repo_root())
        if git_root is None:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": "Could not locate git checkout root for faster-mac-use.",
            }
        git_root = git_root.resolve()
        rc, out, err = _run_subprocess(["git", "-C", str(git_root), "pull", "--ff-only"], timeout=120)
        steps.append({"step": "git_pull", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "git pull --ff-only failed; commit or stash local changes and retry.",
            }

        uv_exe = shutil.which("uv")
        if (git_root / "uv.lock").is_file() and uv_exe:
            rc, out, err = _run_subprocess([uv_exe, "--directory", str(git_root), "sync"])
            steps.append({"step": "uv_sync", "ok": rc == 0, "stdout": out, "stderr": err})
        else:
            rc, out, err = _run_subprocess([sys.executable, "-m", "pip", "install", "-e", str(git_root)])
            if rc != 0 and "No module named pip" in err and uv_exe:
                rc, out, err = _run_subprocess(
                    [uv_exe, "pip", "install", "--python", sys.executable, "-e", str(git_root)]
                )
                steps.append({"step": "uv_pip_sync", "ok": rc == 0, "stdout": out, "stderr": err})
            else:
                steps.append({"step": "pip_sync", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "Package sync after git pull failed.",
            }
    elif kind == "uv_tool":
        uv_exe = shutil.which("uv") or "uv"
        rc, out, err = _run_subprocess([uv_exe, "tool", "upgrade", "faster-mac-use"])
        steps.append({"step": "uv_tool_upgrade", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "uv tool upgrade faster-mac-use failed.",
            }
    elif kind == "homebrew":
        brew_exe = shutil.which("brew") or "brew"
        rc, out, err = _run_subprocess([brew_exe, "upgrade", "faster-mac-use"])
        steps.append({"step": "brew_upgrade", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "brew upgrade faster-mac-use failed.",
            }
    elif kind == "pipx":
        pipx_exe = shutil.which("pipx") or "pipx"
        rc, out, err = _run_subprocess([pipx_exe, "upgrade", "faster-mac-use"])
        steps.append({"step": "pipx_upgrade", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "pipx upgrade faster-mac-use failed.",
            }
    else:
        rc, out, err = _run_subprocess([sys.executable, "-m", "pip", "install", "-U", "faster-mac-use"])
        steps.append({"step": "pip_upgrade", "ok": rc == 0, "stdout": out, "stderr": err})
        if rc != 0:
            return {
                "ok": False,
                "current_version": __version__,
                "install_kind": kind,
                "upgrade_command": upgrade_cmd,
                "mcp_reload_hint": MCP_RELOAD_HINT,
                "chrome_extension_hint": CHROME_EXTENSION_HINT,
                "steps": steps,
                "error": err or "pip install -U faster-mac-use failed.",
            }

    overall_ok = True
    errors: list[str] = []

    if resync_setup:
        resolved_home = (home or Path.home()).expanduser().resolve()
        setup_step = _resync_installed_setup(resolved_home)
        steps.append(setup_step)
        if not setup_step.get("ok"):
            overall_ok = False
            errors.append(str(setup_step.get("stderr") or "setup resync failed"))

    resolved_sock = socket_path or os.environ.get("FMU_RUNTIME_SOCK", "/tmp/fmu-runtime.sock")
    daemon_step = _restart_warm_daemon(resolved_sock)
    steps.append(daemon_step)
    if not daemon_step.get("ok"):
        overall_ok = False
        errors.append(str(daemon_step.get("stderr") or "warm daemon restart failed"))

    clear_update_check_cache(cache_path)
    new_version = uvx_version or _probe_installed_version()

    result: dict[str, Any] = {
        "ok": overall_ok,
        "previous_version": __version__,
        "version": new_version,
        "install_kind": kind,
        "upgrade_command": upgrade_cmd,
        "mcp_reload_hint": MCP_RELOAD_HINT,
        "chrome_extension_hint": CHROME_EXTENSION_HINT,
        "steps": steps,
    }
    if not overall_ok:
        result["error"] = "; ".join(errors)
    return result


def _main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--background-apply" in args:
        res = run_background_auto_update()
        return 0 if res.get("ok") or res.get("skipped") else 1
    return 0


if __name__ == "__main__":
    sys.exit(_main())
