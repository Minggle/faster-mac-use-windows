# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Compare Phase 0 wait(500)+OCR and native change detection on the same background canvas."""
import argparse
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import tempfile
import time

from guard import BackgroundIntrusionGuard
from run_native_input import background_fixture, ready, running


def request(path, **args):
    start = time.monotonic_ns()
    payload = {"app": "FMUVisualProbe", "window": "Canvas", "ocr": False, **args}
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(str(path))
        client.sendall(json.dumps(payload).encode() + b"\n")
        client.shutdown(socket.SHUT_WR)
        out = client.makefile().read()
    end = time.monotonic_ns()
    if not out or any(s in out for s in ("USER_STOPPED", "Error:", "! errors:")):
        raise RuntimeError(out)
    return out, (end - start) / 1e6, end


def table(out, prior=None):
    result = dict(prior or {}) if "[ocr: delta" in out or "[ocr: unchanged" in out else {}
    for op, label, uid in re.findall(r'(?m)^([+~-]?)\s*@ocr text "([^"]*)" .*?\[(@o\d+)\]', out):
        if op == "-":
            result.pop(uid, None)
        else:
            result[uid] = label
    return result


def stats(values):
    values = sorted(values)
    return {f"p{p}": round(values[math.ceil(len(values)*p/100)-1], 3) for p in (50, 95)}


def run(binary, directory, baseline, n):
    bundle = directory / "FMUVisualProbe.app"
    fixture = bundle / "Contents/MacOS/FMUVisualProbe"
    fixture.parent.mkdir(parents=True)
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": fixture.name, "CFBundlePackageType": "APPL",
        "CFBundleIdentifier": "com.lifanbuilds.fmu.visual-probe", "LSUIElement": True}))
    subprocess.run(["swiftc", "-O", Path(__file__).with_name("VisualFixture.swift"),
                    "-o", fixture], check=True)
    receipt = directory / "events"
    receipt.touch()
    rows = []
    quiet = {}
    os.environ["FMU_PREVIEW"] = "0"
    with BackgroundIntrusionGuard(hz=50, cursor_tolerance_px=0) as guard, \
            background_fixture(bundle, receipt) as initial:
        assert not initial["active"] and not initial["key"]
        for i in range(n):
            path = directory / f"ocr{i}.sock"
            with running(binary, "--daemon", path) as proc:
                ready(proc, path.exists)
                out, ms, _ = request(path, ocr=True)
                previous = table(out)
                if len(previous) < 5:
                    raise RuntimeError(out)
                rows.append(dict(kind="cold_ocr", ocr_ms=ms, output=out))
            path = directory / f"wait{i}.sock"
            with running(binary, "--daemon", path) as proc:
                ready(proc, path.exists)
                for j in range(1 + (n if i == n-1 else 0)):
                    label = "Delivered" if (i+j) % 2 == 0 else "Pending"
                    count = receipt.stat().st_size
                    start = time.monotonic_ns()
                    Path(str(receipt) + ".next").write_text(label)
                    step = (dict(op="wait", ms=500) if baseline else
                            dict(op="waitForVisualChange", timeoutMs=1500))
                    wait, _, detected = request(path, steps=[step])
                    out, ms, end = request(path, ocr=True)
                    if baseline:
                        detected = end  # First actual evidence of the render.
                    event = json.loads(receipt.read_bytes()[count:])
                    assert event["text"] == label
                    full, _, _ = request(path, ocr=True, ocrMode="full")
                    result = table(out, previous if j else None)
                    previous = table(full)
                    if not previous or label not in previous.values():
                        raise RuntimeError(full)
                    row = dict(kind="warm" if j else "cold_wait",
                               render_ms=(event["render"]-start)/1e6,
                               wait_ms=(detected-start)/1e6, lag_ms=(detected-event["render"])/1e6,
                               ocr_ms=ms, total_ms=(end-start)/1e6, output=out, wait=wait, full=full,
                               parity=sorted(result.values()) == sorted(previous.values()),
                               ok=label in result.values() and detected >= event["render"]
                               and (baseline or "# visual_change " in wait))
                    for key in ("capture_ms", "ocr_crop_ratio"):
                        match = re.search(rf"\b{key}=([\d.]+)", out)
                        if match:
                            row[key] = float(match[1])
                    rows.append(row)
                if i == n - 1 and not baseline:
                    # The render must reset quiet time. A fixed 360 ms wait would end too early.
                    offset = receipt.stat().st_size
                    Path(str(receipt) + ".next").write_text("Delivered" if label == "Pending" else "Pending")
                    report, _, end = request(path, steps=[dict(op="waitForVisualQuiet", quietMs=360, timeoutMs=1500)])
                    render = json.loads(receipt.read_bytes()[offset:])["render"]
                    quiet = dict(output=report, after_render_ms=(end - render)/1e6)
    summary = {}
    for kind in ("cold_ocr", "cold_wait", "warm"):
        group = [row for row in rows if row["kind"] == kind]
        metrics = {key: stats([r[key] for r in group]) for key in group[0]
                   if (key.endswith("_ms") or key.endswith("ratio")) and all(key in r for r in group)}
        summary[kind] = dict(n=len(group), **metrics)
    return dict(initial=initial, quiet=quiet, binary=hashlib.sha256(binary.read_bytes()).hexdigest(), baseline=baseline,
                guard=asdict(guard.stop()), summary=summary, ok=sum(r.get("ok", False) for r in rows),
                parity=sum(r.get("parity", False) for r in rows), rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("-n", type=int, default=20)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="fmu-visual-") as tmp:
        data = run(args.binary.resolve(), Path(tmp), args.baseline, args.n)
    args.output.write_text(json.dumps(data, indent=2) + "\n")
    print(json.dumps({k: v for k, v in data.items() if k != "rows"}, indent=2))
    if not args.baseline and (data["quiet"]["after_render_ms"] < 360 or "# visual_quiet " not in data["quiet"]["output"]):
        raise SystemExit(1)
    if not data["guard"]["passed_background_invariant"] or data["parity"] != 2*args.n or data["ok"] != 2*args.n:
        raise SystemExit(1)
