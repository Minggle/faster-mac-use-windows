# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Loopback-only Light/Dark /setup onboarding workbench for Faster Mac Use."""

from __future__ import annotations

from dataclasses import dataclass, field
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
from typing import Any, Callable
from urllib.parse import urlparse

from fmu import __version__
from fmu.permissions import (
    APPLE_EVENTS_NOTE,
    AX_SETTINGS_HINT,
    CAPTURE_RECONFIRM_NOTE,
    CAPTURE_RESTART_NOTE,
    CAPTURE_SETTINGS_HINT,
    DEFAULT_REFRESH_INTERVALS,
    MAX_REFRESH_PROBES,
    MAX_REFRESH_SECONDS,
    ONBOARD_TASK_IDS,
    PERMISSION_STATES,
    SCOPE_GUARANTEES,
    TASK_CARDS,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def validate_loopback_host(host: str) -> str:
    cleaned = (host or "").strip().lower()
    if cleaned not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback host {host!r}; /setup only binds to 127.0.0.1, localhost, or ::1."
        )
    return cleaned


def _is_loopback_host_header(header_val: str | None) -> bool:
    if not header_val:
        return False
    raw = header_val.strip().lower()
    if raw.startswith("[::1]"):
        rest = raw[5:]
        return rest == "" or (rest.startswith(":") and rest[1:].isdigit())
    if ":" in raw:
        host, port = raw.rsplit(":", 1)
        return host in ("127.0.0.1", "localhost") and port.isdigit()
    return raw in ("127.0.0.1", "localhost")


def _is_loopback_origin(origin_val: str | None) -> bool:
    if not origin_val:
        return False
    parsed = urlparse(origin_val.strip())
    if parsed.scheme != "http":
        return False
    host = (parsed.hostname or "").lower()
    return host in LOOPBACK_HOSTS


