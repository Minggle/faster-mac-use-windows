# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Exercise native requests with synthetic AX, input, capture and Vision endpoints."""

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fmu.cua_runtime import AppHandle, CuaNamespace


def test_session_reads_and_explicit_full():
    mac = Mock()
    mac.execute.side_effect = lambda req: "diff" if req.get("diff") else "full"
    session = SimpleNamespace(defer_handle_init=False)
    cua = CuaNamespace(SimpleNamespace(mac=mac, _agents={"default": session}))
    handle = cua.getApp("Pane")
    assert handle.initial_state == "full"
    assert handle.flush() == "diff"
    for deferred in (False, True):
        session.defer_handle_init = deferred
        assert cua.getApp("Pane").initial_state == "diff"
        assert cua.getApp("Pane", full=True).initial_state == "full"
        assert cua.getApp("Pane").snapshot() == "full"
        assert handle.flush(full=True) == "full"
        assert handle.snapshot(rootUid="@a71") == "full"
        assert mac.execute.call_args.args[0]["rootUid"] == "@a71"
    assert cua.getApp("Pane", window="Second", allowCrossSpace=True).initial_state == "full"
    assert mac.execute.call_args.args[0]["allowCrossSpace"] is True


def test_gesture_opt_in_is_per_step():
    mac = Mock()
    app = AppHandle(SimpleNamespace(mac=mac), "Fixture", defer_init=True)
    app.drag(1, 2, 3, 4).longPress("@a1").drag("up", allowForegroundFallback=True)
    app.longPressRel(0.5, 0.5, allowForegroundFallback=True).flush()
    steps = mac.execute.call_args.args[0]["steps"]
    assert [s.get("allowForegroundFallback") for s in steps] == [None, None, True, True]


def test_cropped_image_and_ocr_handoff():
    clip = {"x": 12, "y": 8, "w": 100, "h": 32}
    mac = Mock()
    app = AppHandle(SimpleNamespace(mac=mac), "Fixture", defer_init=True)
    mac.execute.return_value = '# screenshot path="/tmp/icon.png" size=200x64 clip=12,8,100,32'
    assert app.screenshotValue({"path": "/tmp/icon.png", "clip": clip}) == "/tmp/icon.png"
    assert mac.execute.call_args.args[0]["steps"] == [{"op": "screenshot", "clip": clip, "value": "/tmp/icon.png"}]
    mac.execute.return_value = '# app="Fixture"\n@ocr text "Save" (41,20) [@o1]\n= unchanged'
    assert app.ocrValue(clip=clip) == '@ocr text "Save" (41,20) [@o1]'
    assert mac.execute.call_args.args[0]["steps"] == [{"op": "ocr", "clip": clip}]
    assert mac.execute.call_count == 2
    app.screenshot(clip=clip).ocr(clip=clip).flush()
    assert mac.execute.call_args.args[0]["steps"] == [{"op": op, "clip": clip} for op in ("screenshot", "ocr")]


@pytest.fixture(scope="session")
def native_fixture(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("Swift macOS frameworks required")
    directory = tmp_path_factory.mktemp("native")
    source = Path(__file__).parents[1] / "src/fmu/native/fmu_ax.swift"
    swift = source.read_text().split("enum DecodedBatchRequest")[0]
    # Link the request dispatcher and algorithms against the in-memory framework fixtures.
    for start, end in [
        ("func axString(", "let interactiveRoles:"),
        ("let axObserverCallback:", "func wakeLazyAXIfNeeded("),
        ("func isProcessAndAXAlive(", "func offSpaceWindows("),
        ("func hasReadyAXWindow(", "func extractWindowWebMetadata("),
        ("func quartzWindowInfo(", "func configureVisionTextRequest("),
        ("func recognizeText(", "func recognizeTextWithFallback("),
        ("let fmuPrefsPath:", "enum FMUIcon"),
        ("final class FMUHighlightView:", "func scrollAXPane("),
        ("func handleControlRequest(", "func executeRequest("),
    ]:
        swift = swift[:swift.index(start)] + swift[swift.index(end, swift.index(start)):]
    swift = swift.replace("event.postToPid(pid)", "fixturePost(event, to: pid)")
    swift = swift.replace("event.post(tap: .cghidEventTap)", 'fatalError("unexpected foreground event")')
    probe = directory / "probe.swift"
    binary = directory / "probe"
    probe.write_text(swift + Path(__file__).with_name("native_reliability.swift").read_text())
    subprocess.run(["swiftc", str(probe), "-o", str(binary)], check=True, timeout=90)
    return binary


@pytest.mark.live_macos
@pytest.mark.parametrize("scenario", [
    "streams", "coldWait", "retry", "fallback", "recheck", "ring", "published",
    "coverage", "order", "limits", "lazy", "policy", "click", "cache", "vision", "spaces", "diff",
])
def test_native_request(native_fixture, scenario):
    subprocess.run([str(native_fixture), scenario], cwd=native_fixture.parent, check=True, timeout=10)
