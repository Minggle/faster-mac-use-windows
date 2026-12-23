# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Zero-overhead, privacy-safe performance & invocation telemetry for Faster Mac Use (fmu).

Writes structured JSONL records to ``~/.fmu/logs/perf-YYYY-MM-DD.jsonl`` (overridable via
``FMU_LOG_DIR``; disableable via ``FMU_LOG=0``) and provides ``build_perf_report()`` for
automated latency, token-footprint, diff-efficiency, and error/escalation bottleneck reviews.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import queue
import re
import threading
from typing import Any
from urllib.parse import urlparse

DEFAULT_RETENTION_DAYS = 30
REDACTED_URL_TARGET = "<redacted-url>"
_SUPPORTED_URL_SCHEMES = {"http", "https", "ws", "wss"}
_NON_NETWORK_SCHEMES = {
    "about",
    "blob",
    "chrome",
    "chrome-extension",
    "data",
    "javascript",
    "mailto",
    "vbscript",
}
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_QUOTED_PATH_RE = re.compile(
    r'"(?:[A-Za-z]:[\\/]|\\\\[^\\\s"\';)]+[\\/]|/(?:Users|private|var|tmp|home)/)[^"\r\n]*"'
    r"|'(?:[A-Za-z]:[\\/]|\\\\[^\\\s\"';)]+[\\/]|/(?:Users|private|var|tmp|home)/)[^'\r\n]*'"
)
_PATH_SEGMENT_WORD = r"(?:[^\s\"';():\\/&?#,]|:(?=[^\s\"';()\\/&?#,])|\([^\r\n\"';()\\/&?#,]*\))+"
_PATH_TOKEN_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\[^\\\s\"';)]+[\\/]|/(?:Users|private|var|tmp|home)/)"
    + _PATH_SEGMENT_WORD
    + r"(?:(?: +"
    + _PATH_SEGMENT_WORD
    + r")*[\\/]+"
    + _PATH_SEGMENT_WORD
    + r")*[\\/]?"
)
_SENSITIVE_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(cvv|cvc|password|passcode|pin|secret|token|otp)(?![A-Za-z0-9])"
    r"((?:\\\"|\"|')?\s*[:=]\s*)"
    r"(?:\\\"(?:\\.|[^\"])*\\\"|\"(?:\\.|[^\"])*\"|'(?:\\.|[^'])*'|(?:Bearer\s+)?[^\s,;}\]&]+)"
)
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_SECRET_TOKEN_RE = re.compile(
    r"(?:\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|afh_v1_[A-Za-z0-9_-]+"
    r"|\bgh[pousr]_[A-Za-z0-9_]{36,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{22,}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
    r"|\bsk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9_-]{20,}\b"
    r"|\bxox[bpors]-[A-Za-z0-9-]{10,}\b)"
)
_BEARER_TOKEN_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{20,}")

_log_queue: queue.SimpleQueue[tuple[Path | None, str | threading.Event]] = queue.SimpleQueue()
_writer_started = False
_writer_lock = threading.Lock()
_pruned_dirs: set[str] = set()
_telemetry_ctx = threading.local()


_UNSET = object()


def set_telemetry_context(
    *,
    entrypoint: Any = _UNSET,
    batch_id: Any = _UNSET,
    project: Any = _UNSET,
) -> tuple[str | None, str | None, str | None]:
    """Attach caller entrypoint ('repl', 'parallel', 'steps'), batch_id, and project name to thread-local telemetry."""
    prev_ep = getattr(_telemetry_ctx, "entrypoint", None)
    prev_bid = getattr(_telemetry_ctx, "batch_id", None)
    prev_proj = getattr(_telemetry_ctx, "project", None)
    if entrypoint is not _UNSET:
        _telemetry_ctx.entrypoint = entrypoint
    if batch_id is not _UNSET:
        _telemetry_ctx.batch_id = batch_id
    if project is not _UNSET:
        _telemetry_ctx.project = project
    return prev_ep, prev_bid, prev_proj


