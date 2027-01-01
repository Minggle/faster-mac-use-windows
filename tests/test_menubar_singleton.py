# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Regression tests for fmu-ax menu-bar singleton ownership and non-canonical daemon lifecycle."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from unittest import mock

import pytest

from fmu import mac_engine

ROOT = Path(__file__).resolve().parents[1]


def test_menubar_recovers_refused_socket_without_signalling_stale_pid(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sock_path = "ax.sock"
    with socket.socket(socket.AF_UNIX) as stale:
        stale.bind(sock_path)
    Path(sock_path + ".lock").write_text("12345\n")
    monkeypatch.setenv("FMU_AX_SOCK", sock_path)
    monkeypatch.setenv("FMU_MENUBAR", "1")
    with (
        mock.patch.object(mac_engine, "_resolve_ax_binary", return_value=Path(__file__)),
        mock.patch.object(mac_engine.os, "kill", side_effect=AssertionError("stale PID")),
        mock.patch.object(mac_engine.subprocess, "run"),
        mock.patch.object(mac_engine.subprocess, "Popen") as spawn,
        mock.patch.object(mac_engine, "reap_process_in_background"),
        mock.patch.object(mac_engine.MacNativeEngine, "_can_connect", side_effect=[False, True]),
        mock.patch.object(mac_engine, "record_perf_event") as error,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        def start(*args, **kwargs):
            listener.bind(sock_path)
            listener.listen()
            return mock.Mock()

        spawn.side_effect = start
        with mock.patch.object(socket.socket, "recv", return_value=b"ok\n"):
            mac_engine.notify_menubar_status("idle", sync=True)
        spawn.assert_called_once()
        error.assert_not_called()
        with listener.accept()[0] as conn:
            assert json.loads(conn.recv(4096))["statusUpdate"]["state"] == "idle"


def test_status_update_does_not_boot_while_stopped(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FMU_STOP_FILE", "stopped")
    Path("stopped").touch()
    with mock.patch.object(mac_engine.MacNativeEngine, "ensure_daemon") as boot:
        with pytest.raises(FileNotFoundError):
            mac_engine._send_status_update_persistent(None, "ax.sock", {"state": "idle"})
        boot.assert_not_called()


def test_runtime_start_timeout_reaps_own_child(tmp_path, monkeypatch):
    from fmu import cli

    monkeypatch.chdir(tmp_path)
    clock = [0.0]

    def fake_monotonic():
        clock[0] += 5.0
        return clock[0]

    with (
        mock.patch.object(cli.subprocess, "Popen") as spawn,
        mock.patch.object(cli.time, "sleep"),
        mock.patch.object(cli.time, "monotonic", side_effect=fake_monotonic),
        mock.patch("fmu.stop_control.reap_process_in_background") as reaper,
    ):
        child = spawn.return_value
        child.poll.return_value = None
        child.returncode = None
        with pytest.raises(TimeoutError, match="DAEMON_START_TIMEOUT"):
            cli.execute_via_daemon({"listTabs": True}, ROOT / "bin/fmu", "rt.sock")
        child.terminate.assert_called_once()
        child.wait.assert_called_once()
        reaper.assert_not_called()


def _rpc(sock_path: Path, payload: dict[str, object]) -> str:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(5.0)
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        chunks: list[bytes] = []
        while True:
            data = s.recv(4096)
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks).decode("utf-8", "replace")


def _wait_for_socket(sock_path: Path, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if sock_path.exists():
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(0.2)
                    s.connect(str(sock_path))
                return True
            except OSError:
                pass
        time.sleep(0.02)
    return False


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS fmu-ax binary required")
def test_non_canonical_fmu_ax_never_attaches_status_item_and_enforces_singleton_lock() -> None:
    ax_bin = ROOT / "bin" / "fmu-ax"
    if not ax_bin.is_file():
        pytest.skip("bin/fmu-ax not built")

    with tempfile.TemporaryDirectory(prefix="fmu-singleton-", dir="/tmp") as tmp_dir:
        sock_path = Path(tmp_dir) / "ax.sock"
        lock_path = Path(f"{sock_path}.lock")
        env = {
            **os.environ,
            "FMU_AX_SOCK": str(sock_path),
            "FMU_STOP_FILE": str(Path(tmp_dir) / "stop.json"),
            "FMU_PREFS": str(Path(tmp_dir) / "prefs.json"),
            "FMU_PREVIEW_WATCHING_FILE": str(Path(tmp_dir) / "watching"),
            "FMU_MENUBAR": "1",
            "FMU_HUD": "0",
        }
        env.pop("PYTEST_CURRENT_TEST", None)

        first = subprocess.Popen(
            [str(ax_bin), "--daemon", str(sock_path)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            assert _wait_for_socket(sock_path), "first fmu-ax daemon failed to bind socket"
            st = _rpc(sock_path, {"statusBar": True})
            assert "# fmu-menubar" in st, st
            assert "visible=false" in st, f"non-canonical daemon must never attach NSStatusItem: {st}"
            assert f"pid={first.pid}" in st, st
            assert lock_path.read_text(encoding="utf-8").strip() == str(first.pid)

            # A second daemon targeting the same socket must exit cleanly without replacing the live owner.
            second = subprocess.run(
                [str(ax_bin), "--daemon", str(sock_path)],
                env=env,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            assert second.returncode == 0, second.stderr
            assert first.poll() is None, "first daemon must remain alive"
            st_after = _rpc(sock_path, {"statusBar": True})
            assert f"pid={first.pid}" in st_after, st_after
        finally:
            if first.poll() is None:
                first.terminate()
                try:
                    first.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    first.kill()
                    first.wait(timeout=2)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS fmu-ax binary required")
def test_non_canonical_fmu_ax_exits_when_parent_pid_dies() -> None:
    ax_bin = ROOT / "bin" / "fmu-ax"
    if not ax_bin.is_file():
        pytest.skip("bin/fmu-ax not built")

    with tempfile.TemporaryDirectory(prefix="fmu-parent-watch-", dir="/tmp") as tmp_dir:
        sock_path = Path(tmp_dir) / "ax.sock"
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        daemon: subprocess.Popen[bytes] | None = None
        try:
            env = {
                **os.environ,
                "FMU_AX_SOCK": str(sock_path),
                "FMU_STOP_FILE": str(Path(tmp_dir) / "stop.json"),
                "FMU_PREFS": str(Path(tmp_dir) / "prefs.json"),
                "FMU_MENUBAR": "0",
                "FMU_PARENT_PID": str(parent.pid),
            }
            daemon = subprocess.Popen(
                [str(ax_bin), "--daemon", str(sock_path)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert _wait_for_socket(sock_path), "fmu-ax daemon failed to start"
            parent.kill()
            parent.wait(timeout=3)
            # Parent-death DispatchSource should terminate the non-canonical daemon promptly.
            daemon.wait(timeout=3)
            assert not sock_path.exists()
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=2)
            if daemon is not None and daemon.poll() is None:
                daemon.kill()
                daemon.wait(timeout=2)


def test_ensure_daemon_launchctl_only_for_live_sock_and_strips_parent_env() -> None:
    with tempfile.TemporaryDirectory(prefix="fmu-ensure-") as tmp_dir:
        ax_bin = Path(tmp_dir) / "fmu-ax"
        ax_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        temp_sock = str(Path(tmp_dir) / "ax.sock")

        calls: list[tuple[list[str], dict[str, str] | None]] = []

        class _FakeProc:
            pid = 999999

            def poll(self) -> None:
                return None

            def wait(self, timeout: float | None = None) -> int:
                return 0

        def _fake_popen(cmd: list[str], **kwargs: object) -> _FakeProc:
            calls.append((cmd, kwargs.get("env")))  # type: ignore[arg-type]
            return _FakeProc()

        eng_temp = mac_engine.MacNativeEngine(socket_path=temp_sock)
        with (
            mock.patch.object(mac_engine, "_resolve_ax_binary", return_value=ax_bin),
            mock.patch.object(eng_temp, "_can_connect", side_effect=[False, True]),
            mock.patch.object(mac_engine.subprocess, "run"),
            mock.patch.object(mac_engine.subprocess, "Popen", side_effect=_fake_popen),
        ):
            assert eng_temp.ensure_daemon() is True
        assert calls[-1][0] == [str(ax_bin), "--daemon", temp_sock]

        live_sock = str(Path(tmp_dir) / "live.sock")
        eng_live = mac_engine.MacNativeEngine(socket_path=live_sock)
        with (
            mock.patch.object(mac_engine, "LIVE_SOCK", live_sock),
            mock.patch.object(mac_engine, "_resolve_ax_binary", return_value=ax_bin),
            mock.patch.object(eng_live, "_can_connect", side_effect=[False, True]),
            mock.patch.object(mac_engine.subprocess, "run"),
            mock.patch.object(mac_engine.subprocess, "Popen", side_effect=_fake_popen),
            mock.patch.dict(
                os.environ,
                {"FMU_PARENT_PID": "12345", "PYTEST_CURRENT_TEST": "tests/x.py::test_y"},
            ),
        ):
            assert eng_live.ensure_daemon() is True
        spawn_cmd, spawn_env = calls[-1]
        if Path("/bin/launchctl").is_file():
            assert spawn_cmd[:2] == ["/bin/launchctl", "asuser"]
        assert spawn_env is not None
        assert "FMU_PARENT_PID" not in spawn_env
        assert "PYTEST_CURRENT_TEST" not in spawn_env


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain socket daemon")
def test_runtime_daemon_exits_when_parent_pid_dies() -> None:
    with tempfile.TemporaryDirectory(prefix="fmu-rt-parent-", dir="/tmp") as tmp_dir:
        sock_path = Path(tmp_dir) / "rt.sock"
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        daemon: subprocess.Popen[bytes] | None = None
        try:
            # Cold startup must not wait for optional benchmark tokenizer downloads.
            Path(tmp_dir, "tiktoken.py").write_text("raise SystemExit('unexpected tokenizer import')\n")
            env = {
                **os.environ,
                "PYTHONPATH": os.pathsep.join([tmp_dir, str(ROOT / "src")]),
                "FMU_RUNTIME_SOCK": str(sock_path),
                "FMU_BRIDGE_PORT": "0",
                "FMU_MENUBAR": "0",
                "FMU_PARENT_PID": str(parent.pid),
            }
            daemon = subprocess.Popen(
                [sys.executable, str(ROOT / "bin" / "fmu"), "--daemon", str(sock_path)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert _wait_for_socket(sock_path, timeout_s=8.0), "fmu runtime daemon failed to bind socket"
            parent.kill()
            parent.wait(timeout=3)
            daemon.wait(timeout=6)
            assert not sock_path.exists()
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=2)
            if daemon is not None and daemon.poll() is None:
                daemon.kill()
                daemon.wait(timeout=2)

