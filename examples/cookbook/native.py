# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Batch AX edits against a temporary app without touching Calculator or user documents."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import tempfile

from orders import environment


def build(root):
    target = root / ("Orders" + root.name[-6:])
    subprocess.run(
        ["swiftc", Path(__file__).with_name("Orders.swift"), "-o", target], check=True
    )
    return target


@contextmanager
def launch(target):
    receipt = target.parent / "receipt"
    receipt.unlink(missing_ok=True)
    with subprocess.Popen([target, receipt], stdout=subprocess.PIPE, text=True) as app:
        try:
            window = int(app.stdout.readline())
            yield app.pid, window, receipt
        finally:
            app.terminate()


def batch(name, ticket):
    return {
        "app": name,
        "steps": [
            {"op": "fill", "name": "Ticket", "value": ticket},
            {"op": "click", "name": "Save"},
        ],
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        root = Path(tmp)
        binary = build(root)
        env = environment(root)
        with launch(binary) as (_, _, path):
            try:
                subprocess.run(
                    ["fmu", json.dumps(batch(binary.name, "T42"))],
                    check=True,
                    env=env,
                    timeout=20,
                )
                assert path.read_text() == "T42"
                print("App verified ticket T42")
            finally:
                subprocess.run(["fmu", "--shutdown"], check=True, env=env)
