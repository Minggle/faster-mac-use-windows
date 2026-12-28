# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.fixture(scope="module")
def standalone(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("macOS frameworks required")
    binary = tmp_path_factory.mktemp("standalone") / "fmu-ax"
    source = Path(__file__).parents[1] / "src/fmu/native/fmu_ax.swift"
    subprocess.run(["swiftc", str(source), "-o", str(binary)], check=True, timeout=90)
    return binary


@pytest.mark.live_macos
@pytest.mark.parametrize("control,value,expected", [
    ("menuOutline", True, "Reset Agent State"),
    ("menuAction", "Missing fixture item", "Error: no actionable menu item"),
    ("dumpUiSnapshots", None, "# fmu-ui-snapshots"),
])
def test_standalone_controls_on_main_thread(standalone, tmp_path, control, value, expected):
    snapshots = tmp_path / "snapshots"
    payload = json.dumps({control: value if value is not None else str(snapshots)})
    # Force the standalone path even if another test started an AX helper.
    env = {**os.environ, "FMU_AX_SOCK": str(Path.home() / "standalone.sock")}
    result = subprocess.run([standalone, payload], env=env, text=True, capture_output=True, timeout=8, check=True)
    assert expected in result.stdout
    if control == "dumpUiSnapshots":
        assert snapshots.is_dir()
