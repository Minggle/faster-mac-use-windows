# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fmu import mac_engine
from fmu.cua_runtime import AppHandle


def test_default_click_and_tap_payloads():
    mac = Mock()
    app = AppHandle(SimpleNamespace(mac=mac), "Fixture", defer_init=True)
    app.click("Go").tap("@a2").click(3).click(20, 33).clickRel(.3, .7).flush()
    assert mac.execute.call_args.args[0]["steps"] == [
        {"op": "click", "name": "Go"}, {"op": "click", "uid": "@a2"},
        {"op": "click", "index": 3}, {"op": "click", "x": 20, "y": 33},
        {"op": "click", "rx": .3, "ry": .7},
    ]


@pytest.mark.parametrize("target,fields", [
    ("Go", {"name": "Go"}), ("@o2", {"uid": "@o2"}), (2, {"index": 2}),
    ({"x": 4, "y": 12}, {"x": 4, "y": 12}), ({"rx": .3, "ry": .2}, {"rx": .3, "ry": .2}),
])
def test_click_options(target, fields):
    mac = Mock()
    app = AppHandle(SimpleNamespace(mac=mac), "Fixture", defer_init=True)
    modifiers = ["cmd", "shift"]
    app.click(target, button="right", clicks=2, modifiers=modifiers)
    modifiers.clear()
    app.tap(20, 33, button="middle", clicks=3).flush()
    assert mac.execute.call_args.args[0]["steps"] == [
        {"op": "click", **fields, "button": "right", "clicks": 2, "modifiers": ["cmd", "shift"]},
        {"op": "click", "x": 20, "y": 33, "button": "middle", "clicks": 3},
    ]


@pytest.mark.parametrize("options", [
    {"clicks": True}, {"clicks": 0}, {"clicks": 4}, {"button": "unknown"}, {"modifiers": "cmd"},
])
def test_bad_options_do_not_queue_an_ordinary_click(options):
    app = AppHandle(SimpleNamespace(mac=Mock()), "Fixture", defer_init=True)
    with pytest.raises((TypeError, ValueError)):
        app.click("Go", **options)
    assert not app.has_pending()


def test_native_socket_keeps_release_metadata(monkeypatch):
    engine = mac_engine.MacNativeEngine()
    monkeypatch.setattr(engine, "ensure_daemon", lambda: False)
    sock = Mock()
    monkeypatch.setattr(socket, "socket", lambda *args: sock)
    monkeypatch.setattr(mac_engine, "is_user_stopped", Mock(side_effect=[False, True]))
    message = mac_engine.USER_STOPPED_ERROR + ' released=["mouse:0"]'
    sock.recv.side_effect = [socket.timeout(), message.encode(), b""]
    out = engine.execute({"app": "Fixture", "steps": [{"click": "Probe", "button": "right", "clicks": 2}]})
    assert out == message
    step = json.loads(sock.sendall.call_args.args[0])["steps"][0]
    assert step["op"] == "click" and step["button"] == "right" and step["clicks"] == 2


@pytest.fixture(scope="module")
def input_probe(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("macOS frameworks required")
    tmp = tmp_path_factory.mktemp("input")
    source = Path(__file__).parents[1] / "src/fmu/native/fmu_ax.swift"
    swift = source.read_text().split("let args = CommandLine.arguments")[0]
    start = swift.index("        if let pid { event.postToPid(pid) }")
    end = swift.index("\n    }", start)
    swift = swift[:start] + "        observe(event, pid)" + swift[end:]
    swift = swift.replace("CGWarpMouseCursorPosition(event.location)", "")
    probe = tmp / "probe.swift"
    probe.write_text(swift + Path(__file__).with_name("native_input_engine.swift").read_text())
    binary = tmp / "probe"
    subprocess.run(["swiftc", str(probe), "-o", str(binary)], check=True, timeout=90)
    return binary


@pytest.mark.live_macos
@pytest.mark.parametrize("scenario", ["events", "layouts"])
def test_native_events_and_layouts(input_probe, scenario):
    subprocess.run([input_probe, scenario], check=True, timeout=10)


@pytest.mark.live_macos
@pytest.mark.parametrize("scenario,signum", [
    ("stop", 0), ("exit", 0), ("signal", signal.SIGINT), ("signal", signal.SIGTERM), ("signal", signal.SIGHUP),
])
def test_release_reverse_order_once_at_last_drag_position(input_probe, tmp_path, scenario, signum):
    with subprocess.Popen(
        [input_probe, scenario],
        env={**os.environ, "FMU_STOP_FILE": str(tmp_path / "stop.json")},
        stdout=subprocess.PIPE, bufsize=0,
    ) as proc:
        output = b""
        try:
            if signum:
                while not output.endswith(b"ready\n"):
                    assert select.select([proc.stdout], [], [], 5)[0], output
                    chunk = proc.stdout.read(4096)
                    assert chunk, output
                    output += chunk
                proc.send_signal(signum)
            output += proc.communicate(timeout=5)[0]
        finally:
            if proc.poll() is None:
                proc.kill()
    assert proc.returncode == (128 + signum if signum else 0)
    events = [line.split() for line in output.decode().splitlines() if line.startswith("event ")]
    assert [int(e[1]) for e in events] == [12, 1, 6, 10, 11, 2, 12]
    assert events[4][2] == "42"  # Key up must go back to the PID that got key down.
    assert events[5][2:] == ["-1", "21", "37"]
