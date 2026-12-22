# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Benchmark a built fmu-ax against a disposable two-window AppKit mouse target."""

import argparse
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import math
import os
import plistlib
from pathlib import Path
import socket
import subprocess
import tempfile
import time

from guard import BackgroundIntrusionGuard


@contextmanager
def running(*argv):
    proc = subprocess.Popen(argv, env={**os.environ, "FMU_MENUBAR": "0"})
    try:
        yield proc
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def ready(proc, check):
    deadline = time.monotonic() + 5
    while not check():
        if proc.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError(f"Startup failed: {proc.args}")
        time.sleep(0.01)


@contextmanager
def background_fixture(bundle, receipt):
    proc = subprocess.Popen(["open", "-gnW", bundle, "--args", receipt])
    try:
        ready(proc, lambda: receipt.read_bytes().endswith(b"\n"))
        yield json.loads(receipt.read_text())
    finally:
        receipt.unlink()
        proc.wait(timeout=5)


def click(path, options):
    step = {"op": "click", "name": "Input probe", **options}
    req = {"app": "FMUInputProbe", "window": "Secondary", "steps": [step], "ocr": False}
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(10)
        client.connect(str(path))
        client.sendall(json.dumps(req).encode() + b"\n")
        client.shutdown(socket.SHUT_WR)
        return client.makefile().read()


def trial(path, receipt, target, kind, **options):
    offset = receipt.stat().st_size
    start = time.perf_counter()
    response = click(path, options)
    elapsed = (time.perf_counter() - start) * 1000
    if "USER_STOPPED" in response or response.startswith("Error:"):
        raise RuntimeError(response)
    events = [json.loads(line) for line in receipt.read_bytes()[offset:].splitlines()]
    button = ["left", "right", "middle"].index(options.get("button", "left"))
    expected = [(target, down, button, n, bool(options.get("modifiers")))
                for n in range(1, options.get("clicks", 1) + 1) for down in (True, False)]
    actual = [(e["window"], e["down"], e["button"], e["count"], e["shift"]) for e in events]
    delivered = actual == expected and all(not e["active"] and not e["key"] for e in events)
    return dict(kind=kind, ms=round(elapsed, 3), delivered=delivered, events=events,
                ok=delivered and "! errors:" not in response, response=response)


def run(binary, directory, pilot):
    bundle = directory / "FMUInputProbe.app"
    fixture = bundle / "Contents/MacOS/FMUInputProbe"
    fixture.parent.mkdir(parents=True)
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": fixture.name, "CFBundlePackageType": "APPL",
        "CFBundleIdentifier": "com.lifanbuilds.fmu.input-probe", "LSUIElement": True}))
    subprocess.run(["swiftc", "-O", Path(__file__).with_name("InputFixture.swift"), "-o", fixture], check=True)
    receipt = directory / "events"
    receipt.touch()
    rows = []
    with background_fixture(bundle, receipt) as initial:
        if initial["active"] or initial["key"]:
            raise RuntimeError(f"Fixture did not start in background: {initial}")
        target = initial["ready"][1]
        guard = BackgroundIntrusionGuard(hz=50, cursor_tolerance_px=0)
        with guard:
            boots = 1 if pilot else 5
            for index in range(boots):
                path = directory / f"{index}.sock"
                with running(binary, "--daemon", path) as daemon:
                    ready(daemon, path.exists)
                    rows.append(trial(path, receipt, target, "cold"))
                    if index == boots - 1:
                        for _ in range(1 if pilot else 20):
                            rows.append(trial(path, receipt, target, "warm"))
                        for kind, options in [("right", dict(button="right")), ("double", dict(clicks=2)),
                                              ("shift", dict(modifiers=["shift"])), ("middle", dict(button="middle")),
                                              ("triple", dict(clicks=3))]:
                            rows.append(trial(path, receipt, target, kind, **options))
        report = asdict(guard.stop())
    summary = {}
    for kind in dict.fromkeys(row["kind"] for row in rows):
        group = [row for row in rows if row["kind"] == kind]
        times = sorted(row["ms"] for row in group)
        summary[kind] = dict(n=len(group), delivered=sum(row["delivered"] for row in group),
                             verified=sum(row["ok"] for row in group),
                             p50_ms=times[math.ceil(.5 * len(times)) - 1],
                             p95_ms=times[math.ceil(.95 * len(times)) - 1])
    return dict(sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), initial=initial,
                guard=report, summary=summary, trials=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="fmu-input-") as tmp:
        result = run(args.binary.resolve(), Path(tmp), args.pilot)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "trials"}, indent=2))
    if not result["guard"]["passed_background_invariant"] or not all(r["ok"] for r in result["trials"]):
        raise SystemExit(1)
