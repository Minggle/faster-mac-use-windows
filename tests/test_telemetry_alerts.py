"""Tests for deterministic threshold alerts in fmu.telemetry."""

from __future__ import annotations

from pathlib import Path

from fmu.telemetry import format_perf_report, summarize_perf_events


def test_summarize_perf_events_emits_alerts_on_errors_latency_and_captcha(tmp_path: Path):
    events = [
        {
            "surface": "chrome",
            "total_ms": 3400 if i >= 8 else 120,
            "errors": ["timeout"] if i >= 8 else [],
            "escalations": ["bot_challenge"] if i < 3 else [],
            "est_tokens": 100,
        }
        for i in range(10)
    ]
    summary = summarize_perf_events(events, days=7, log_dir=tmp_path)
    codes = {a["code"] for a in summary["alerts"]}
    assert codes == {"high_error_rate", "high_p95_latency", "bot_challenge_spike"}
    md = format_perf_report(summary)
    assert "## Alerts (3 tripped)" in md
    assert "high_error_rate" in md
