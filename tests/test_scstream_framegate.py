# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fmu import mac_engine
from fmu.cua_runtime import AppHandle, _rewrite_value_evals
from fmu.mcp_schema import MCP_TOOL_SCHEMA
from fmu.telemetry import summarize_perf_events


def test_visual_methods_remain_chainable_in_repl():
    for method in ("waitForVisualChange", "waitForVisualQuiet"):
        expr = f"app.ocr().{method}().screenshot()"
        assert _rewrite_value_evals(expr) == expr


def test_visual_batch_and_delta_value():
    mac = Mock()
    app = AppHandle(SimpleNamespace(mac=mac), "Canvas", defer_init=True)
    clip = dict(x=10, y=15, w=240, h=90)
    lines = '[ocr: delta]\n- @ocr text "Pending" (50,50) [@o1]\n+ @ocr text "Paid" (30,70) [@o3]\n~ @ocr text "Now" (20,60) [@o2]'
    mac.execute.return_value = "# visual_change seq=3\n" + lines + "\n= unchanged"
    value = app.waitForVisualChange(900, clip, 64).waitForVisualQuiet(100, 600, clip).ocrValue(ocrMode="delta")
    assert value == lines
    assert mac.execute.call_args.args[0]["steps"] == [
        dict(op="waitForVisualChange", timeoutMs=900, minChangedPx=64, clip=clip),
        dict(op="waitForVisualQuiet", timeoutMs=600, quietMs=100, clip=clip),
        dict(op="ocr", ocrMode="delta"),
    ]
    app.ocr(ocrMode="full").flush()
    assert mac.execute.call_args.args[0]["steps"] == [dict(op="ocr", ocrMode="full")]
    with pytest.raises(ValueError):
        app.ocr(ocrMode="unknown")
    assert not app.has_pending()
    assert MCP_TOOL_SCHEMA["inputSchema"]["properties"]["ocrMode"]["enum"] == ["auto", "delta", "full"]


@pytest.mark.parametrize("source", ["scstream_ring", "scscreenshot"])
def test_visual_metrics_through_socket(monkeypatch, source):
    engine = mac_engine.MacNativeEngine()
    sock = Mock()
    log = Mock()
    monkeypatch.setattr(engine, "ensure_daemon", lambda: False)
    monkeypatch.setattr(socket, "socket", lambda *args: sock)
    monkeypatch.setattr(mac_engine, "record_perf_event", log)
    header = f"# app=Canvas ms=60.0 capture_source={source} capture_ms=0.31 ocr_crop_ratio=0.08 visual_wait_ms=42.1"
    sock.recv.side_effect = [header.encode(), b""]
    step = dict(op="waitForVisualQuiet", timeoutMs=25000, quietMs=120)
    engine.execute({"app": "Canvas", "steps": [step], "ocrMode": "delta", "ocr": True})
    sent = json.loads(sock.sendall.call_args.args[0])
    assert sent["steps"] == [step] and sent["ocrMode"] == "delta"
    event = log.call_args.args[0]
    timings = event["timings_ms"]
    assert timings["capture_source"] == source and timings["capture_ms"] == 0.31
    assert timings["visual_wait_ms"] == 42.1 and timings["ocr_crop_ratio"] == .08
    assert "ocr_crop_ratio" not in summarize_perf_events([event])["phases_avg_ms"]


@pytest.fixture(scope="module")
def frame_probe(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("macOS frameworks required")
    tmp = tmp_path_factory.mktemp("visual")
    source = Path(__file__).parents[1] / "src/fmu/native/fmu_ax.swift"
    swift = source.read_text().split("let args = CommandLine.arguments")[0]
    swift = swift.replace("CGPreflightScreenCaptureAccess()", "simulatedCaptureAccess()")
    probe = tmp / "probe.swift"
    probe.write_text(swift + Path(__file__).with_name("scstream_framegate.swift").read_text())
    binary = tmp / "probe"
    subprocess.run(["swiftc", str(probe), "-o", str(binary)], check=True, timeout=120)
    return binary


@pytest.mark.live_macos
@pytest.mark.parametrize("scenario", [
    "grid", "history", "ocr", "wait", "handoff", "screenshots", "quiet", "stop", "denied", "decode",
])
def test_native_frames(frame_probe, scenario, tmp_path):
    subprocess.run([frame_probe, scenario], check=True, timeout=20,
                   env={**os.environ, "FMU_STOP_FILE": str(tmp_path / "stop.json"), "FMU_PREVIEW": "0"})