def reset_telemetry_context(prev: tuple[Any, ...]) -> None:
    _telemetry_ctx.entrypoint = prev[0] if len(prev) > 0 else None
    _telemetry_ctx.batch_id = prev[1] if len(prev) > 1 else None
    if len(prev) > 2:
        _telemetry_ctx.project = prev[2]


def telemetry_enabled() -> bool:
    val = os.environ.get("FMU_LOG", "1").strip().lower()
    return val not in ("0", "false", "off", "no")


def get_log_dir() -> Path:
    custom = os.environ.get("FMU_LOG_DIR", "").strip()
    if custom:
        base = Path(custom).expanduser()
    else:
        fmu_home = Path(os.environ.get("FMU_HOME", str(Path.home() / ".fmu"))).expanduser()
        base = fmu_home / "logs"
    base.mkdir(parents=True, exist_ok=True)
    return base


def sanitize_url_target(raw_url: str | None) -> str:
    """Return ``host/path`` without query strings, fragments, or embedded credentials."""
    if not raw_url:
        return ""
    s = str(raw_url).strip()
    if not s:
        return ""
    if s in ("about:blank", "*"):
        return s
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in s):
        return REDACTED_URL_TARGET
    if s.lower().startswith("file:"):
        return "file://<local>"
    pre_query = s.split("?", 1)[0].split("#", 1)[0]
    if "\\" in pre_query:
        return REDACTED_URL_TARGET

    if s.startswith("//"):
        candidate = f"https:{s}"
    elif "://" in s:
        candidate = s
    else:
        m = _SCHEME_PREFIX_RE.match(s)
        if m:
            scheme_cand = m.group(1).lower()
            if scheme_cand in _NON_NETWORK_SCHEMES:
                return REDACTED_URL_TARGET
            authority_part = pre_query.split("/", 1)[0]
            if "@" not in authority_part:
                port_part = s[m.end() :].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
                if not port_part.isdigit():
                    return REDACTED_URL_TARGET
        candidate = f"https://{s}"

    try:
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in _SUPPORTED_URL_SCHEMES:
            return REDACTED_URL_TARGET
        netloc = parsed.netloc or ""
        if "\\" in netloc:
            return REDACTED_URL_TARGET
        host = (parsed.hostname or "").lower().strip()
        if not host:
            return REDACTED_URL_TARGET
        hostport = netloc.rsplit("@", 1)[-1]
        if hostport.startswith("["):
            bracket_end = hostport.find("]")
            if bracket_end == -1:
                return REDACTED_URL_TARGET
            raw_port_suffix = hostport[bracket_end + 1 :]
        else:
            raw_port_suffix = f":{hostport.split(':', 1)[1]}" if ":" in hostport else ""
        if raw_port_suffix == ":":
            return REDACTED_URL_TARGET
        port_num = parsed.port
        if port_num is not None and not (1 <= port_num <= 65535):
            return REDACTED_URL_TARGET
        host_fmt = f"[{host}]" if ":" in host else host
        port_fmt = f":{port_num}" if port_num is not None and port_num not in (80, 443) else ""
        path = parsed.path or "/"
        if not path.startswith("/"):
            path = f"/{path}"
        if len(path) > 64:
            path = path[:61] + "..."
        return f"{host_fmt}{port_fmt}{path}"
    except ValueError:
        return REDACTED_URL_TARGET


def _is_luhn_payment_card(raw: str) -> bool:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not (13 <= len(digits) <= 19) or len(set(digits)) <= 1:
        return False
    first = digits[0]
    if first not in ("3", "4", "5", "6"):
        if not (len(digits) == 16 and 2221 <= int(digits[:4]) <= 2720):
            return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def sanitize_error(err: Any) -> str:
    """Strip local filesystem paths, payment cards, and secrets so logs never leak sensitive values."""
    msg = str(err or "").replace("\n", " ").strip()
    msg = _BEARER_TOKEN_RE.sub(r"\1<redacted-secret>", msg)
    msg = _SECRET_TOKEN_RE.sub("<redacted-secret>", msg)
    msg = _CARD_CANDIDATE_RE.sub(
        lambda m: "<redacted-card>" if _is_luhn_payment_card(m.group(0)) else m.group(0),
        msg,
    )
    msg = _SENSITIVE_KV_RE.sub(r"\1\2<redacted>", msg)
    msg = _QUOTED_PATH_RE.sub(lambda m: f"{m.group(0)[0]}<path>{m.group(0)[-1]}", msg)
    msg = _PATH_TOKEN_RE.sub("<path>", msg)
    return msg[:220]


