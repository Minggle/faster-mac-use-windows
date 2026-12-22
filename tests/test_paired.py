# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Offline checks for the recipe contracts and the paired ledger."""

import json
from pathlib import Path
import subprocess
import sys
import pytest

HERE = Path(__file__).resolve().parents[1] / "benchmarks/paired"
sys.path.insert(0, str(HERE))
import run as paired  # noqa: E402
import summarize  # noqa: E402


def test_schedule():
    jobs = list(paired.schedule(10))
    assert jobs == list(paired.schedule(10))
    assert len(set(jobs)) == len(jobs) == 60
    for left, right in zip(jobs[::2], jobs[1::2]):
        assert left[:2] == right[:2] and left[2] != right[2]
    assert {row[2] for row in jobs[::2]} == set(paired.ARMS)


def test_native_batch():
    assert paired.native.batch("Orders", "T42") == {
        "app": "Orders",
        "steps": [
            {"op": "fill", "name": "Ticket", "value": "T42"},
            {"op": "click", "name": "Save"},
        ],
    }


def test_tokens_and_quantiles():
    assert paired.tokens([("ab", "123"), ("c", "456")], list) == dict(
        calls=2, input_tokens=8, payload_tokens=6
    )
    assert summarize.q(range(1, 11)) == "5"
    assert summarize.q(range(1, 11), 95) == "10"
    assert summarize.wilson(10, 10) == "72–100%"
    assert summarize.stats([dict(status="unavailable"), dict(status="failed")])[:3] == [
        1,
        "0/1",
        "0/1 (0–79%)",
    ]


def test_eight_signals_required():
    signals = dict.fromkeys(summarize.SIGNALS, False)
    assert len(signals) == 8
    job = dict(status="complete", signals=signals, samples=3, canaries=3)
    assert summarize.clear(job)
    for name in summarize.SIGNALS:
        for value in [True, None]:
            assert not summarize.clear(dict(job, signals={**signals, name: value}))
    assert not summarize.clear(dict(job, signals={}))
    assert not summarize.clear(dict(job, canaries=2))
    assert not summarize.clear(dict(job, status="failed"))


def test_ledger():
    raw = HERE / "rows.jsonl"
    rows = [json.loads(line) for line in raw.read_text().splitlines()]
    expected = [(s, t, a, p) for s, t, a in paired.schedule(10) for p in paired.PHASES]
    assert [
        (r["seed"], r["task"], r["arm"], r["phase"])
        for r in rows
        if r["task"] != "repeat"
    ] == expected
    with pytest.raises(ValueError):
        summarize.summarize(rows[:-1])
    with pytest.raises(ValueError):
        summarize.summarize(rows + [rows[0]])
    assert (
        subprocess.check_output([sys.executable, HERE / "summarize.py", raw], text=True)
        == (HERE / "RESULTS.md").read_text()
    )