@dataclass
class SetupWorkbenchController:
    """State and action coordinator for the loopback /setup workbench.

    Read-only queries (``get_status``) never trigger macOS TCC prompts.
    Explicit actions (``perform_action``) fire at most once per user click.
    """

    entry: Path
    status_provider: Callable[[str], dict[str, Any]] | None = None
    action_handler: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    selected_task: str = "site"
    skipped_tasks: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _default_status(self, task: str) -> dict[str, Any]:
        from fmu.onboarding import collect_doctor_report

        report, _ = collect_doctor_report(self.entry, task="all", fix=False)
        return report

    def get_status(self, *, task: str | None = None) -> dict[str, Any]:
        with self._lock:
            active_task = task if task in ONBOARD_TASK_IDS else self.selected_task
            skipped = sorted(self.skipped_tasks)
        provider = self.status_provider or self._default_status
        report = dict(provider(active_task))
        report["selected_task"] = active_task
        report["skipped_tasks"] = skipped
        report.setdefault("version", __version__)
        report.setdefault("tasks", list(TASK_CARDS))
        report.setdefault("scope_guarantees", list(SCOPE_GUARANTEES))
        report["refresh_config"] = {
            "max_seconds": MAX_REFRESH_SECONDS,
            "max_probes": MAX_REFRESH_PROBES,
            "intervals": list(DEFAULT_REFRESH_INTERVALS),
        }
        return report

    def perform_action(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if action == "select_task":
            target = str(payload.get("task") or "").strip()
            if target not in ONBOARD_TASK_IDS:
                raise ValueError(f"Unsupported task: {target!r}")
            with self._lock:
                self.selected_task = target
            return {
                "ok": True,
                "action": action,
                "message": f"Selected task: {target}",
                "status": self.get_status(task=target),
            }

        if action == "skip_task":
            target = str(payload.get("task") or self.selected_task).strip()
            if target not in ONBOARD_TASK_IDS:
                raise ValueError(f"Unsupported task: {target!r}")
            with self._lock:
                if target in self.skipped_tasks:
                    self.skipped_tasks.remove(target)
                    msg = f"Restored optional task: {target}"
                else:
                    self.skipped_tasks.add(target)
                    msg = f"Skipped optional task: {target}"
            return {
                "ok": True,
                "action": action,
                "message": msg,
                "status": self.get_status(),
            }

        if action == "recheck":
            return {
                "ok": True,
                "action": action,
                "message": "Read-only status refreshed (zero prompts triggered).",
                "status": self.get_status(),
            }

        if self.action_handler is not None:
            result = self.action_handler(action, payload)
            result.setdefault("status", self.get_status())
            return result

        if action == "request_ax":
            from fmu.onboarding import collect_doctor_report

            report, ok = collect_doctor_report(
                self.entry, task="native", fix=True, only="ax", wait=False
            )
            ax_entry = report["permissions"]["accessibility"]
            full = self.get_status()
            full["permissions"]["accessibility"] = ax_entry
            if "Accessibility" in report["checks"]:
                full["checks"]["Accessibility"] = report["checks"]["Accessibility"]
            return {
                "ok": ok,
                "action": action,
                "state": ax_entry["state"],
                "message": ax_entry["detail"],
                "start_bounded_refresh": ax_entry["state"] == "requested_pending",
                "status": full,
            }

        if action == "request_capture":
            from fmu.onboarding import collect_doctor_report

            report, ok = collect_doctor_report(
                self.entry, task="capture", fix=True, only="capture", wait=False
            )
            cap_entry = report["permissions"]["screen_capture"]
            full = self.get_status()
            full["permissions"]["screen_capture"] = cap_entry
            if "Screen Recording" in report["checks"]:
                full["checks"]["Screen Recording"] = report["checks"]["Screen Recording"]
            return {
                "ok": ok,
                "action": action,
                "state": cap_entry["state"],
                "message": cap_entry["detail"],
                "start_bounded_refresh": cap_entry["state"] == "requested_pending",
                "status": full,
            }

        raise ValueError(f"Unsupported action: {action!r}")


def render_setup_html(
    initial_status: dict[str, Any],
    csrf_token: str,
    *,
    forced_theme: str = "",
) -> str:
    """Render the self-contained Light/Dark Anodized Systems Workbench /setup HTML."""
    theme_attr = forced_theme if forced_theme in ("light", "dark") else ""
    safe_bootstrap = json.dumps(
        {
            "csrfToken": csrf_token,
            "initialStatus": initial_status,
            "forcedTheme": theme_attr,
            "permissionStates": list(PERMISSION_STATES),
            "settingsHints": {
                "ax": AX_SETTINGS_HINT,
                "capture": CAPTURE_SETTINGS_HINT,
                "reconfirm": CAPTURE_RECONFIRM_NOTE,
                "restart": CAPTURE_RESTART_NOTE,
                "appleEvents": APPLE_EVENTS_NOTE,
            },
        }
    ).replace("</", "<\\/")

    data_theme_html = f' data-theme="{theme_attr}"' if theme_attr else ""
    return f"""<!DOCTYPE html>
<html lang="en"{data_theme_html}>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Faster Mac Use — Permission &amp; Task Setup</title>
<style>
:root {{
  color-scheme: light dark;
  --accent: #095c49;
  --accent-hover: #064436;
  --accent-soft: #d7efe8;
  --accent-ink: #074738;
  --signal: #b53f15;
  --signal-soft: #fae6de;
  --signal-ink: #8f300e;
  --ocean: #0b6bcb;
  --ocean-soft: #e3effa;
  --ocean-ink: #094f99;
  --amber: #9a5b08;
  --amber-soft: #fbf0da;
  --amber-ink: #744203;
  --ground: #eaf0f4;
  --surface: #f7fafc;
  --surface-strong: #ffffff;
  --ink: #0c1720;
  --muted: #344b5c;
  --rule: #c4d1dc;
  --rule-strong: #9fb2c2;
  --code-bg: #101c26;
  --code-ink: #e6f0f7;
  --code-control: #203444;
  --code-control-hover: #2b4559;
  --code-border: #38556b;
  --sans: Chivo, "Avenir Next", "Helvetica Neue", -apple-system, BlinkMacSystemFont, sans-serif;
  --mono: "JetBrains Mono", "SF Mono", Menlo, Consolas, ui-monospace, monospace;
  --r-sm: 6px;
  --r-md: 8px;
  --r-lg: 12px;
}}

@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --accent: #2ea88a;
    --accent-hover: #248f75;
    --accent-soft: #11352d;
    --accent-ink: #a6efd9;
    --signal: #e87246;
    --signal-soft: #3a1d14;
    --signal-ink: #ffc9b4;
    --ocean: #5caaf8;
    --ocean-soft: #132c44;
    --ocean-ink: #c6e2ff;
    --amber: #eab14d;
    --amber-soft: #352710;
    --amber-ink: #f8d899;
    --ground: #0c151d;
    --surface: #12202c;
    --surface-strong: #172836;
    --ink: #e8f1f8;
    --muted: #9eb4c6;
    --rule: #253b4d;
    --rule-strong: #39556c;
    --code-bg: #081017;
    --code-ink: #e6f0f7;
    --code-control: #1a2c3b;
    --code-control-hover: #263f54;
    --code-border: #2c475d;
  }}
}}

:root[data-theme="dark"] {{
  color-scheme: dark;
  --accent: #2ea88a;
  --accent-hover: #248f75;
  --accent-soft: #11352d;
  --accent-ink: #a6efd9;
  --signal: #e87246;
  --signal-soft: #3a1d14;
  --signal-ink: #ffc9b4;
  --ocean: #5caaf8;
  --ocean-soft: #132c44;
  --ocean-ink: #c6e2ff;
  --amber: #eab14d;
  --amber-soft: #352710;
  --amber-ink: #f8d899;
  --ground: #0c151d;
  --surface: #12202c;
  --surface-strong: #172836;
  --ink: #e8f1f8;
  --muted: #9eb4c6;
  --rule: #253b4d;
  --rule-strong: #39556c;
  --code-bg: #081017;
  --code-ink: #e6f0f7;
  --code-control: #1a2c3b;
  --code-control-hover: #263f54;
  --code-border: #2c475d;
}}

:root[data-theme="light"] {{
  color-scheme: light;
}}

* {{
  box-sizing: border-box;
}}

html {{
  background: var(--ground);
  color: var(--ink);
  font-family: var(--sans);
  scrollbar-color: var(--rule-strong) var(--ground);
  -webkit-font-smoothing: antialiased;
}}

body {{
  margin: 0;
  min-height: 100vh;
  background: var(--ground);
  color: var(--ink);
  font-size: 0.9375rem;
  line-height: 1.5;
}}

::selection {{
  background: var(--accent-soft);
  color: var(--ink);
}}

:focus-visible {{
  outline: 2px solid var(--signal);
  outline-offset: 2px;
}}

button, input {{
  font-family: inherit;
}}

.shell {{
  max-width: 1140px;
  margin: 0 auto;
  padding: 1.25rem 1.25rem 2.5rem;
}}

.topbar {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem 1rem;
  padding-bottom: 1rem;
  border-bottom: 1px solid var(--rule);
}}

.brand {{
  display: flex;
  align-items: center;
  gap: 0.65rem;
  min-width: 0;
}}

.brand-mark {{
  width: 28px;
  height: 28px;
  border-radius: var(--r-sm);
  border: 1px solid var(--rule-strong);
  background: var(--surface-strong);
  display: grid;
  place-items: center;
  color: var(--accent);
  flex: none;
}}

.brand-title {{
  font-size: 1rem;
  font-weight: 700;
  letter-spacing: -0.015em;
  color: var(--ink);
}}

.version-pill {{
  font-family: var(--mono);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--muted);
  background: var(--surface);
  border: 1px solid var(--rule);
  border-radius: var(--r-sm);
  padding: 0.14rem 0.45rem;
  font-variant-numeric: tabular-nums;
}}

.topbar-controls {{
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
}}

.theme-switch {{
  display: inline-flex;
  background: var(--surface);
  border: 1px solid var(--rule);
  border-radius: var(--r-md);
  padding: 2px;
  gap: 2px;
}}

.theme-btn {{
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 0.8125rem;
  font-weight: 600;
  padding: 0.34rem 0.62rem;
  border-radius: var(--r-sm);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  transition: background-color 160ms ease, color 160ms ease;
}}

.theme-btn:hover {{
  color: var(--ink);
}}

.theme-btn[aria-pressed="true"] {{
  background: var(--surface-strong);
  color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--rule-strong);
}}

.btn {{
  appearance: none;
  border-radius: var(--r-md);
  font-size: 0.84rem;
  font-weight: 600;
  padding: 0.5rem 0.9rem;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.42rem;
  border: 1px solid transparent;
  transition: background-color 160ms ease, border-color 160ms ease, color 160ms ease;
  white-space: nowrap;
}}

.btn:disabled {{
  opacity: 0.55;
  cursor: not-allowed;
}}

.btn-primary {{
  background: var(--accent);
  color: #ffffff;
  border-color: var(--accent);
}}

:root[data-theme="dark"] .btn-primary {{
  color: #061813;
}}

@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) .btn-primary {{
    color: #061813;
  }}
}}

.btn-primary:hover:not(:disabled) {{
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}}

.btn-secondary {{
  background: var(--surface-strong);
  color: var(--ink);
  border-color: var(--rule-strong);
}}

.btn-secondary:hover:not(:disabled) {{
  background: var(--surface);
  border-color: var(--ink);
}}

.btn-ghost {{
  background: transparent;
  color: var(--muted);
  border-color: var(--rule);
}}

.btn-ghost:hover:not(:disabled) {{
  color: var(--ink);
  border-color: var(--rule-strong);
  background: var(--surface);
}}

.intro {{
  padding: 1.4rem 0 1.15rem;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 0.75rem 1.5rem;
}}

.intro h1 {{
  margin: 0;
  font-size: 1.65rem;
  line-height: 1.18;
  letter-spacing: -0.025em;
  font-weight: 800;
  text-wrap: balance;
}}

.intro p {{
  margin: 0.42rem 0 0;
  max-width: 66ch;
  color: var(--muted);
  font-size: 0.9375rem;
}}

.host-bar {{
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.42rem 0.72rem;
  border-radius: var(--r-md);
  background: var(--surface);
  border: 1px solid var(--rule);
  font-size: 0.8125rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}}

.host-bar strong {{
  color: var(--ink);
  font-weight: 600;
}}

.grid {{
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 1.25rem;
  align-items: start;
}}

@media (max-width: 960px) {{
  .grid {{
    grid-template-columns: minmax(0, 1fr);
  }}
}}

.frame {{
  background: var(--surface-strong);
  border: 1px solid var(--rule);
  border-radius: var(--r-lg);
  overflow: hidden;
}}

.frame-head {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.85rem 1.1rem;
  background: var(--surface);
  border-bottom: 1px solid var(--rule);
}}

.frame-head h2 {{
  margin: 0;
  font-size: 0.95rem;
  font-weight: 700;
  letter-spacing: -0.01em;
}}

.frame-meta {{
  font-size: 0.8rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}}

.task-ledger {{
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}}

@media (max-width: 680px) {{
  .task-ledger {{
    grid-template-columns: minmax(0, 1fr);
  }}
}}

.task-cell {{
  appearance: none;
  text-align: left;
  width: 100%;
  background: var(--surface-strong);
  border: 0;
  border-bottom: 1px solid var(--rule);
  border-right: 1px solid var(--rule);
  padding: 0.95rem 1.05rem;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  transition: background-color 150ms ease;
}}

.task-cell:nth-child(2n) {{
  border-right: 0;
}}

.task-cell:nth-last-child(-n+2) {{
  border-bottom: 0;
}}

@media (max-width: 680px) {{
  .task-cell {{
    border-right: 0;
    border-bottom: 1px solid var(--rule);
  }}
  .task-cell:last-child {{
    border-bottom: 0;
  }}
}}

.task-cell:hover {{
  background: var(--surface);
}}

.task-cell[aria-selected="true"] {{
  background: var(--surface);
  box-shadow: inset 0 2px 0 0 var(--accent);
}}

.task-top {{
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.5rem;
}}

.task-name {{
  font-weight: 700;
  font-size: 0.92rem;
  color: var(--ink);
  line-height: 1.3;
}}

.task-desc {{
  margin: 0;
  font-size: 0.835rem;
  color: var(--muted);
  line-height: 1.45;
}}

.task-foot {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  margin-top: auto;
  padding-top: 0.25rem;
  font-size: 0.78rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}}

.badge {{
  display: inline-flex;
  align-items: center;
  gap: 0.34rem;
  padding: 0.16rem 0.52rem;
  border-radius: var(--r-sm);
  font-family: var(--mono);
  font-size: 0.73rem;
  font-weight: 600;
  line-height: 1.35;
  border: 1px solid transparent;
  white-space: nowrap;
}}

.badge-dot {{
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}}

.st-ready {{
  background: var(--accent-soft);
  color: var(--accent-ink);
  border-color: var(--accent);
}}

.st-not_needed {{
  background: var(--surface);
  color: var(--muted);
  border-color: var(--rule);
}}

.st-needs_action {{
  background: var(--ocean-soft);
  color: var(--ocean-ink);
  border-color: var(--ocean);
}}

.st-requested_pending {{
  background: var(--amber-soft);
  color: var(--amber-ink);
  border-color: var(--amber);
}}

.st-restart_required,
.st-host_mismatch {{
  background: var(--signal-soft);
  color: var(--signal-ink);
  border-color: var(--signal);
}}

.st-denied,
.st-blocked_os_auth {{
  background: var(--signal-soft);
  color: var(--signal-ink);
  border-color: var(--signal);
}}

.st-unknown,
.st-unsupported {{
  background: var(--surface);
  color: var(--muted);
  border-color: var(--rule-strong);
}}

.stack {{
  display: flex;
  flex-direction: column;
  gap: 1.1rem;
  min-width: 0;
}}

.perm-row {{
  padding: 1rem 1.1rem;
  border-bottom: 1px solid var(--rule);
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 0.75rem 1rem;
  align-items: start;
}}

.perm-row:last-child {{
  border-bottom: 0;
}}

@media (max-width: 680px) {{
  .perm-row {{
    grid-template-columns: minmax(0, 1fr);
  }}
}}

.perm-head {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem 0.6rem;
}}

.perm-title {{
  font-weight: 700;
  font-size: 0.94rem;
  color: var(--ink);
}}

.perm-opt {{
  font-size: 0.76rem;
  color: var(--muted);
}}

.perm-detail {{
  margin: 0.42rem 0 0;
  color: var(--muted);
  font-size: 0.865rem;
  max-width: 64ch;
  line-height: 1.5;
}}

.meta-path {{
  margin-top: 0.52rem;
  font-family: var(--mono);
  font-size: 0.75rem;
  color: var(--muted);
  line-height: 1.45;
  overflow-wrap: anywhere;
}}

.meta-path strong {{
  color: var(--ink);
  font-family: var(--sans);
  font-weight: 600;
  margin-right: 0.38rem;
}}

.perm-meta {{
  margin-top: 0.45rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.45rem;
  font-size: 0.79rem;
}}

.meta-chip {{
  display: inline-flex;
  align-items: center;
  gap: 0.32rem;
  padding: 0.18rem 0.5rem;
  border-radius: var(--r-sm);
  background: var(--surface);
  border: 1px solid var(--rule);
  color: var(--ink);
  font-family: var(--mono);
  font-size: 0.74rem;
  white-space: nowrap;
}}

code.inline-code {{
  font-family: var(--mono);
  font-size: 0.76rem;
  background: var(--surface-strong);
  border: 1px solid var(--rule);
  border-radius: 4px;
  padding: 0.04rem 0.28rem;
  white-space: nowrap;
  color: var(--ink);
}}

.mismatch-compare {{
  margin-top: 0.6rem;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  border: 1px solid var(--rule);
  border-radius: var(--r-md);
  overflow: hidden;
  background: var(--surface);
}}

.mismatch-cell {{
  padding: 0.5rem 0.7rem;
  font-size: 0.8rem;
}}

.mismatch-cell + .mismatch-cell {{
  border-left: 1px solid var(--rule);
}}

.mismatch-label {{
  display: block;
  color: var(--muted);
  font-size: 0.74rem;
}}

.mismatch-val {{
  font-family: var(--mono);
  font-weight: 600;
  color: var(--ink);
}}

.perm-actions {{
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 0.45rem;
}}

@media (max-width: 680px) {{
  .perm-actions {{
    flex-direction: row;
    align-items: center;
  }}
}}

.refresh-strip {{
  display: none;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.68rem 1.1rem;
  background: var(--amber-soft);
  color: var(--amber-ink);
  border-bottom: 1px solid var(--rule);
  font-size: 0.83rem;
  font-variant-numeric: tabular-nums;
}}

.refresh-strip.active {{
  display: flex;
}}

.notice-bar {{
  display: none;
  padding: 0.68rem 1.1rem;
  background: var(--surface);
  border-bottom: 1px solid var(--rule);
  font-size: 0.84rem;
  color: var(--ink);
}}

.notice-bar.active {{
  display: block;
}}

.chamber {{
  background: var(--code-bg);
  color: var(--code-ink);
  border: 1px solid var(--code-border);
  border-radius: var(--r-lg);
  overflow: hidden;
}}

.chamber-head {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.62rem 1rem;
  border-bottom: 1px solid var(--code-border);
  font-size: 0.81rem;
  color: #a6bfd2;
}}

.chamber-body {{
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.85rem 1rem;
}}

.chamber-code {{
  margin: 0;
  font-family: var(--mono);
  font-size: 0.83rem;
  color: var(--code-ink);
  overflow-x: auto;
  white-space: nowrap;
}}

.copy-btn {{
  appearance: none;
  border: 1px solid var(--code-border);
  background: var(--code-control);
  color: var(--code-ink);
  border-radius: var(--r-sm);
  padding: 0.34rem 0.68rem;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
  flex: none;
}}

.copy-btn:hover {{
  background: var(--code-control-hover);
}}

.sidebar {{
  background: var(--surface);
  border: 1px solid var(--rule);
  border-radius: var(--r-lg);
  overflow: hidden;
}}

.sidebar-sec {{
  padding: 0.95rem 1.05rem;
  border-bottom: 1px solid var(--rule);
}}

.sidebar-sec:last-child {{
  border-bottom: 0;
}}

.sidebar h2 {{
  margin: 0 0 0.7rem;
  font-size: 0.92rem;
  font-weight: 700;
  color: var(--ink);
}}

.guarantee-list {{
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}}

.guarantee-item {{
  padding: 0.62rem 0;
  border-top: 1px solid var(--rule);
}}

.guarantee-item:first-child {{
  border-top: 0;
  padding-top: 0;
}}

.guarantee-item:last-child {{
  padding-bottom: 0;
}}

.guarantee-top {{
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 0.5rem;
}}

.guarantee-title {{
  font-size: 0.84rem;
  font-weight: 700;
  color: var(--ink);
}}

.guarantee-detail {{
  margin: 0.25rem 0 0;
  font-size: 0.8rem;
  color: var(--muted);
  line-height: 1.45;
}}

.kv-list {{
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 0.5rem;
  margin: 0;
}}

.kv-row {{
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 0.75rem;
  font-size: 0.8rem;
}}

.kv-row dt {{
  color: var(--muted);
  flex: none;
}}

.kv-row dd {{
  margin: 0;
  font-family: var(--mono);
  font-size: 0.76rem;
  color: var(--ink);
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 185px;
}}

.svg-icon {{
  width: 15px;
  height: 15px;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.65;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex: none;
}}
</style>
</head>
<body>
<div class="shell">
  <header class="topbar">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true">
        <svg class="svg-icon" viewBox="0 0 20 20">
          <path d="M10 2.5L16.5 5.4V10.4C16.5 14 13.7 16.4 10 17.6C6.3 16.4 3.5 14 3.5 10.4V5.4L10 2.5Z"/>
          <path d="M7.1 10.2L9.2 12.3L13.1 8.1"/>
        </svg>
      </div>
      <span class="brand-title">Faster Mac Use</span>
      <span class="version-pill" id="ver-pill">v{__version__}</span>
    </div>
    <div class="topbar-controls">
      <button type="button" class="btn btn-secondary" id="recheck-top">
        <svg class="svg-icon" viewBox="0 0 20 20" aria-hidden="true">
          <path d="M16.2 10A6.2 6.2 0 1 1 14.3 5.5"/>
          <path d="M16.5 3.4V6.4H13.5"/>
        </svg>
        Recheck now
      </button>
      <div class="theme-switch" role="group" aria-label="Color theme">
        <button type="button" class="theme-btn" data-theme-choice="auto" aria-pressed="true">Auto</button>
        <button type="button" class="theme-btn" data-theme-choice="light" aria-pressed="false">Light</button>
        <button type="button" class="theme-btn" data-theme-choice="dark" aria-pressed="false">Dark</button>
      </div>
    </div>
  </header>

  <section class="intro">
    <div>
      <h1>Task-first permission &amp; runtime setup</h1>
      <p>Pick what you need first. Public web and logged-in Chrome require zero macOS privacy grants; native macOS controls and optional Screen Recording stay click-to-request only.</p>
    </div>
    <div class="host-bar" id="host-bar"></div>
  </section>

  <main class="grid">
    <div class="stack">
      <section class="frame" aria-label="Workflow task selector">
        <div class="frame-head">
          <h2>Choose your first workflow</h2>
          <span class="frame-meta" id="ready-summary"></span>
        </div>
        <div class="task-ledger" id="task-ledger" role="tablist"></div>
      </section>

      <section class="frame" aria-label="Permission and component status">
        <div class="frame-head">
          <h2 id="ledger-heading">Permission &amp; component ledger</h2>
          <span class="frame-meta" id="ledger-meta">Read-only check · 0 prompts</span>
        </div>
        <div class="refresh-strip" id="refresh-strip" role="status" aria-live="polite">
          <span id="refresh-text">Waiting for macOS confirmation…</span>
          <div style="display:flex;gap:0.45rem;">
            <button type="button" class="btn btn-secondary" id="refresh-now-btn" style="padding:0.28rem 0.65rem;font-size:0.78rem;">Recheck now</button>
            <button type="button" class="btn btn-ghost" id="refresh-stop-btn" style="padding:0.28rem 0.65rem;font-size:0.78rem;">Stop waiting</button>
          </div>
        </div>
        <div class="notice-bar" id="notice-bar" role="status" aria-live="polite"></div>
        <div id="perm-ledger"></div>
      </section>

      <section class="chamber" aria-label="First-win command">
        <div class="chamber-head">
          <span id="chamber-label">First-win command</span>
          <span style="font-family:var(--mono);font-size:0.74rem;">Loopback 127.0.0.1</span>
        </div>
        <div class="chamber-body">
          <pre class="chamber-code" id="first-win-cmd"></pre>
          <button type="button" class="copy-btn" id="copy-cmd-btn">Copy</button>
        </div>
      </section>
    </div>

    <aside class="sidebar" aria-label="Scope guarantees and runtime telemetry">
      <div class="sidebar-sec">
        <h2>Scope guarantees</h2>
        <ul class="guarantee-list" id="guarantee-list"></ul>
      </div>
      <div class="sidebar-sec">
        <h2>Runtime attribution</h2>
        <dl class="kv-list" id="telemetry-list"></dl>
      </div>
    </aside>
  </main>
</div>

<script id="fmu-bootstrap" type="application/json">{safe_bootstrap}</script>
<script>
(() => {{
  const boot = JSON.parse(document.getElementById("fmu-bootstrap").textContent);
  let state = boot.initialStatus;
  let refreshTimer = null;
  let refreshState = null;

  const root = document.documentElement;
  const themeButtons = [...document.querySelectorAll("[data-theme-choice]")];

  function applyTheme(choice, persist = true) {{
    const mode = ["auto", "light", "dark"].includes(choice) ? choice : "auto";
    if (mode === "auto") {{
      root.removeAttribute("data-theme");
    }} else {{
      root.setAttribute("data-theme", mode);
    }}
    if (persist) {{
      try {{ localStorage.setItem("fmu-setup-theme", mode); }} catch (_) {{}}
    }}
    for (const btn of themeButtons) {{
      btn.setAttribute("aria-pressed", btn.dataset.themeChoice === mode ? "true" : "false");
    }}
  }}

  const urlTheme = new URLSearchParams(window.location.search).get("theme");
  const initialTheme = boot.forcedTheme || urlTheme || (() => {{
    try {{ return localStorage.getItem("fmu-setup-theme") || "auto"; }} catch (_) {{ return "auto"; }}
  }})();
  applyTheme(initialTheme, false);

  for (const btn of themeButtons) {{
    btn.addEventListener("click", () => applyTheme(btn.dataset.themeChoice, true));
  }}

  function esc(str) {{
    return String(str ?? "").replace(/[&<>"']/g, c => ({{
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }}[c]));
  }}

  function stateLabel(st) {{
    return st || "unknown";
  }}

  function renderBadge(st) {{
    const safe = boot.permissionStates.includes(st) ? st : "unknown";
    return `<span class="badge st-${{safe}}"><span class="badge-dot" aria-hidden="true"></span>${{esc(stateLabel(safe))}}</span>`;
  }}

  function taskOverallState(card) {{
    const skipped = new Set(state.skipped_tasks || []);
    if (skipped.has(card.id)) return "not_needed";
    const perms = state.permissions || {{}};
    const reqs = card.required_permissions || [];
    const states = reqs.map(k => (perms[k] && perms[k].state) || "unknown");
    const priority = [
      "blocked_os_auth",
      "host_mismatch",
      "restart_required",
      "requested_pending",
      "denied",
      "needs_action",
      "unknown",
      "unsupported",
      "ready",
      "not_needed"
    ];
    for (const p of priority) {{
      if (states.includes(p)) return p;
    }}
    return "ready";
  }}

  function showNotice(msg) {{
    const el = document.getElementById("notice-bar");
    if (!msg) {{
      el.classList.remove("active");
      el.textContent = "";
      return;
    }}
    el.textContent = msg;
    el.classList.add("active");
  }}

  function stopBoundedRefresh() {{
    if (refreshTimer) {{
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }}
    refreshState = null;
    document.getElementById("refresh-strip").classList.remove("active");
  }}

  function startBoundedRefresh(targetPerm) {{
    stopBoundedRefresh();
    const cfg = state.refresh_config || {{ max_seconds: 30, max_probes: 15, intervals: [1,1,2,2,2,3,3,4,4,4,4] }};
    refreshState = {{
      target: targetPerm,
      startedAt: Date.now(),
      probes: 0,
      maxProbes: cfg.max_probes || 15,
      maxMs: (cfg.max_seconds || 30) * 1000,
      intervals: cfg.intervals || [1, 1, 2, 2, 4]
    }};
    const strip = document.getElementById("refresh-strip");
    strip.classList.add("active");
    scheduleNextProbe();
  }}

  function scheduleNextProbe() {{
    const probe = refreshState;
    if (!probe) return;
    const elapsedMs = Date.now() - probe.startedAt;
    if (probe.probes >= probe.maxProbes || elapsedMs >= probe.maxMs) {{
      stopBoundedRefresh();
      showNotice("Bounded 30s refresh paused (0 background polling). Complete approval or restart host / run fmu --reset, then click Recheck now.");
      return;
    }}
    const idx = Math.min(probe.probes, probe.intervals.length - 1);
    const delayMs = Math.min(probe.intervals[idx] * 1000, Math.max(250, probe.maxMs - elapsedMs));
    document.getElementById("refresh-text").textContent =
      `Bounded refresh (${{probe.probes}}/${{probe.maxProbes}} probes · ≤30s) — waiting for ${{probe.target}}…`;
    refreshTimer = setTimeout(async () => {{
      if (probe !== refreshState) return;
      probe.probes += 1;
      await fetchStatus(false, probe);
      if (probe !== refreshState) return;
      const cur = (state.permissions || {{}})[probe.target];
      if (cur && cur.state === "ready") {{
        stopBoundedRefresh();
        showNotice(`${{probe.target}} is now ready.`);
        return;
      }}
      scheduleNextProbe();
    }}, delayMs);
  }}

  async function fetchStatus(announce = false, probe = null) {{
    const res = await fetch("/api/status", {{ cache: "no-store" }});
    if (!res.ok) return;
    const status = await res.json();
    if (probe && probe !== refreshState) return;
    state = status;
    render();
    if (announce) {{
      showNotice("Status refreshed via read-only probe (no macOS dialogs triggered).");
    }}
  }}

  async function postAction(action, extra = {{}}) {{
    const res = await fetch("/api/action", {{
      method: "POST",
      headers: {{
        "Content-Type": "application/json",
        "X-FMU-CSRF": boot.csrfToken
      }},
      body: JSON.stringify({{ action, ...extra }})
    }});
    const data = await res.json();
    if (!res.ok) {{
      showNotice(data.error || "Action blocked.");
      return;
    }}
    if (data.status) {{
      state = data.status;
      render();
    }}
    if (data.message) showNotice(data.message);
    if (data.start_bounded_refresh) {{
      startBoundedRefresh(action === "request_capture" ? "screen_capture" : "accessibility");
    }}
  }}

  function render() {{
    const perms = state.permissions || {{}};
    const tasks = state.tasks || [];
    const selected = state.selected_task || "site";
    const skipped = new Set(state.skipped_tasks || []);

    document.getElementById("ver-pill").textContent = `v${{state.version || "{__version__}"}}`;

    const hostParts = [`<span>Caller</span> <strong>${{esc(state.caller_host || "Unknown")}}</strong>`];
    if (state.fmu_ax_parent) {{
      hostParts.push(`<span aria-hidden="true">·</span> <span>fmu-ax parent</span> <strong>${{esc(state.fmu_ax_parent)}}</strong>`);
    }}
    document.getElementById("host-bar").innerHTML = hostParts.join(" ");

    const readyCount = tasks.filter(t => ["ready", "not_needed"].includes(taskOverallState(t))).length;
    document.getElementById("ready-summary").textContent = `${{readyCount}}/${{tasks.length}} workflows ready`;

    document.getElementById("task-ledger").innerHTML = tasks.map(card => {{
      const st = taskOverallState(card);
      const isSel = card.id === selected;
      return `
        <button type="button" class="task-cell" role="tab" aria-selected="${{isSel}}" data-select-task="${{esc(card.id)}}">
          <div class="task-top">
            <span class="task-name">${{esc(card.title)}}</span>
            ${{renderBadge(st)}}
          </div>
          <p class="task-desc">${{esc(card.value)}}</p>
          <div class="task-foot">
            <span>${{esc(card.badge)}}</span>
            <span>${{esc(card.eta)}}</span>
          </div>
        </button>
      `;
    }}).join("");

    const activeCard = tasks.find(t => t.id === selected) || tasks[0];
    document.getElementById("ledger-heading").textContent = `Permission ledger · ${{activeCard ? activeCard.title : "All"}}`;
    document.getElementById("chamber-label").textContent = `First-win command · ${{activeCard ? activeCard.title : ""}}`;
    document.getElementById("first-win-cmd").textContent = activeCard ? activeCard.first_win : "fmu doctor";

    const rows = [
      {{
        key: "runtime",
        title: "FMU Local Runtime Daemon",
        opt: "Core",
        action: null
      }},
      {{
        key: "headless_chromium",
        title: "Headless Chromium (Public Web)",
        opt: "0 macOS TCC",
        action: null
      }},
      {{
        key: "chrome_mv3",
        title: "Chrome MV3 Extension Bridge",
        opt: "0 macOS TCC · chosen profile",
        action: null
      }},
      {{
        key: "accessibility",
        title: "macOS Accessibility (fmu-ax)",
        opt: "Native macOS apps only",
        action: {{ id: "request_ax", label: "Request Accessibility", skipTask: "native" }}
      }},
      {{
        key: "screen_capture",
        title: "macOS Screen Recording (OCR & Live View)",
        opt: "Optional · @ax-text fallback",
        action: {{ id: "request_capture", label: "Request Screen Recording", skipTask: "capture" }}
      }},
      {{
        key: "apple_events",
        title: "macOS Apple Events (Automation)",
        opt: "Not used",
        action: null
      }}
    ];

    document.getElementById("perm-ledger").innerHTML = rows.map(row => {{
      const p = perms[row.key] || {{ state: "unknown", detail: "Not reported", ok: false }};
      const st = p.state || "unknown";
      const showMismatch = st === "host_mismatch" && (p.caller_host || state.caller_host) && (p.fmu_ax_parent || state.fmu_ax_parent);
      const mismatchHtml = showMismatch ? `
        <div class="mismatch-compare">
          <div class="mismatch-cell">
            <span class="mismatch-label">Current caller host</span>
            <span class="mismatch-val">${{esc(p.caller_host || state.caller_host)}}</span>
          </div>
          <div class="mismatch-cell">
            <span class="mismatch-label">Running fmu-ax parent</span>
            <span class="mismatch-val">${{esc(p.fmu_ax_parent || state.fmu_ax_parent)}}</span>
          </div>
        </div>
      ` : "";
      const settingsPathHtml = (p.settings_path && !["ready", "not_needed"].includes(st))
        ? `<div class="meta-path"><strong>Settings path</strong>${{esc(p.settings_path)}}</div>`
        : "";
      const metaChips = [];
      if (row.key === "chrome_mv3" && st === "needs_action") {{
        metaChips.push(`<span class="meta-chip">fmu extension install</span>`);
      }}
      if (row.key === "screen_capture" && ["restart_required", "requested_pending", "needs_action", "denied"].includes(st)) {{
        metaChips.push(`<span class="meta-chip">macOS 15+: periodic reconfirm</span>`);
      }}
      if (["host_mismatch", "restart_required"].includes(st)) {{
        metaChips.push(`<span class="meta-chip">Recovery: restart host or fmu --reset</span>`);
      }}
      let actionHtml = "";
      if (row.action) {{
        const disabled = st === "ready" || st === "blocked_os_auth" || st === "unsupported" || st === "unknown";
        const primary = !disabled && ["needs_action", "denied"].includes(st);
        const btnCls = primary ? "btn btn-primary" : "btn btn-secondary";
        const isSkipped = skipped.has(row.action.skipTask);
        actionHtml = `
          <div class="perm-actions">
            <button type="button" class="${{btnCls}}" data-action="${{row.action.id}}" ${{disabled ? "disabled" : ""}}>${{esc(row.action.label)}}</button>
            <button type="button" class="btn btn-ghost" data-skip-task="${{row.action.skipTask}}" style="padding:0.34rem 0.7rem;font-size:0.78rem;">${{isSkipped ? "Restore task" : "Skip optional"}}</button>
          </div>
        `;
      }} else {{
        actionHtml = `<div class="perm-actions"><span class="frame-meta">${{st === "not_needed" ? "No action needed" : (st === "ready" ? "Verified" : "Read-only")}}</span></div>`;
      }}
      return `
        <div class="perm-row" data-perm="${{row.key}}" data-state="${{esc(st)}}">
          <div>
            <div class="perm-head">
              <span class="perm-title">${{esc(row.title)}}</span>
              ${{renderBadge(st)}}
              <span class="perm-opt">${{esc(row.opt)}}</span>
            </div>
            <p class="perm-detail">${{esc(p.detail || "")}}</p>
            ${{mismatchHtml}}
            ${{settingsPathHtml}}
            ${{metaChips.length ? `<div class="perm-meta">${{metaChips.join("")}}</div>` : ""}}
          </div>
          ${{actionHtml}}
        </div>
      `;
    }}).join("");

    function formatInlineFlags(text) {{
      return esc(text).replace(/(--[a-z][a-z0-9-]*|@ax-text)/g, '<code class="inline-code">$1</code>');
    }}

    document.getElementById("guarantee-list").innerHTML = (state.scope_guarantees || []).map(g => `
      <li class="guarantee-item">
        <div class="guarantee-top">
          <span class="guarantee-title">${{esc(g.title)}}</span>
          ${{renderBadge(g.state || "not_needed")}}
        </div>
        <p class="guarantee-detail">${{formatInlineFlags(g.detail)}}</p>
      </li>
    `).join("");

    const telRows = [
      ["Caller host", state.caller_host || "Unknown"],
      ["fmu-ax parent", state.fmu_ax_parent || "Not running"],
      ["fmu-ax binary", state.fmu_ax_path || "n/a"],
      ["Apple Events", "not_needed (0 calls)"],
      ["Bind origin", window.location.host || "127.0.0.1"]
    ];
    document.getElementById("telemetry-list").innerHTML = telRows.map(([k, v]) => `
      <div class="kv-row">
        <dt>${{esc(k)}}</dt>
        <dd title="${{esc(v)}}">${{esc(v)}}</dd>
      </div>
    `).join("");

    for (const el of document.querySelectorAll("[data-select-task]")) {{
      el.addEventListener("click", () => postAction("select_task", {{ task: el.dataset.selectTask }}));
    }}
    for (const el of document.querySelectorAll("[data-action]")) {{
      el.addEventListener("click", () => postAction(el.dataset.action));
    }}
    for (const el of document.querySelectorAll("[data-skip-task]")) {{
      el.addEventListener("click", () => postAction("skip_task", {{ task: el.dataset.skipTask }}));
    }}
  }}

  document.getElementById("recheck-top").addEventListener("click", () => fetchStatus(true));
  document.getElementById("refresh-now-btn").addEventListener("click", () => fetchStatus(true));
  document.getElementById("refresh-stop-btn").addEventListener("click", () => {{
    stopBoundedRefresh();
    showNotice("Stopped waiting. Click Recheck now whenever you finish in System Settings.");
  }});
  document.getElementById("copy-cmd-btn").addEventListener("click", async () => {{
    const text = document.getElementById("first-win-cmd").textContent;
    const btn = document.getElementById("copy-cmd-btn");
    try {{
      await navigator.clipboard.writeText(text);
      btn.textContent = "Copied";
      setTimeout(() => {{ btn.textContent = "Copy"; }}, 1400);
    }} catch (_) {{
      btn.textContent = "Select & copy";
    }}
  }});

  document.addEventListener("visibilitychange", () => {{
    if (document.visibilityState === "visible") {{
      fetchStatus(false);
    }}
  }});

  render();
}})();
</script>
</body>
</html>
"""


class _IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def create_setup_server(
    controller: SetupWorkbenchController,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> ThreadingHTTPServer:
    """Create a loopback-only HTTP server serving /setup, /api/status, and /api/action."""
    safe_host = validate_loopback_host(host)

    class SetupRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_security_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
            )

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self._send_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self._send_security_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _reject_if_bad_host(self) -> bool:
            if not _is_loopback_host_header(self.headers.get("Host")):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Forbidden: loopback Host header required."},
                )
                return True
            return False

        def do_GET(self) -> None:
            if self._reject_if_bad_host():
                return
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self.send_response(HTTPStatus.FOUND)
                self._send_security_headers()
                self.send_header("Location", "/setup")
                self.end_headers()
                return
            if parsed.path == "/setup":
                theme = ""
                if parsed.query:
                    for part in parsed.query.split("&"):
                        if part.startswith("theme="):
                            cand = part.split("=", 1)[1].strip().lower()
                            if cand in ("light", "dark"):
                                theme = cand
                html = render_setup_html(
                    controller.get_status(),
                    controller.csrf_token,
                    forced_theme=theme,
                )
                self._send_html(HTTPStatus.OK, html)
                return
            if parsed.path == "/api/status":
                self._send_json(HTTPStatus.OK, controller.get_status())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if self._reject_if_bad_host():
                return
            parsed = urlparse(self.path)
            if parsed.path != "/api/action":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            origin = self.headers.get("Origin")
            if origin is not None and not _is_loopback_origin(origin):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Forbidden: cross-origin request rejected."},
                )
                return
            token = (self.headers.get("X-FMU-CSRF") or "").strip()
            if not token or not hmac.compare_digest(token, controller.csrf_token):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Forbidden: missing or invalid CSRF token."},
                )
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                return
            if length < 0 or length > 65536:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Body too large"})
                return
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("JSON object expected")
            except (UnicodeDecodeError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return
            action = str(body.get("action") or "").strip()
            try:
                result = controller.perform_action(action, body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)

    server_cls = _IPv6ThreadingHTTPServer if safe_host == "::1" else ThreadingHTTPServer
    server = server_cls((safe_host, port), SetupRequestHandler)
    return server


def serve_setup_workbench(
    *,
    entry: Path,
    host: str = "127.0.0.1",
    port: int = 0,
    open_browser: bool = True,
    controller: SetupWorkbenchController | None = None,
) -> int:
    ctrl = controller or SetupWorkbenchController(entry=entry)
    server = create_setup_server(ctrl, host=host, port=port)
    bound_host, bound_port = server.server_address[:2]
    url_host = f"[{bound_host}]" if ":" in str(bound_host) else str(bound_host)
    url = f"http://{url_host}:{bound_port}/setup"
    print(f"Faster Mac Use setup workbench listening on {url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser and sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