def _prune_old_logs(log_dir: Path) -> None:
    key = str(log_dir)
    if key in _pruned_dirs:
        return
    _pruned_dirs.add(key)
    try:
        keep_days = max(1, int(os.environ.get("FMU_LOG_RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS))))
    except ValueError:
        keep_days = DEFAULT_RETENTION_DAYS
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=keep_days)
    try:
        for p in log_dir.glob("perf-*.jsonl"):
            m = re.match(r"^perf-(\d{4}-\d{2}-\d{2})\.jsonl$", p.name)
            if not m:
                continue
            try:
                fdate = datetime.strptime(m.group(1), "%Y-%m-%d").date()
                if fdate < cutoff:
                    p.unlink(missing_ok=True)
            except ValueError:
                continue
    except OSError:
        pass


def _append_line(file_path: Path, line: str) -> None:
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(file_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (line + "\n").encode("utf-8", errors="replace"))
        finally:
            os.close(fd)
    except OSError:
        pass


def _writer_loop() -> None:
    while True:
        file_path, item = _log_queue.get()
        if file_path is None:
            if isinstance(item, threading.Event):
                item.set()
            continue
        if isinstance(item, str):
            _append_line(file_path, item)


def _ensure_writer() -> None:
    global _writer_started
    if _writer_started:
        return
    with _writer_lock:
        if not _writer_started:
            t = threading.Thread(target=_writer_loop, name="fmu-telemetry-writer", daemon=True)
            t.start()
            _writer_started = True


def native_visual_metrics(header: str) -> dict[str, str | float]:
    metrics: dict[str, str | float] = {}
    for key, value in re.findall(r"\b(capture_source|capture_ms|ocr_crop_ratio|visual_wait_ms)=(\S+)", header):
        if key == "capture_source":
            if value in ("scstream_ring", "scscreenshot"):
                metrics[key] = value
        elif re.fullmatch(r"\d+(?:\.\d+)?", value):
            metrics[key] = float(value)
    return metrics


def record_perf_event(event: dict[str, Any], *, sync: bool = False) -> None:
    """Record a single structured performance event without blocking the hot path.

    Pass ``sync=True`` for short-lived one-shot CLI processes (e.g. direct ``fmu-ax`` calls)
    that exit immediately after returning.
    """
    if not telemetry_enabled():
        return
    try:
        now = datetime.now(timezone.utc)
        log_dir = get_log_dir()
        _prune_old_logs(log_dir)
        ctx_ep = getattr(_telemetry_ctx, "entrypoint", None)
        ctx_bid = getattr(_telemetry_ctx, "batch_id", None)
        ctx_proj = getattr(_telemetry_ctx, "project", None)
        ctx_fields: dict[str, Any] = {}
        if ctx_ep and "entrypoint" not in event and event.get("surface") in ("web", "app"):
            ctx_fields["entrypoint"] = ctx_ep
        if ctx_bid and "batch_id" not in event and event.get("surface") in ("web", "app"):
            ctx_fields["batch_id"] = ctx_bid
        if ctx_proj and "project" not in event and event.get("surface") in ("web", "app", "headlessify"):
            ctx_fields["project"] = ctx_proj
        payload: dict[str, Any] = {
            "ts": now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            **ctx_fields,
            **event,
        }
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        target_file = log_dir / f"perf-{now.strftime('%Y-%m-%d')}.jsonl"
        if sync:
            _append_line(target_file, line)
        else:
            _ensure_writer()
            _log_queue.put_nowait((target_file, line))
    except (OSError, TypeError, ValueError, queue.Full):
        return


def flush_telemetry(timeout: float = 0.5) -> None:
    """Wait for all queued background telemetry lines to finish writing to disk."""
    if not _writer_started:
        return
    done = threading.Event()
    _log_queue.put_nowait((None, done))
    done.wait(timeout=max(0.05, timeout))


def clear_perf_logs(log_dir: Path | None = None) -> int:
    """Flush queued telemetry and remove all perf-*.jsonl session log files in log_dir."""
    flush_telemetry()
    base = log_dir or get_log_dir()
    _pruned_dirs.discard(str(base))
    if not base.is_dir():
        return 0
    removed = 0
    for p in list(base.glob("perf-*.jsonl")):
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def load_perf_events(days: int = 7, log_dir: Path | None = None) -> list[dict[str, Any]]:
    base = log_dir or get_log_dir()
    if not base.is_dir():
        return []
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=max(1, days))
    cutoff_date = cutoff_dt.date()
    events: list[dict[str, Any]] = []
    for p in sorted(base.glob("perf-*.jsonl")):
        m = re.match(r"^perf-(\d{4}-\d{2}-\d{2})\.jsonl$", p.name)
        if m:
            try:
                fdate = datetime.strptime(m.group(1), "%Y-%m-%d").date()
                if fdate < cutoff_date:
                    continue
            except ValueError:
                pass
        try:
            for raw_line in p.read_text(encoding="utf-8", errors="replace").split("\n"):
                raw_line = raw_line.strip(" \t\r")
                if not raw_line:
                    continue
                try:
                    rec = json.loads(raw_line)
                    if isinstance(rec, dict):
                        events.append(rec)
                except ValueError:
                    continue
        except OSError:
            continue
    return events


def summarize_perf_events(events: list[dict[str, Any]], *, days: int = 7, log_dir: Path | None = None) -> dict[str, Any]:
    base = log_dir or get_log_dir()
    total_calls = len(events)
    if total_calls == 0:
        return {
            "window_days": days,
            "log_dir": str(base),
            "total_calls": 0,
            "surfaces": {},
            "entrypoints": {},
            "phases_avg_ms": {},
            "tokens": {"avg": 0, "p95": 0, "max": 0, "diff_or_unchanged_ratio": 0.0, "eval_truncations": 0},
            "cold_starts": 0,
            "error_calls": 0,
            "escalations": {},
            "slowest_targets": [],
            "top_errors": [],
            "recommendations": ["No telemetry events recorded yet in the selected window."],
        }

    replan_aborts = expect_verified = 0
    by_surface: dict[str, list[float]] = defaultdict(list)
    entrypoint_counts: Counter[str] = Counter()
    phase_sums: dict[str, float] = defaultdict(float)
    phase_counts: dict[str, int] = defaultdict(int)
    target_latencies: dict[str, list[float]] = defaultdict(list)
    target_tokens: dict[str, list[int]] = defaultdict(list)
    tokens_all: list[float] = []
    mode_counts: Counter[str] = Counter()
    esc_counts: Counter[str] = Counter()
    err_counts: Counter[str] = Counter()
    cold_starts = 0
    error_calls = 0
    eval_truncations = 0

    for ev in events:
        surf = str(ev.get("surface") or "unknown")
        bridge = str(ev.get("bridge") or "")
        surf_key = f"{surf}:{bridge}" if bridge else surf
        timings = ev.get("timings_ms") if isinstance(ev.get("timings_ms"), dict) else {}
        tot = float(timings.get("total", ev.get("total_ms", 0.0)) or 0.0)
        by_surface[surf_key].append(tot)
        replan_aborts += ev.get("replan_aborts", 0)
        expect_verified += ev.get("expect_verified", 0)

        ep = str(ev.get("entrypoint") or ("steps" if surf in ("web", "app") else ""))
        if ep:
            entrypoint_counts[ep] += 1
        if ev.get("truncated_eval"):
            eval_truncations += 1

        for pk, pv in timings.items():
            if pk in ("total", "capture_source", "ocr_crop_ratio"):
                continue
            try:
                fval = float(pv)
                phase_sums[pk] += fval
                phase_counts[pk] += 1
            except (TypeError, ValueError):
                pass

        tgt = str(ev.get("target") or "").strip()
        if tgt:
            target_latencies[tgt].append(tot)

        est_tok = int(ev.get("est_tokens") or 0)
        if est_tok > 0:
            tokens_all.append(float(est_tok))
            if tgt:
                target_tokens[tgt].append(est_tok)

        mout = str(ev.get("mode_out") or "")
        if mout:
            mode_counts[mout] += 1

        if ev.get("cold_start"):
            cold_starts += 1

        errs = ev.get("errors") if isinstance(ev.get("errors"), list) else []
        if int(ev.get("error_count") or 0) > 0 or errs:
            error_calls += 1
            for e in errs:
                err_counts[str(e)] += 1

        escs = ev.get("escalations") if isinstance(ev.get("escalations"), list) else []
        for esc_r in escs:
            esc_counts[str(esc_r)] += 1

    surfaces_summary: dict[str, dict[str, Any]] = {}
    for sk, vals in sorted(by_surface.items(), key=lambda kv: -len(kv[1])):
        svals = sorted(vals)
        surfaces_summary[sk] = {
            "calls": len(svals),
            "avg_ms": round(sum(svals) / len(svals), 2),
            "p50_ms": _percentile(svals, 50),
            "p95_ms": _percentile(svals, 95),
            "p99_ms": _percentile(svals, 99),
            "max_ms": round(svals[-1], 2),
        }

    phases_avg = {
        k: round(phase_sums[k] / phase_counts[k], 2)
        for k in sorted(phase_sums.keys())
        if phase_counts[k] > 0
    }

    sorted_toks = sorted(tokens_all)
    obs_total = sum(mode_counts[m] for m in ("unchanged", "diff", "snapshot"))
    compact_hits = mode_counts["unchanged"] + mode_counts["diff"]
    diff_ratio = round(compact_hits / obs_total, 3) if obs_total > 0 else 0.0

    slowest_targets = []
    for tgt, vals in target_latencies.items():
        svals = sorted(vals)
        toks = target_tokens.get(tgt) or [0]
        slowest_targets.append(
            {
                "target": tgt,
                "calls": len(svals),
                "p50_ms": _percentile(svals, 50),
                "p95_ms": _percentile(svals, 95),
                "max_ms": round(svals[-1], 2),
                "avg_tokens": round(sum(toks) / len(toks), 1),
            }
        )
    slowest_targets.sort(key=lambda x: (-float(x["p95_ms"]), -int(x["calls"])))

    recommendations: list[str] = []
    if phases_avg.get("in_page_settle", 0.0) > 35.0:
        recommendations.append(
            f"DOM settle wait averages {phases_avg['in_page_settle']}ms — consider tuning waitQuietDom(quietMs, maxWaitMs) or passing settle=false on read-only batches."
        )
    if phases_avg.get("bridge_overhead", 0.0) > 25.0:
        recommendations.append(
            f"Extension/CDP bridge IPC averages {phases_avg['bridge_overhead']}ms — batch multi-step flows into single steps[] / chained TabHandle calls instead of per-step flushes."
        )
    if obs_total >= 5 and diff_ratio < 0.55:
        recommendations.append(
            f"Compact diff/unchanged hit rate is {round(diff_ratio * 100, 1)}% ({mode_counts['snapshot']} full snapshots vs {compact_hits} diffs) — prefer .diff() over .snapshot() after initial tab attach."
        )
    if cold_starts > max(2, total_calls // 5):
        recommendations.append(
            f"Detected {cold_starts}/{total_calls} daemon cold starts — check if --shutdown/--reset is being called unnecessarily between turns."
        )
    if esc_counts.get("eval_csp", 0) > 0:
        recommendations.append(
            f"{esc_counts['eval_csp']} strict-CSP eval_csp escalations occurred (cached bypasses={esc_counts.get('eval_csp_cached', 0)})."
        )
    if esc_counts.get("bot_challenge", 0) > 0:
        recommendations.append(
            f"{esc_counts['bot_challenge']} CAPTCHA/bot challenges were detected — visible-Chrome waitFor and Submit clicks already solve them in place; when one still blocks, run tab.solveCaptcha() and answer image grids with tab.captchaTiles() before asking the user, keeping the same tab open instead of refreshing or replacing the browser."
        )
    if eval_truncations > 0:
        recommendations.append(
            f"{eval_truncations} oversized eval outputs were capped at FMU_MAX_EVAL_CHARS — prefer tab.text(selector) or targeted JS projections over full-DOM dumps."
        )
    latency_total_ms = sum(sum(v) for v in by_surface.values())
    fixed_wait_total_ms = phase_sums.get("fixed_wait", 0.0)
    if latency_total_ms > 0 and fixed_wait_total_ms > 0.1 * latency_total_ms:
        recommendations.append(
            f"{round(fixed_wait_total_ms / 1000.0, 1)}s of {round(latency_total_ms / 1000.0, 1)}s total latency "
            f"({round(100.0 * fixed_wait_total_ms / latency_total_ms, 1)}%) was caller-requested fixed wait/sleep — "
            "replace wait(ms) polling with waitFor(text/selector) so batches return as soon as the page is ready."
        )
    if error_calls > 0:
        recommendations.append(
            f"{error_calls}/{total_calls} calls reported step/bridge errors — inspect top_errors to harden selectors, aliases, or permission diagnostics."
        )
    if not recommendations:
        recommendations.append("All latency phases and diff ratios are within healthy sub-50ms bounds.")

    alerts: list[dict[str, Any]] = []
    if total_calls >= 10:
        err_rate = round(100.0 * error_calls / total_calls, 1)
        if err_rate > 5.0:
            alerts.append(
                {
                    "code": "high_error_rate",
                    "severity": "critical" if err_rate >= 15.0 else "warning",
                    "value": err_rate,
                    "threshold": 5.0,
                    "sample_size": total_calls,
                    "message": f"fmu error rate {err_rate}% ({error_calls}/{total_calls}) exceeds 5% threshold.",
                }
            )
    for sk, st in surfaces_summary.items():
        if st["calls"] >= 5 and st["p95_ms"] > 3000:
            alerts.append(
                {
                    "code": "high_p95_latency",
                    "severity": "warning",
                    "surface": sk,
                    "value": st["p95_ms"],
                    "threshold": 3000,
                    "sample_size": st["calls"],
                    "message": f"Surface {sk} p95 latency {st['p95_ms']}ms (n={st['calls']}) exceeds 3000ms threshold.",
                }
            )
    if esc_counts.get("bot_challenge", 0) >= 3:
        alerts.append(
            {
                "code": "bot_challenge_spike",
                "severity": "warning",
                "value": esc_counts["bot_challenge"],
                "threshold": 3,
                "message": f"{esc_counts['bot_challenge']} bot/CAPTCHA challenges triggered in window.",
            }
        )

    return {
        "window_days": days,
        "log_dir": str(base),
        "total_calls": total_calls,
        "cold_starts": cold_starts,
        "error_calls": error_calls,
        "surfaces": surfaces_summary,
        "replan_aborts": replan_aborts,
        "expect_verified": expect_verified,
        "entrypoints": dict(entrypoint_counts),
        "phases_avg_ms": phases_avg,
        "modes": dict(mode_counts),
        "tokens": {
            "avg": round(sum(sorted_toks) / len(sorted_toks), 1) if sorted_toks else 0,
            "p95": int(_percentile(sorted_toks, 95)) if sorted_toks else 0,
            "max": int(sorted_toks[-1]) if sorted_toks else 0,
            "diff_or_unchanged_ratio": diff_ratio,
            "eval_truncations": eval_truncations,
        },
        "escalations": dict(esc_counts),
        "slowest_targets": slowest_targets[:8],
        "top_errors": [{"error": k, "count": v} for k, v in err_counts.most_common(6)],
        "alerts": alerts,
        "recommendations": recommendations,
    }


def format_perf_report(summary: dict[str, Any], fmt: str = "markdown") -> str:
    if fmt == "json":
        return json.dumps(summary, indent=2, ensure_ascii=False)
    lines = [
        f"# fmu-perf window={summary['window_days']}d calls={summary['total_calls']} "
        f"cold_starts={summary.get('cold_starts', 0)} errors={summary.get('error_calls', 0)} "
        f"logs=\"{summary['log_dir']}\""
    ]
    if summary["total_calls"] == 0:
        lines.append("No telemetry events recorded yet.")
        return "\n".join(lines)

    tok = summary["tokens"]
    trunc_note = f" eval_truncations={tok['eval_truncations']}" if tok.get("eval_truncations") else ""
    ep_note = f" entrypoints={json.dumps(summary['entrypoints'])}" if summary.get("entrypoints") else ""
    lines.append(
        f"# tokens: avg={tok['avg']} p95={tok['p95']} max={tok['max']} "
        f"compact_diff_ratio={round(tok['diff_or_unchanged_ratio'] * 100, 1)}% "
        f"modes={json.dumps(summary.get('modes', {}))}{trunc_note}{ep_note}"
    )
    if summary.get("surfaces"):
        lines.append("## Latency by Surface (ms)")
        for sk, st in summary["surfaces"].items():
            lines.append(
                f"- {sk}: calls={st['calls']} p50={st['p50_ms']}ms p95={st['p95_ms']}ms "
                f"p99={st['p99_ms']}ms max={st['max_ms']}ms (avg={st['avg_ms']}ms)"
            )
    if summary.get("replan_aborts") or summary.get("expect_verified"):
        lines.append(f"Replans {summary['replan_aborts']} · Verified {summary['expect_verified']}")
    if summary.get("phases_avg_ms"):
        phase_parts = [f"{k}={v}ms" for k, v in summary["phases_avg_ms"].items()]
        lines.append("## Phase Breakdown (avg): " + ", ".join(phase_parts))
    if summary.get("escalations"):
        lines.append("## Escalations: " + json.dumps(summary["escalations"]))
    if summary.get("slowest_targets"):
        lines.append("## Slowest Targets")
        for item in summary["slowest_targets"][:5]:
            lines.append(
                f"- {item['target']}: calls={item['calls']} p50={item['p50_ms']}ms "
                f"p95={item['p95_ms']}ms max={item['max_ms']}ms avg_tokens={item['avg_tokens']}"
            )
    if summary.get("top_errors"):
        lines.append("## Top Errors")
        for err in summary["top_errors"]:
            lines.append(f"- ({err['count']}x) {err['error']}")
    if summary.get("alerts"):
        lines.append(f"## Alerts ({len(summary['alerts'])} tripped)")
        for al in summary["alerts"]:
            lines.append(f"- [{str(al.get('severity', 'warning')).upper()}] {al.get('code')}: {al.get('message')}")
    if summary.get("recommendations"):
        lines.append("## Optimization Hints")
        for rec in summary["recommendations"]:
            lines.append(f"- {rec}")
    if summary.get("headlessify_candidates"):
        lines.append("## Headlessify Candidates (run `fmu headlessify suggest` for full list)")
        for hc in summary["headlessify_candidates"][:3]:
            status = f"adapter={len(hc.get('adapter_actions') or [])}" if hc.get("has_adapter") else "adapter=none"
            lines.append(
                f"- {hc['domain']}: calls={hc['calls']} sess={hc['sessions']} "
                f"tokens={hc['est_tokens']} {status} suggest_skill={hc['recommended_skill_scope']}"
            )
    return "\n".join(lines)


def build_perf_report(days: int = 7, fmt: str = "markdown", log_dir: Path | None = None) -> str:
    flush_telemetry()
    events = load_perf_events(days=days, log_dir=log_dir)
    summary = summarize_perf_events(events, days=days, log_dir=log_dir)
    if summary.get("total_calls", 0) >= 10:
        try:
            from fmu.headlessify import suggest_headlessify_candidates

            summary["headlessify_candidates"] = suggest_headlessify_candidates(
                days=days, min_sessions=3, min_calls=15, limit=5, log_dir=log_dir
            )
        except OSError:
            pass
    return format_perf_report(summary, fmt=fmt)
