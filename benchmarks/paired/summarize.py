# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Render the complete protocol 1 ledger as Markdown. No desktop dependencies."""

from collections import defaultdict
import json
import math
from pathlib import Path
import sys

SIGNALS = "pointer key_focus raise input clipboard space dialog activation".split()


def clear(row):
    return (
        row["status"] == "complete"
        and row.get("samples", 0) > 0
        and row.get("canaries") == row["samples"]
        and not row.get("interrupted")
        and all(row.get("signals", {}).get(k) is False for k in SIGNALS)
    )


def wilson(k, n):
    if not n:
        return "—"
    z = 1.96
    p = k / n
    a = p + z * z / (2 * n)
    b = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    return (
        "–".join(f"{100 * x / (1 + z * z / n):.0f}" for x in (max(0, a - b), a + b))
        + "%"
    )


def q(values, percentile=50):
    xs = sorted(values)
    return f"{xs[math.ceil(len(xs) * percentile / 100) - 1]:g}" if xs else "—"


def stats(rows):
    jobs = [r for r in rows if r["status"] != "unavailable"]
    good = [r for r in jobs if r["status"] == "complete"]
    k = sum(map(clear, jobs))
    ms = [r["ms"] for r in good]
    return [
        len(rows) - len(jobs),
        f"{len(good)}/{len(jobs)}",
        f"{k}/{len(jobs)} ({wilson(k, len(jobs))})",
        q(ms),
        q(ms, 95),
        *(
            q(r[key] for r in good)
            for key in ("calls", "payload_tokens", "input_tokens")
        ),
    ]


def table(header, rows):
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for row in rows:
        print("| " + " | ".join(map(str, row)) + " |")


def summarize(rows):
    groups = defaultdict(dict)
    for row in rows:
        key = (row["task"], row["phase"], row["arm"])
        if row["seed"] in groups[key]:
            raise ValueError(f"duplicate seed in {key}")
        groups[key][row["seed"]] = row
    pairs = [(t, p) for t in ("form", "edit", "export") for p in ("cold", "warm")]
    keys = [(*pair, arm) for pair in pairs for arm in ("fmu", "driver")]
    repeat = [("repeat", p, "fmu") for p in ("first", "second")]
    if set(groups) != set(keys + repeat) or any(
        set(g) != set(range(10)) for g in groups.values()
    ):
        raise ValueError(
            "expected all 140 rows, including failures and unavailable jobs"
        )
    print("# Protocol 1 · local desktop results\n")
    print(
        "See the [run notes and limitations](README.md) before comparing routes. Each task/phase/tool row in the first table starts with 10 scheduled jobs. Unavailable jobs never entered timing. The completion and clean-pass denominators count attempts. Parentheses show Wilson 95% intervals for clean passes. Latency and token columns include completed jobs only. All quantiles use nearest rank.\n"
    )
    metrics = [
        "Unavailable",
        "Done",
        "Clean",
        "p50 ms",
        "p95 ms",
        "Calls p50",
        "Returned tokens p50",
        "Input tokens p50",
    ]
    table(
        ["Task", "Job", "Tool", *metrics],
        ([*key, *stats(groups[key].values())] for key in keys),
    )
    print(
        "\n## Matched differences\n\nFMU minus Driver, median of individual differences. Negative numbers mean less time or fewer tokens for FMU in these scripts. Only complete pairs enter.\n"
    )
    matched = []
    for task, phase in pairs:
        a, b = (groups[task, phase, arm] for arm in ("fmu", "driver"))
        both = [
            (x, b[i])
            for i, x in a.items()
            if x["status"] == b[i]["status"] == "complete"
        ]
        matched.append(
            [
                task,
                phase,
                len(both),
                *(
                    q(x[k] - y[k] for x, y in both)
                    for k in ("ms", "payload_tokens", "input_tokens")
                ),
            ]
        )
    table(["Task", "Job", "Pairs", "Δ ms", "Δ returned", "Δ input"], matched)
    print(
        "\n## Disturbances during attempts\n\nCells show detected / unknown counts. Setup inputs count events between jobs, including prior teardown. A restore means the foreground window needed reactivation before timing.\n"
    )
    signals = []
    for arm in ("fmu", "driver", "repeat"):
        jobs = [
            r
            for r in rows
            if (
                ("repeat" if r["task"] == "repeat" else r["arm"]) == arm
                and r["status"] != "unavailable"
            )
        ]
        counts = []
        for k in SIGNALS:
            flags = [r.get("signals", {}).get(k) for r in jobs]
            counts.append(f"{flags.count(True)}/{flags.count(None)}")
        signals.append(
            [
                arm,
                len(jobs),
                *counts,
                sum(r["setup_inputs"] for r in jobs),
                sum(r["restore_before_job"] for r in jobs),
            ]
        )
    table(["Tool", "Timed", *SIGNALS, "Setup inputs", "Restores"], signals)
    print(
        "\n## Separate learned HTTP lane\n\nTwenty independent CLI processes after tab closure. Wall time includes launch, token counting and JSON validation. The engine timer comes from the site result. No Driver comparison.\n"
    )
    reads = [r for key in repeat for r in groups[key].values()]
    times = [r["engine_ms"] for r in reads if r["status"] == "complete"]
    table(
        [*metrics, "Engine p50 ms", "Engine p95 ms"],
        [[*stats(reads), q(times), q(times, 95)]],
    )


if __name__ == "__main__":
    summarize([json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()])
