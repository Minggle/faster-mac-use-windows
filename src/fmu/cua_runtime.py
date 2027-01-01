# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Unified Faster Mac Use Runtime: Codex-style stateful cua_repl + 1-Trip JSON Batch + Context Window Compactor + Warm Unix Daemon."""

from __future__ import annotations
import ast
from contextvars import copy_context
from dataclasses import dataclass, field
from functools import cache
import json
import os
from pathlib import Path
import re
import socket
import sys
import textwrap
import time
from urllib.parse import urlencode, urlparse, urlunparse
from typing import Any

from .autofill_extract import normalize_target_origin
from .cli import DEFAULT_RUNTIME_SOCK, SHARED_RUNTIME_SOCK, execute_via_daemon
from .ext_bridge import _skip_summary
from .browser_engine import BrowserEngine, _HAS_SCHEME_RE, _tab_request, _url_matches_target
from .browser_session import BrowserTabSession
from .mcp_schema import MCP_TOOL_SCHEMA as MCP_TOOL_SCHEMA
from .request import FORM_ORIGIN_KEYS, _normalize_nav_url
from .sessions import AgentClient, CallerIdentity, peer_pid, resolve_caller
from .mac_engine import (
    USER_STOPPED_ERROR,
    MacNativeEngine,
    clear_user_stop,
    engage_user_stop,
    get_menubar_status,
    highlight_target_window,
    is_standalone_stop_control_code,
    is_standalone_stop_control_request,
    is_user_stopped,
    notify_menubar_status,
)

_TAB_FILTERS = {
    "chromeTabId", "windowId", "session", "mode", "sessionLabel", "requireExtension",
    "reuseExisting", "url", "profile", "window",
}


def _tab_options(*sources: dict[str, Any]) -> dict[str, Any]:
    """Resolve target requirements before opening or looking up a tab."""
    opts: dict[str, Any] = {}
    for source in sources:
        for key, value in source.items():
            if key in _TAB_FILTERS:
                if value is None:
                    continue
                if key in opts and str(opts[key]) != str(value):
                    raise ValueError(f"Conflicting tab {key}")
            opts[key] = value
    if opts.get("requireExtension") or "chromeTabId" in opts:
        if opts.get("mode") == "headless":
            raise ValueError("A headless tab cannot satisfy an extension requirement")
        opts["mode"] = "extension"
    return opts


def _tab_filters(options: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in options.items() if k in _TAB_FILTERS}


def _autofill_target_origin(*sources: Any) -> str | None:
    origins = {
        normalize_target_origin(source[key])
        for source in sources if isinstance(source, dict)
        for key in FORM_ORIGIN_KEYS if key in source and source[key] is not None
    }
    if None in origins or len(origins) > 1:
        raise ValueError("Invalid or conflicting autofill target origins")
    return next(iter(origins), None)


def _normalize_fetch_opts(opts: dict[str, Any] | None = None, kwargs: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = dict(opts or {})
    if kwargs:
        spec.update(kwargs)
    if "json" in spec:
        json_payload = spec.pop("json")
        if json_payload is not None and spec.get("body") is None:
            spec["body"] = json.dumps(json_payload)
            headers = dict(spec["headers"]) if isinstance(spec.get("headers"), dict) else {}
            if not any(str(k).lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
            spec["headers"] = headers
    return spec


@cache
def _benchmark_encoding():
    # A cold tiktoken cache can require a download. Never block daemon startup on it.
    try:
        import tiktoken
    except ImportError:
        return None
    try:
        return tiktoken.get_encoding("o200k_base")
    except OSError:
        # Offline benchmarks use the existing character-count estimate.
        return None


def estimate_tokens(text: str) -> int:
    """Exact OpenAI o200k_base BPE token count."""
    if not text:
        return 0
    encoding = _benchmark_encoding()
    if encoding is not None:
        return len(encoding.encode_ordinary(text))
    return max(1, int(round(len(text) / 3.85)))


@dataclass
class TurnRecord:
    turn_id: int
    surface: str
    is_full_snapshot: bool
    raw_output: str
    masked_output: str | None = None


@dataclass
class ContextWindowTracker:
    schema_tokens: int = 268
    turns: list[TurnRecord] = field(default_factory=list)
    mask_stale_snapshots: bool = True

    @staticmethod
    def _format_masked_output(raw_output: str) -> str:
        hdr = raw_output.splitlines()[0] if raw_output else "# snapshot"
        return f"{hdr} [stale snapshot masked]"

    def _should_mask_turn(self, turn_idx: int, up_to_idx: int) -> bool:
        if not self.mask_stale_snapshots or turn_idx >= up_to_idx:
            return False
        target = self.turns[turn_idx]
        if not target.is_full_snapshot:
            return False
        return any(
            self.turns[later_idx].surface == target.surface
            for later_idx in range(turn_idx + 1, up_to_idx + 1)
        )

    def record_turn(self, surface: str, output: str) -> TurnRecord:
        lines = output.splitlines()
        is_full = any(line.startswith("@u") or line.startswith("@a") or line.startswith("[") for line in lines[1:])
        rec = TurnRecord(
            turn_id=len(self.turns) + 1,
            surface=surface,
            is_full_snapshot=is_full,
            raw_output=output,
        )
        self.turns.append(rec)
        last_idx = len(self.turns) - 1
        for prev_idx in range(last_idx):
            prev = self.turns[prev_idx]
            if prev.masked_output is None and self._should_mask_turn(prev_idx, last_idx):
                prev.masked_output = self._format_masked_output(prev.raw_output)
        return rec

    def metrics(self) -> dict[str, int]:
        unmasked: list[int] = []
        masked: list[int] = []
        running_u = self.schema_tokens
        for idx, t in enumerate(self.turns):
            running_u += estimate_tokens(t.raw_output)
            unmasked.append(running_u)
            cur_m = self.schema_tokens
            for j in range(idx + 1):
                turn_j = self.turns[j]
                if self._should_mask_turn(j, idx):
                    rendered = turn_j.masked_output or self._format_masked_output(turn_j.raw_output)
                else:
                    rendered = turn_j.raw_output
                cur_m += estimate_tokens(rendered)
            masked.append(cur_m)
        return {
            "turns": len(self.turns),
            "schema_tokens": self.schema_tokens,
            "observation_tokens_raw": sum(estimate_tokens(t.raw_output) for t in self.turns),
            "peak_context_unmasked": max(unmasked, default=self.schema_tokens),
            "peak_context_masked": max(masked, default=self.schema_tokens),
            "cumulative_input_tokens_unmasked": sum(unmasked),
            "cumulative_input_tokens_masked": sum(masked),
        }


class _AnnotationActions:
    _pending_steps: list[dict[str, Any]]

    def annotate(self, items: list[dict[str, Any]], *, includeInCapture: bool = False) -> str:
        return self._visual(annotate=items, includeInCapture=includeInCapture)

    def clearAnnotations(self, ids: list[str] | None = None) -> str:
        return self._visual(clearAnnotations=True if ids is None else ids)

    def dryRun(
        self,
        steps: list[dict[str, Any]] | None = None,
        *,
        ttlMs: int = 8000,
        includeInCapture: bool = False,
    ) -> str:
        """Consume queued actions so REPL end-of-turn flush cannot execute them."""
        queued, self._pending_steps = self._pending_steps, []
        opts: dict[str, Any] = {"dryRun": True, "steps": queued + (steps or []), "ttlMs": ttlMs}
        if includeInCapture:
            opts["includeInCapture"] = True
        return self._visual(**opts)

    def guide(
        self,
        steps: list[dict[str, Any]],
        *,
        ttlMs: int = 8000,
        includeInCapture: bool = False,
    ) -> str:
        """Show numbered targets; redundant captions matching visible target labels collapse to the step badge."""
        return self.dryRun(steps, ttlMs=ttlMs, includeInCapture=includeInCapture)


class AppHandle(_AnnotationActions):
    def __init__(
        self,
        runtime: FasterMacUseRuntime,
        app_name: str,
        window: str | None = None,
        agent_id: str = "default",
        *,
        defer_init: bool = False,
        prefer_diff: bool = False,
        allowCrossSpace: bool = False,
    ) -> None:
        self.runtime = runtime
        self.app_name = app_name
        self.window = window
        self.agent_id = agent_id
        self._pending_steps: list[dict[str, Any]] = []
        self._target: dict[str, Any] = {"app": app_name, "window": window, "agent": agent_id}
        if allowCrossSpace:
            self._target["allowCrossSpace"] = True
        self._prefer_diff = prefer_diff
        self._fresh = True
        self._uninitialized = True
        self._initial_state = ""
        if not defer_init:
            self._ensure_initialized()

    def _visual(self, **options: Any) -> str:
        self._uninitialized = self._fresh = False
        return self.runtime.mac.execute({**self._target, **options})

    def _ensure_initialized(self) -> None:
        if self._uninitialized:
            self._uninitialized = False
            mode = {"diff": True} if self._prefer_diff else {"full": True}
            self._initial_state = self.runtime.mac.execute({**self._target, **mode})

    @property
    def initial_state(self) -> str:
        self._ensure_initialized()
        return self._initial_state

    @initial_state.setter
    def initial_state(self, val: str) -> None:
        self._uninitialized = False
        self._initial_state = val

    def has_pending(self) -> bool:
        return bool(self._pending_steps)

    def click(
        self,
        target: str | int | float | dict[str, Any] | None = None,
        y: int | float | None = None,
        *,
        rx: float | None = None,
        ry: float | None = None,
        button: str = "left",
        clicks: int = 1,
        modifiers: list[str] | None = None,
    ) -> AppHandle:
        """Click once by default. Right, middle, repeated and modified clicks use window events."""
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be left, right or middle")
        if type(clicks) is not int or not 1 <= clicks <= 3:
            raise ValueError("clicks must be 1, 2 or 3")
        if isinstance(modifiers, str):
            raise TypeError("modifiers must be a list of key names")
        step: dict[str, Any] = {"op": "click"}
        if button != "left":
            step["button"] = button
        if clicks != 1:
            step["clicks"] = clicks
        if modifiers is not None:
            step["modifiers"] = list(modifiers)
        if rx is not None and ry is not None:
            step.update(rx=float(rx), ry=float(ry))
        elif isinstance(target, dict) and "rx" in target and "ry" in target:
            step.update(rx=float(target["rx"]), ry=float(target["ry"]))
        elif y is not None and isinstance(target, (int, float)):
            step.update(x=int(target), y=int(y))
        elif isinstance(target, dict) and "x" in target and "y" in target:
            step.update(x=int(target["x"]), y=int(target["y"]))
        elif isinstance(target, int):
            step["index"] = target
        elif str(target).startswith(("@a", "@u", "@e", "@o")):
            step["uid"] = str(target)
        else:
            step["name"] = str(target)
        self._fresh = False
        self._pending_steps.append(step)
        return self

    tap = click

    def clickRel(self, rx: float, ry: float) -> AppHandle:
        return self.click(rx=rx, ry=ry)

    click_rel = clickRel

    def longPress(
        self,
        target: str | int | float | dict[str, Any] | None = None,
        y: int | float | None = None,
        ms: int = 650,
        *,
        rx: float | None = None,
        ry: float | None = None,
        duration_ms: int | None = None,
        allowForegroundFallback: bool = False,
    ) -> AppHandle:
        self._fresh = False
        dur = int(duration_ms if duration_ms is not None else ms)
        step: dict[str, Any] = {"op": "longPress", "durationMs": dur}
        if rx is not None and ry is not None:
            step["rx"] = float(rx)
            step["ry"] = float(ry)
        elif isinstance(target, dict):
            if "rx" in target and "ry" in target:
                step["rx"] = float(target["rx"])
                step["ry"] = float(target["ry"])
            elif "x" in target and "y" in target:
                step["x"] = int(target["x"])
                step["y"] = int(target["y"])
            elif target.get("uid"):
                step["uid"] = str(target["uid"])
            elif target.get("name") or target.get("target"):
                step["name"] = str(target.get("name") or target.get("target"))
            if target.get("ms") is not None or target.get("durationMs") is not None:
                step["durationMs"] = int(target.get("durationMs") or target.get("ms"))
        elif y is not None and isinstance(target, (int, float)):
            step["x"] = int(target)
            step["y"] = int(y)
        elif isinstance(target, int):
            step["index"] = target
        elif target is not None and str(target).startswith(("@a", "@u", "@e", "@o")):
            step["uid"] = str(target)
        elif target is not None:
            step["name"] = str(target)
        if allowForegroundFallback is True or (isinstance(target, dict) and target.get("allowForegroundFallback") is True):
            step["allowForegroundFallback"] = True
        self._pending_steps.append(step)
        return self

    long_press = longPress
    hold = longPress

    def longPressRel(self, rx: float, ry: float, ms: int = 650, *, allowForegroundFallback: bool = False) -> AppHandle:
        return self.longPress(rx=rx, ry=ry, ms=ms, allowForegroundFallback=allowForegroundFallback)

    long_press_rel = longPressRel

    def moveCursor(
        self,
        target: str | int | float | dict[str, Any] | None = None,
        y: int | float | None = None,
        *,
        rx: float | None = None,
        ry: float | None = None,
    ) -> AppHandle:
        self._fresh = False
        if rx is not None and ry is not None:
            self._pending_steps.append({"op": "move", "rx": float(rx), "ry": float(ry)})
        elif isinstance(target, dict) and "rx" in target and "ry" in target:
            self._pending_steps.append({"op": "move", "rx": float(target["rx"]), "ry": float(target["ry"])})
        elif y is not None and isinstance(target, (int, float)):
            self._pending_steps.append({"op": "move", "x": int(target), "y": int(y)})
        elif isinstance(target, dict) and "x" in target and "y" in target:
            self._pending_steps.append({"op": "move", "x": int(target["x"]), "y": int(target["y"])})
        elif str(target).startswith(("@a", "@u", "@e", "@o")):
            self._pending_steps.append({"op": "move", "uid": str(target)})
        else:
            self._pending_steps.append({"op": "move", "name": str(target)})
        return self

    move = moveCursor
    hover = moveCursor

    def scroll(
        self,
        dy: int | str | dict[str, Any] = -320,
        dx: int = 0,
        x: int | None = None,
        y: int | None = None,
        *,
        count: int | None = None,
        amount: int | None = None,
        rx: float | None = None,
        ry: float | None = None,
    ) -> AppHandle:
        self._fresh = False
        if isinstance(dy, dict):
            step: dict[str, Any] = {"op": "scroll"}
            if dy.get("direction"):
                step["direction"] = str(dy["direction"])
            if dy.get("dy") is not None:
                step["dy"] = int(dy["dy"])
            elif not dy.get("direction"):
                step["dy"] = -320
            if dy.get("dx") is not None:
                step["dx"] = int(dy["dx"])
            elif not dy.get("direction"):
                step["dx"] = 0
            if dy.get("x") is not None:
                step["x"] = int(dy["x"])
            if dy.get("y") is not None:
                step["y"] = int(dy["y"])
            if dy.get("rx") is not None and dy.get("ry") is not None:
                step["rx"] = float(dy["rx"])
                step["ry"] = float(dy["ry"])
            if dy.get("count") is not None:
                step["count"] = int(dy["count"])
        elif isinstance(dy, str):
            step = {"op": "scroll", "direction": dy}
            if amount is not None:
                step["dy"] = int(amount)
            if x is not None:
                step["x"] = int(x)
            if y is not None:
                step["y"] = int(y)
            if rx is not None and ry is not None:
                step["rx"] = float(rx)
                step["ry"] = float(ry)
            if count is not None:
                step["count"] = int(count)
        else:
            step = {"op": "scroll", "dy": int(dy), "dx": int(dx)}
            if x is not None:
                step["x"] = int(x)
            if y is not None:
                step["y"] = int(y)
            if rx is not None and ry is not None:
                step["rx"] = float(rx)
                step["ry"] = float(ry)
            if count is not None:
                step["count"] = int(count)
        self._pending_steps.append(step)
        return self

    def swipe(
        self,
        from_x: int | float | str | dict[str, Any],
        from_y: int | float | None = None,
        to_x: int | float | None = None,
        to_y: int | float | None = None,
        *,
        distance: float | None = None,
        count: int | None = None,
        duration_ms: int | None = None,
        rx: float | None = None,
        ry: float | None = None,
        to_rx: float | None = None,
        to_ry: float | None = None,
        allowForegroundFallback: bool = False,
    ) -> AppHandle:
        self._fresh = False
        if isinstance(from_x, str):
            step: dict[str, Any] = {"op": "drag", "direction": from_x}
            if distance is not None:
                step["distance"] = float(distance)
            if count is not None:
                step["count"] = int(count)
            if duration_ms is not None:
                step["durationMs"] = int(duration_ms)
        elif isinstance(from_x, dict):
            step = {"op": "drag", **from_x}
        elif rx is not None and ry is not None and to_rx is not None and to_ry is not None:
            step = {"op": "drag", "rx": float(rx), "ry": float(ry), "toRx": float(to_rx), "toRy": float(to_ry)}
            if duration_ms is not None:
                step["durationMs"] = int(duration_ms)
            if count is not None:
                step["count"] = int(count)
        else:
            step = {
                "op": "drag",
                "x": int(from_x),
                "y": int(from_y or 0),
                "toX": int(to_x if to_x is not None else from_x),
                "toY": int(to_y if to_y is not None else (from_y or 0)),
            }
            if duration_ms is not None:
                step["durationMs"] = int(duration_ms)
            if count is not None:
                step["count"] = int(count)
        if allowForegroundFallback is True:
            step["allowForegroundFallback"] = True
        self._pending_steps.append(step)
        return self

    drag = swipe

    def set(self, target: str, value: str) -> AppHandle:
        self._fresh = False
        if str(target).startswith(("@a", "@u", "@e", "@o")):
            self._pending_steps.append({"op": "set", "uid": str(target), "value": str(value)})
        else:
            self._pending_steps.append({"op": "set", "name": str(target), "value": str(value)})
        return self

    fill = set

    def typeText(self, text: str) -> AppHandle:
        self._fresh = False
        self._pending_steps.append({"op": "type", "value": str(text)})
        return self

    type = typeText

    def pressKey(self, chord: str) -> AppHandle:
        self._fresh = False
        self._pending_steps.append({"op": "key", "name": str(chord)})
        return self

    key = pressKey
    press = pressKey

    def menu(self, path: list[str]) -> AppHandle:
        self._fresh = False
        self._pending_steps.append({"op": "menu", "path": list(path)})
        return self

    def ocr(self, clip: dict[str, float] | None = None, *, ocrMode: str = "auto") -> AppHandle:
        if ocrMode not in ("auto", "delta", "full"):
            raise ValueError("ocrMode must be auto, delta or full")
        self._fresh = False
        step: dict[str, Any] = {"op": "ocr"}
        if ocrMode != "auto":
            step["ocrMode"] = ocrMode
        if clip is not None:
            step["clip"] = clip
        self._pending_steps.append(step)
        return self

    def ocrValue(self, clip: dict[str, float] | None = None, *, ocrMode: str = "auto") -> str:
        out = self.ocr(clip, ocrMode=ocrMode).flush(diff=True)
        ocr_lines = [
            line
            for line in out.splitlines()
            if line.startswith(("[ocr:", "@ocr", "+ @ocr ", "~ @ocr ", "- @ocr ", "@ax-text ", "# continuity_status=", "# ax_blind ", "# ocr_recovery ", "! errors:"))
        ]
        return "\n".join(ocr_lines) if ocr_lines else out

    def screenshot(self, path: str | dict[str, Any] | None = None, *, clip: dict[str, float] | None = None) -> AppHandle:
        self._fresh = False
        if isinstance(path, dict):
            if clip is None:
                clip = path.get("clip")
            path = path.get("path") or path.get("file")
        step: dict[str, Any] = {"op": "screenshot"}
        if path:
            step["value"] = str(path)
        if clip is not None:
            step["clip"] = clip
        self._pending_steps.append(step)
        return self

    def screenshotValue(self, path: str | dict[str, Any] | None = None, *, clip: dict[str, float] | None = None) -> str:
        if self.has_pending():
            flushed = self.flush(diff=True)
            sess = self.runtime._get_agent_session(self.agent_id)
            if sess.active_outputs is not None and flushed:
                sess.active_outputs.append(flushed)
        out = self.screenshot(path, clip=clip).flush(diff=True)
        m = re.search(r'^# screenshot path="([^"]+)"', out, re.MULTILINE)
        if m:
            return m.group(1)
        err_m = re.search(r"^! errors:\s*(.+)$", out, re.MULTILINE)
        if err_m:
            raise RuntimeError(err_m.group(1).strip())
        raise RuntimeError(f"Screenshot failed on app {self.app_name}: {out}")

    def waitForVisualChange(self, timeoutMs: int = 5000, clip: dict[str, float] | None = None,
                            minChangedPx: int = 1) -> AppHandle:
        self._fresh = False
        step: dict[str, Any] = {"op": "waitForVisualChange", "timeoutMs": int(timeoutMs),
                                "minChangedPx": int(minChangedPx)}
        if clip is not None:
            step["clip"] = clip
        self._pending_steps.append(step)
        return self

    def waitForVisualQuiet(self, quietMs: int = 180, timeoutMs: int = 3000,
                           clip: dict[str, float] | None = None) -> AppHandle:
        self._fresh = False
        step: dict[str, Any] = {"op": "waitForVisualQuiet", "timeoutMs": int(timeoutMs), "quietMs": int(quietMs)}
        if clip is not None:
            step["clip"] = clip
        self._pending_steps.append(step)
        return self

    def wait(self, ms: int | float = 250) -> AppHandle:
        self._fresh = False
        self._pending_steps.append({"op": "wait", "ms": max(0, int(round(float(ms))))})
        return self

    sleep = wait

    def expect(self, conditions: dict[str, Any] | None = None, **fields: Any) -> AppHandle:
        self._pending_steps.append({"op": "expect", "expect": {**(conditions or {}), **fields}})
        return self

    def diff(self) -> str:
        return self.flush(diff=True)

    def snapshot(self, rootUid: str | None = None) -> str:
        if rootUid is None and self._fresh and not self._prefer_diff and not self._pending_steps:
            self._fresh = False
            return self.initial_state
        return self.flush(diff=False, rootUid=rootUid)

    def flush(self, diff: bool | None = None, *, full: bool = False, rootUid: str | None = None,
              observe: str | None = None, abortOnModal: bool = True) -> str:
        self._fresh = False
        if diff is None:
            diff = self._prefer_diff or not self._uninitialized
        req = {**self._target, "diff": diff and not full and rootUid is None}
        if rootUid is not None:
            req["rootUid"] = rootUid
        if self._pending_steps:
            req["steps"], self._pending_steps = self._pending_steps, []
        _execution_options(req, observe, abortOnModal)
        out = self.runtime.mac.execute(req)
        if self._uninitialized:
            self.initial_state = out
        self._prefer_diff = True
        return out


def _execution_options(req: dict[str, Any], observe: str | None, abort: bool) -> None:
    steps = req.get("steps") or []
    if steps and steps[-1].get("op") == "expect":
        req["expect"] = steps.pop()["expect"]
        observe = observe or "verify"
    for i in reversed(range(len(steps))):
        if steps[i].get("op") == "expect" and i and steps[i-1].get("op") != "expect":
            steps[i-1]["expect"] = steps.pop(i)["expect"]
    if observe:
        req["observe"] = observe
    if not abort:
        req["abortOnModal"] = False


class _CallableStr(str):
    def __call__(self) -> str:
        return str(self)


class _TabListStr(str):
    def __iter__(self):
        return iter(self.splitlines())


class TabHandle(_AnnotationActions):
    def __init__(
        self,
        runtime: FasterMacUseRuntime,
        tab_id: str,
        url: str | None = None,
        mode: str = "chrome",
        session_name: str = "Agent",
        agent_id: str = "default",
        window: str | None = None,
        window_id: int | None = None,
        chrome_tab_id: int | None = None,
        reuse_existing: bool = False,
        require_extension: bool = False,
        ephemeral: bool = False,
        keep: bool = False,
        keep_reason: str = "",
        recycle: bool = True,
        allow_audio: bool | None = None,
        profile: str | None = None,
        *,
        defer_init: bool = False,
    ) -> None:
        self.runtime = runtime
        self.tab_id = tab_id
        self.mode = mode
        self.session_name = session_name
        self.agent_id = agent_id
        self.window = window
        self.window_id = window_id
        self.chrome_tab_id = chrome_tab_id
        self._autofill_origin: str | None = None
        self._autofill_document: str | None = None
        self._field_bindings: dict[tuple[str, str], tuple[str, str]] = {}
        self.reuse_existing = reuse_existing
        self.require_extension = require_extension
        self.ephemeral = ephemeral
        self.keep_flag = keep
        self.keep_reason = keep_reason
        self.recycle = recycle
        self.allow_audio = allow_audio
        self.profile = profile
        self._autofill_receipt = ""
        self._autofill_result: dict[str, Any] | None = None
        self._pending_steps: list[dict[str, Any]] = []
        self._pending_macros: list[dict[str, Any]] = []
        self._pending_observe: str | None = None
        self._guarded_next = False
        self._force_ocr: bool = False
        init_req: dict[str, Any] = {
            "agent": agent_id,
            "session": tab_id,
            "url": url,
            "mode": mode,
            "sessionLabel": session_name,
        }
        if window:
            init_req["window"] = window
        if window_id is not None:
            init_req["windowId"] = window_id
        if chrome_tab_id is not None:
            init_req["chromeTabId"] = chrome_tab_id
        if reuse_existing:
            init_req["reuseExisting"] = True
        if require_extension:
            init_req["requireExtension"] = True
        if ephemeral:
            init_req["ephemeral"] = True
        if keep:
            init_req["keep"] = True
            if keep_reason:
                init_req["keepReason"] = keep_reason
        if not recycle:
            init_req["recycle"] = False
        if allow_audio is not None:
            init_req["audio"] = bool(allow_audio)
        if profile:
            init_req["profile"] = str(profile)
        self._init_req = init_req
        self._requested_origin = normalize_target_origin(_normalize_nav_url(url))
        self._uninitialized = True
        self._initial_state = ""
        if not defer_init:
            self._ensure_initialized()
        self._fresh = True

    def _pin_chrome_id(self) -> None:
        # Capture an ID assigned during creation before a replacement event
        # changes the adapter, even if the caller never reads chromeTabId.
        if self.chrome_tab_id is None and self.mode != "headless":
            sess = self.runtime.browser._tabs.get(self.tab_id)
            if sess is not None and sess.is_extension:
                self.chrome_tab_id = sess._raw_page.chrome_tab_id
                self.profile = sess._raw_page.profile_id or self.profile

    def _check_bound_target(self) -> None:
        # Session-only operations (close, keep, fetch, ...) must not follow a replacement.
        if self.chrome_tab_id is not None:
            sess = self.runtime.browser._tabs.get(self.tab_id)
            if sess is not None:
                self.runtime.browser._check_chrome_target(sess, self.chrome_tab_id, self.profile, self.window_id)

    def _ensure_initialized(self) -> None:
        if self._uninitialized:
            self._uninitialized = False
            self._initial_state = self.runtime.browser.execute_batch(dict(self._init_req))
            self._pin_chrome_id()
        else:
            self._check_bound_target()

    @property
    def initial_state(self) -> str:
        self._ensure_initialized()
        return self._initial_state

    @initial_state.setter
    def initial_state(self, val: str) -> None:
        self._uninitialized = False
        self._initial_state = val

    def has_pending(self) -> bool:
        return bool(self._autofill_receipt or self._pending_steps or self._pending_macros or self._force_ocr)

    @property
    def id(self) -> int | str:
        chrome_id = self.chromeTabId
        return chrome_id if chrome_id is not None else self.tab_id

    @property
    def chromeTabId(self) -> int | None:
        """Numeric Chrome ID for MV3 attachment, absent for non-Chrome tabs."""
        if self.chrome_tab_id is not None:
            return self.chrome_tab_id
        if self._uninitialized and self.tab_id not in self.runtime.browser._tabs:
            self._ensure_initialized()
        else:
            self._pin_chrome_id()
        return self.chrome_tab_id

    def _visual(self, **options: Any) -> str:
        if options.get("dryRun"):
            self._pending_macros.clear()
            self._guarded_next = self._force_ocr = False
        self._ensure_initialized()
        self._fresh = False
        return self.runtime.browser.execute_batch({
            "session": self.tab_id, "agent": self.agent_id, "mode": self.mode, **options,
        })

    def _flush_pending_for_read(self) -> None:
        if self.has_pending():
            flushed = self.flush(diff=True)
            sess = self.runtime._get_agent_session(self.agent_id)
            if sess.active_outputs is not None and flushed:
                sess.active_outputs.append(flushed)
        else:
            self._ensure_initialized()

    def _live_url(self) -> str:
        live_fn = getattr(self.runtime.browser, "get_live_tab_url", None)
        if callable(live_fn):
            live = live_fn(self.tab_id)
            if isinstance(live, str):
                return live
        sess = self.runtime.browser._tabs.get(self.tab_id)
        if sess is not None:
            raw_u = getattr(getattr(sess, "_raw_page", None), "url", None)
            if isinstance(raw_u, str) and raw_u:
                return raw_u
            if isinstance(getattr(sess, "last_url", None), str) and sess.last_url:
                return sess.last_url
        return str(self.runtime.browser._tab_last_urls.get(self.tab_id, ""))

    def _live_title(self) -> str:
        live_fn = getattr(self.runtime.browser, "get_live_tab_title", None)
        if callable(live_fn):
            live = live_fn(self.tab_id)
            if isinstance(live, str):
                return live
        sess = self.runtime.browser._tabs.get(self.tab_id)
        if sess is not None and isinstance(getattr(sess, "last_title", None), str) and sess.last_title:
            return sess.last_title
        return str(self.runtime.browser._tab_last_titles.get(self.tab_id, ""))

    @property
    def url(self) -> str:
        self._flush_pending_for_read()
        return _CallableStr(self._live_url())

    @property
    def title(self) -> str:
        self._flush_pending_for_read()
        return _CallableStr(self._live_title())

    def goto(self, url: str, *, quiet: bool = False, observe: str | None = None) -> TabHandle:
        self._fresh = False
        self._requested_origin = normalize_target_origin(_normalize_nav_url(url))
        self._pending_steps.append({"op": "goto", "url": str(url)})
        if quiet:
            self._pending_observe = "none"
        elif observe:
            self._pending_observe = str(observe)
        return self

    navigate = goto

    def reload(self) -> TabHandle:
        self._fresh = False
        cur_url = self._live_url()
        if not cur_url or cur_url == "about:blank":
            raise RuntimeError(f"Tab {self.tab_id} has no URL to reload")
        self._pending_steps.append({"op": "goto", "url": cur_url})
        return self

    def click(
        self,
        target: str | int | float | dict[str, Any] | None = None,
        y: int | float | None = None,
        *,
        x: int | float | None = None,
        selector: str | None = None,
        optional: bool = False,
        **kwargs: Any,
    ) -> TabHandle:
        self._fresh = False
        step: dict[str, Any] = {"op": "click"}
        if isinstance(target, dict):
            for k, v in target.items():
                if v is not None:
                    step[k] = v
        elif y is not None and isinstance(target, (int, float)):
            step["x"] = int(round(float(target)))
            step["y"] = int(round(float(y)))
        elif target is not None:
            step["uid"] = str(target)
        if x is not None:
            step["x"] = int(round(float(x)))
        if y is not None and not isinstance(target, (int, float)):
            step["y"] = int(round(float(y)))
        if selector is not None:
            step["selector"] = str(selector)
        if optional:
            step["optional"] = True
        for k, v in kwargs.items():
            if v is not None:
                step[k] = v
        self._pending_steps.append(step)
        return self

    def moveCursor(self, target: str | int | float | dict[str, Any], y: int | float | None = None) -> TabHandle:
        self._fresh = False
        if isinstance(target, dict):
            step: dict[str, Any] = {"op": "move"}
            for k, v in target.items():
                if v is not None:
                    step[k] = v
            self._pending_steps.append(step)
        elif y is not None and isinstance(target, (int, float)):
            self._pending_steps.append({"op": "move", "x": int(round(float(target))), "y": int(round(float(y)))})
        else:
            self._pending_steps.append({"op": "move", "uid": str(target)})
        return self

    move = moveCursor
    hover = moveCursor

    def scroll(
        self,
        delta: int | dict[str, int] | None = None,
        /,
        dy: int | None = None,
        *,
        dx: int | None = None,
        x: int = 0,
        y: int = 0,
    ) -> TabHandle:
        """Scroll the page by CSS pixels. One positional delta is vertical, two are (dx, dy)."""
        if isinstance(delta, dict):
            dx = delta.get("dx", delta.get("x", dx))
            dy = delta.get("dy", delta.get("y", dy))
        elif delta is not None:
            if dy is None:
                dy = delta
            else:
                dx = delta
        left = int(x if dx is None else dx)
        top = int(y if dy is None else dy)
        return self.eval(f"window.scrollBy({left}, {top})")

    def _queue_form_steps(self, steps: list[dict[str, Any]]) -> TabHandle:
        # Pin what the caller observed, before a later flush or value read can
        # see another document or a replacement for this logical session.
        self._ensure_initialized()
        sess = self.runtime.browser._tabs.get(self.tab_id)
        if sess is None:
            raise RuntimeError(f"Form tab {self.tab_id} is closed")
        if sess.is_extension:
            self.runtime.browser._check_chrome_target(sess, self.chrome_tab_id, self.profile, self.window_id)
            self.chrome_tab_id = self.chromeTabId
            self.profile = sess._raw_page.profile_id or self.profile
        expected = self._requested_origin or normalize_target_origin(sess.last_url)
        for step in steps:
            if "chromeTabId" in step and step["chromeTabId"] != self.chrome_tab_id:
                raise ValueError("Autofill plan belongs to a different Chrome tab")
            if expected:
                if "targetOrigin" in step and normalize_target_origin(step["targetOrigin"]) != expected:
                    raise RuntimeError("Form target origin mismatch")
                step.setdefault("targetOrigin", expected)
            if self.chrome_tab_id is not None:
                step.setdefault("chromeTabId", self.chrome_tab_id)
        self._fresh = False
        self._pending_steps.extend(steps)
        return self

    def fill(self, target: str, value: str, append: bool = False) -> TabHandle:
        step: dict[str, Any] = {"op": "fill", "uid": str(target), "value": str(value)}
        if append:
            step["append"] = True
        return self._queue_form_steps([step])

    set = fill

    def type(self, target: str, value: str, append: bool = False) -> TabHandle:
        return self.fill(target, value, append=append)

    def select(self, target: str, value: str) -> TabHandle:
        return self._queue_form_steps([{"op": "select", "uid": str(target), "value": str(value)}])

    def press(self, key: str = "Enter") -> TabHandle:
        self._fresh = False
        self._pending_steps.append({"op": "press", "key": str(key)})
        return self

    def wait(self, ms: int | float = 250) -> TabHandle:
        self._fresh = False
        self._pending_steps.append({"op": "wait", "ms": max(0, int(round(float(ms))))})
        return self

    sleep = wait

    def waitFor(
        self,
        condition: str | list[str] | dict[str, Any] | None = None,
        timeoutMs: int | float | dict[str, Any] | None = None,
        *,
        quiet: bool = False,
        observe: str | None = None,
        **kwargs: Any,
    ) -> TabHandle:
        step = self._wait_step(condition, timeoutMs, kwargs)
        if step.get("required"):
            raise ValueError("[WAIT_FAILED] use tab.requireWait(...) for a required condition")
        self._pending_steps.append(step)
        if quiet:
            self._pending_observe = "none"
        elif observe:
            self._pending_observe = str(observe)
        return self

    wait_for = waitFor
    waitUntil = waitFor

    def requireWait(
        self,
        condition: str | list[str] | dict[str, Any] | None = None,
        timeoutMs: int | float | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> TabHandle:
        """Confirm before queuing any dependent action, even an immediate host call."""
        step = self._wait_step(condition, timeoutMs, kwargs)
        self._pending_steps.append({**step, "op": "waitFor", "required": True})
        if self.flush() == USER_STOPPED_ERROR:
            raise RuntimeError(USER_STOPPED_ERROR)
        self._guarded_next = True
        return self

    def _wait_step(
        self,
        condition: str | list[str] | dict[str, Any] | None,
        timeoutMs: int | float | dict[str, Any] | None,
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        self._fresh = False
        step: dict[str, Any] = {"op": "waitFor"}
        if isinstance(condition, dict):
            for k, v in condition.items():
                if v is not None:
                    step[k] = v
        elif isinstance(condition, (list, tuple)):
            step["anyText"] = [str(x) for x in condition if x is not None]
        elif isinstance(condition, str) and condition:
            step["target"] = condition
        if isinstance(timeoutMs, dict):
            kwargs = {**timeoutMs, **kwargs}
            timeoutMs = None
        if timeoutMs is not None:
            step["timeoutMs"] = max(0, int(round(float(timeoutMs))))
        for k, v in kwargs.items():
            if v is not None:
                if k == "timeout_ms":
                    step["timeoutMs"] = max(0, int(round(float(v))))
                elif k in ("timeout_s", "timeoutSeconds"):
                    step["timeoutMs"] = max(0, int(round(float(v) * 1000.0)))
                elif k == "timeout":
                    tv = float(v)
                    step["timeoutMs"] = max(0, int(round(tv * 1000.0 if 0 < tv <= 120 else tv)))
                elif k == "any_text":
                    step["anyText"] = list(v) if isinstance(v, (list, tuple)) else [str(v)]
                elif k == "text_gone":
                    step["textGone"] = str(v)
                elif k == "selector_gone":
                    step["selectorGone"] = str(v)
                elif k == "fail_on":
                    step["failOn"] = v
                elif k == "abort_on":
                    step["abortOn"] = v
                elif k == "interval_ms":
                    step["intervalMs"] = max(50, int(round(float(v))))
                elif k == "change_js":
                    step["changeJs"] = str(v)
                else:
                    step[k] = v
        if "timeoutMs" not in step:
            if step.get("timeout_s") is not None or step.get("timeoutSeconds") is not None:
                raw_s = step.pop("timeout_s", None)
                if raw_s is None:
                    raw_s = step.pop("timeoutSeconds", None)
                step["timeoutMs"] = max(0, int(round(float(raw_s) * 1000.0)))
            elif step.get("timeout") is not None:
                tv = float(step.pop("timeout"))
                step["timeoutMs"] = max(0, int(round(tv * 1000.0 if 0 < tv <= 120 else tv)))
        return step

    def waitForEval(
        self,
        code: str,
        timeoutMs: int | float | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> TabHandle:
        return self.waitFor({"js": str(code)}, timeoutMs, **kwargs)

    wait_for_eval = waitForEval

    def waitForValue(self, code: str, timeoutMs: int = 5000, *, intervalMs: int | None = None) -> Any:
        """Poll a read-only JS expression or function. Only undefined means pending."""
        self._fresh = False
        if self.has_pending():
            self._guarded_next = True
        self._flush_pending_for_read()
        step = {
            "op": "waitFor", "timeoutMs": max(1, int(timeoutMs)), "js": str(code),
            "required": True, "readValue": True, "captchaSolve": False, "captchaHandoff": False,
        }
        if intervalMs is not None:
            step["intervalMs"] = max(50, int(intervalMs))
        result = self.runtime.browser.evaluate_value(
            code="", agent=self.agent_id, session=self.tab_id, mode=self.mode,
            session_name=self.session_name, window=self.window, window_id=self.window_id,
            chrome_tab_id=self.chrome_tab_id, profile=self.profile, require_extension=self.require_extension,
            step_override=step,
        )
        if is_user_stopped():
            raise RuntimeError(USER_STOPPED_ERROR)
        if not isinstance(result, dict) or "value" not in result:
            raise RuntimeError("[WAIT_FAILED] waitForValue interrupted or missing a serializable value")
        return result["value"]

    wait_for_value = waitForValue

    def waitForChange(
        self,
        code: str,
        timeoutMs: int | float | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> TabHandle:
        return self.waitFor({"changeJs": str(code)}, timeoutMs, **kwargs)

    wait_for_change = waitForChange

    def waitForCaptchaClear(
        self,
        timeoutMs: int | float | dict[str, Any] | None = 120000,
        **kwargs: Any,
    ) -> TabHandle:
        return self.waitFor({"captchaClear": True}, timeoutMs, **kwargs)

    wait_for_captcha_clear = waitForCaptchaClear
    waitForCaptcha = waitForCaptchaClear
    wait_for_captcha = waitForCaptchaClear

    def solveCaptcha(
        self,
        timeoutMs: int | float | dict[str, Any] | None = 120000,
        **kwargs: Any,
    ) -> TabHandle:
        self._fresh = False
        step: dict[str, Any] = {"op": "solveCaptcha"}
        if isinstance(timeoutMs, dict):
            kwargs = {**timeoutMs, **kwargs}
        elif timeoutMs is not None:
            step["timeoutMs"] = max(5000, int(round(float(timeoutMs))))
        for k, v in kwargs.items():
            if v is not None:
                if k in ("timeout_ms",):
                    step["timeoutMs"] = max(5000, int(round(float(v))))
                elif k in ("use_solver",):
                    step["useSolver"] = bool(v)
                else:
                    step[k] = v
        self._pending_steps.append(step)
        return self

    solve_captcha = solveCaptcha

    def captchaTiles(
        self,
        tiles: list[int] | dict[str, Any] | None = None,
        verify: bool = True,
        **kwargs: Any,
    ) -> TabHandle:
        """Click reCAPTCHA grid tiles you picked from solveCaptcha's grid screenshot (1-based, row-major)."""
        self._fresh = False
        if isinstance(tiles, dict):
            kwargs = {**tiles, **kwargs}
            tiles = kwargs.pop("tiles", None)
        step: dict[str, Any] = {"op": "captchaTiles", "tiles": [int(t) for t in tiles or []], "verify": bool(kwargs.pop("verify", verify))}
        step.update({k: v for k, v in kwargs.items() if v is not None})
        self._pending_steps.append(step)
        return self

    captcha_tiles = captchaTiles

    def captchaStatus(self) -> dict[str, Any]:
        self._fresh = False
        sess_cur = self.runtime._agents.get(self.agent_id)
        if sess_cur is not None:
            sess_cur.cua._materialize_deferred_handles(exclude=self)
        init_url: str | None = None
        fused_pre: list[dict[str, Any]] | None = None
        if self._can_fuse_into_value_eval():
            if self._uninitialized:
                self._uninitialized = False
                raw_u = self._init_req.get("url")
                init_url = str(raw_u) if raw_u is not None else None
            if self._pending_steps:
                fused_pre = list(self._pending_steps)
                self._pending_steps.clear()
        elif self.has_pending() or self._uninitialized:
            flushed = self.flush(diff=True)
            sess = self.runtime._get_agent_session(self.agent_id)
            if sess.active_outputs is not None and flushed:
                sess.active_outputs.append(flushed)
        eval_kwargs: dict[str, Any] = {
            "code": "",
            "agent": self.agent_id,
            "session": self.tab_id,
            "mode": self.mode,
            "session_name": self.session_name,
            "window": self.window,
            "window_id": self.window_id,
            "chrome_tab_id": self.chrome_tab_id,
            "profile": self.profile,
            "require_extension": self.require_extension,
            "step_override": {"op": "captchaStatus"},
        }
        if init_url is not None:
            eval_kwargs["url"] = init_url
        if self.reuse_existing:
            eval_kwargs["reuse_existing"] = True
        if fused_pre:
            eval_kwargs["pre_steps"] = fused_pre
        raw = self.runtime.browser.evaluate_value(**eval_kwargs)
        self._pin_chrome_id()
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        return {"detected": False}

    captcha_status = captchaStatus
    detectCaptcha = captchaStatus
    detect_captcha = captchaStatus
    inspectCaptcha = captchaStatus
    inspect_captcha = captchaStatus

    def text(self, selector: str | dict[str, Any] = "", maxChars: int = 4000, **kwargs: Any) -> TabHandle:
        self._fresh = False
        step: dict[str, Any] = {"op": "text"}
        if isinstance(selector, dict):
            if selector.get("selector") or selector.get("target") or selector.get("uid"):
                step["selector"] = str(selector.get("selector") or selector.get("target") or selector.get("uid"))
            step["maxChars"] = int(selector.get("maxChars") or selector.get("max_chars") or maxChars or 4000)
        else:
            if selector:
                step["selector"] = str(selector)
            step["maxChars"] = int(kwargs.get("max_chars") or kwargs.get("maxChars") or maxChars or 4000)
        self._pending_steps.append(step)
        return self

    readText = text
    readMain = text

    def _can_fuse_into_value_eval(self) -> bool:
        if self._autofill_receipt or self._pending_macros or self._force_ocr:
            return False
        for st in self._pending_steps:
            if not isinstance(st, dict):
                return False
            op = str(st.get("op") or st.get("action") or "").strip().lower()
            if "targetOrigin" in st or "chromeTabId" in st:
                return False
            if self._guarded_next and op == "eval":
                # Flush deferred evals before sending a dependent operation.
                return False
            if st.get("files") or op in (
                "upload",
                "goto",
                "navigate",
                "open",
                "screenshot",
                "viewport",
                "setviewport",
                "resetviewport",
                "errors",
                "clearerrors",
                "webmcp",
                "calltool",
                "close",
            ):
                return False
        return True

    def textValue(self, selector: str | dict[str, Any] = "", maxChars: int = 4000, **kwargs: Any) -> str:
        sel_str = ""
        cap = int(kwargs.get("max_chars") or kwargs.get("maxChars") or maxChars or 4000)
        if isinstance(selector, dict):
            sel_str = str(selector.get("selector") or selector.get("target") or selector.get("uid") or "")
            cap = int(selector.get("maxChars") or selector.get("max_chars") or cap)
        elif selector:
            sel_str = str(selector)
        val = self._read_value("", None, {"op": "text", "selector": sel_str, "maxChars": cap})
        return "" if val is None else str(val)

    def eval(self, code: str, options: int | dict[str, Any] | None = None) -> TabHandle:
        self._fresh = False
        step_obj: dict[str, Any] = {"op": "eval", "code": str(code)}
        if isinstance(options, int) and not isinstance(options, bool):
            step_obj["maxChars"] = options
        elif isinstance(options, dict):
            raw_mc = options.get("maxChars") if options.get("maxChars") is not None else options.get("max_chars")
            if raw_mc is not None:
                step_obj["maxChars"] = int(raw_mc)
        self._pending_steps.append(step_obj)
        return self

    evaluate = eval

    def evalValue(
        self,
        code: str,
        options: int | dict[str, Any] | None = None,
        *,
        maxChars: int | None = None,
        max_chars: int | None = None,
    ) -> Any:
        cap: int | None = maxChars if maxChars is not None else max_chars
        if cap is None:
            if isinstance(options, int) and not isinstance(options, bool):
                cap = options
            elif isinstance(options, dict) and (
                options.get("maxChars") is not None or options.get("max_chars") is not None
            ):
                raw_cap = options.get("maxChars") if options.get("maxChars") is not None else options.get("max_chars")
                cap = int(raw_cap)
        return self._read_value(code, cap)

    def _read_value(
        self, code: str, cap: int | None, step: dict[str, Any] | None = None,
        *, text_reads: tuple[BrowserTabSession, list[str]] | None = None,
    ) -> Any:
        self._fresh = False
        sess_cur = self.runtime._agents.get(self.agent_id)
        if sess_cur is not None:
            sess_cur.cua._materialize_deferred_handles(exclude=self)
        init_url: str | None = None
        fused_pre: list[dict[str, Any]] | None = None
        guarded = self._guarded_next
        if self._can_fuse_into_value_eval() and not (step and step["op"] == "prepareAutofill" and self._pending_steps):
            if self._uninitialized:
                self._uninitialized = False
                raw_u = self._init_req.get("url")
                init_url = str(raw_u) if raw_u is not None else None
            if self._pending_steps:
                fused_pre = list(self._pending_steps)
                self._pending_steps.clear()
        elif self.has_pending() or self._uninitialized:
            flushed = self.flush(diff=True)
            sess = self.runtime._get_agent_session(self.agent_id)
            if sess.active_outputs is not None and flushed:
                sess.active_outputs.append(flushed)
        eval_kwargs: dict[str, Any] = {
            "code": str(code),
            "agent": self.agent_id,
            "session": self.tab_id,
            "mode": self.mode,
            "session_name": self.session_name,
            "window": self.window,
            "window_id": self.window_id,
            "chrome_tab_id": self.chrome_tab_id,
            "profile": self.profile,
            "require_extension": self.require_extension,
        }
        if text_reads:
            eval_kwargs["text_reads"] = text_reads
        if step:
            eval_kwargs["step_override"] = step
        if init_url is not None:
            eval_kwargs["url"] = init_url
        if self.reuse_existing:
            eval_kwargs["reuse_existing"] = True
        if fused_pre:
            eval_kwargs["pre_steps"] = fused_pre
        if cap is not None:
            eval_kwargs["max_chars"] = cap
        if guarded:
            eval_kwargs["guarded"] = True
            self._guarded_next = False
        val = self.runtime.browser.evaluate_value(**eval_kwargs)
        self._pin_chrome_id()
        if cap is not None and cap > 0 and isinstance(val, str) and len(val) > cap:
            return val[:cap]
        return val

    evaluateValue = evalValue
    evaluate_value = evalValue

    def callTool(self, name: str, args: dict[str, Any] | None = None) -> TabHandle:
        step = {"op": "webmcp", "name": str(name), "args": args or {}}
        return self._queue_form_steps([step])

    def saveMacro(
        self,
        name: str,
        steps: list[dict[str, Any]] | None = None,
        description: str = "",
    ) -> TabHandle:
        self._fresh = False
        if steps is not None:
            self.runtime.browser.save_macro(
                name=name,
                steps=steps,
                description=description,
                tab_id=self.tab_id,
            )
        else:
            self._pending_macros.append(
                {"name": name, "steps": None, "description": description}
            )
        return self

    def ocr(self) -> TabHandle:
        self._fresh = False
        self._force_ocr = True
        return self

    def ocrValue(self) -> str:
        self._fresh = False
        self._force_ocr = True
        out = self.flush(diff=True)
        ocr_lines = [
            line
            for line in out.splitlines()
            if line.startswith(("[ocr:", "@ocr", "# continuity_status=", "! errors:"))
        ]
        return "\n".join(ocr_lines) if ocr_lines else out

    def screenshot(
        self,
        path: str | dict[str, Any] | None = None,
        options: dict[str, Any] | bool | None = None,
        *,
        fullPage: bool = False,
        full_page: bool = False,
    ) -> TabHandle:
        self._fresh = False
        shot_path = ""
        fp = bool(fullPage or full_page)
        if isinstance(path, dict):
            shot_path = str(path.get("path") or path.get("file") or "")
            fp = bool(fp or path.get("fullPage") or path.get("full_page"))
        elif path is not None:
            shot_path = str(path)
        if isinstance(options, dict):
            if not shot_path and (options.get("path") or options.get("file")):
                shot_path = str(options.get("path") or options.get("file"))
            fp = bool(fp or options.get("fullPage") or options.get("full_page"))
        elif isinstance(options, bool):
            fp = bool(fp or options)
        step: dict[str, Any] = {"op": "screenshot"}
        if shot_path:
            step["path"] = shot_path
        if fp:
            step["fullPage"] = True
        self._pending_steps.append(step)
        return self

    def screenshotValue(
        self,
        path: str | dict[str, Any] | None = None,
        options: dict[str, Any] | bool | None = None,
        *,
        fullPage: bool = False,
        full_page: bool = False,
    ) -> str:
        self._fresh = False
        self._flush_pending_for_read()
        shot_path: str | None = None
        fp = bool(fullPage or full_page)
        if isinstance(path, dict):
            raw_p = path.get("path") or path.get("file")
            shot_path = str(raw_p) if raw_p else None
            fp = bool(fp or path.get("fullPage") or path.get("full_page"))
        elif path is not None and str(path).strip():
            shot_path = str(path)
        if isinstance(options, dict):
            if not shot_path and (options.get("path") or options.get("file")):
                shot_path = str(options.get("path") or options.get("file"))
            fp = bool(fp or options.get("fullPage") or options.get("full_page"))
        elif isinstance(options, bool):
            fp = bool(fp or options)
        return self.runtime.browser.screenshot_tab(
            path=shot_path,
            full_page=fp,
            agent=self.agent_id,
            session=self.tab_id,
            mode=self.mode,
            session_name=self.session_name,
            window=self.window,
            window_id=self.window_id,
            chrome_tab_id=self.chrome_tab_id,
            require_extension=self.require_extension,
        )

    def setViewport(
        self,
        width: int | float | dict[str, Any] | None = None,
        height: int | float | None = None,
        options: dict[str, Any] | None = None,
        *,
        scale: float = 1.0,
        deviceScaleFactor: float | None = None,
        mobile: bool | None = None,
        reset: bool = False,
    ) -> TabHandle:
        if self._uninitialized:
            self._ensure_initialized()
        self._fresh = False
        w = width
        h = height
        sc = float(deviceScaleFactor if deviceScaleFactor is not None else scale)
        mob = mobile
        do_reset = reset
        if isinstance(width, dict):
            do_reset = bool(do_reset or width.get("reset"))
            w = width.get("width")
            h = width.get("height")
            if width.get("scale") is not None or width.get("deviceScaleFactor") is not None:
                sc = float(width.get("scale") or width.get("deviceScaleFactor") or 1.0)
            if "mobile" in width:
                mob = bool(width["mobile"])
        if isinstance(options, dict):
            if options.get("scale") is not None or options.get("deviceScaleFactor") is not None:
                sc = float(options.get("scale") or options.get("deviceScaleFactor") or 1.0)
            if "mobile" in options:
                mob = bool(options["mobile"])
            if options.get("reset"):
                do_reset = True
        if do_reset or w is None or h is None:
            self._pending_steps.append({"op": "viewport", "reset": True})
            return self
        step: dict[str, Any] = {
            "op": "viewport",
            "width": int(round(float(w))),
            "height": int(round(float(h))),
            "scale": sc,
        }
        if mob is not None:
            step["mobile"] = bool(mob)
        self._pending_steps.append(step)
        return self

    viewport = setViewport
    set_viewport = setViewport

    def resetViewport(self) -> TabHandle:
        return self.setViewport(reset=True)

    reset_viewport = resetViewport

    def layoutAudit(
        self,
        widths: list[int] | tuple[int, ...] | dict[str, Any] | None = None,
        height: int = 812,
    ) -> dict[str, Any]:
        self._fresh = False
        self._flush_pending_for_read()
        if isinstance(widths, dict):
            h = int(widths.get("height") or height)
            w_raw = widths.get("widths")
            w_list = [int(x) for x in w_raw] if w_raw is not None else None
        else:
            h = int(height)
            w_list = [int(x) for x in widths] if widths is not None else None
        return self.runtime.browser.audit_tab_layout(self.tab_id, widths=w_list, height=h)

    layout_audit = layoutAudit

    def errors(self, clear: bool | dict[str, Any] = False) -> list[dict[str, Any]]:
        self._fresh = False
        self._flush_pending_for_read()
        do_clear = bool(clear.get("clear")) if isinstance(clear, dict) else bool(clear)
        return self.runtime.browser.get_tab_errors(self.tab_id, clear=do_clear)

    def clearErrors(self) -> TabHandle:
        self._fresh = False
        self._pending_steps.append({"op": "clearerrors"})
        return self

    clear_errors = clearErrors

    def fetch(self, url: str, opts: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Tier 3 in-page authenticated fetch inheriting Origin/Referer/CSRF/cookies without DOM clicks."""
        self._fresh = False
        self._flush_pending_for_read()
        spec = None if (opts is None and not kwargs) else _normalize_fetch_opts(opts, kwargs)
        return self.runtime.browser.tab_fetch(self.tab_id, str(url), spec, agent=self.agent_id)

    def startCapture(self, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        self._fresh = False
        self._flush_pending_for_read()
        return self.runtime.browser.start_network_capture(self.tab_id, opts)

    def stopCapture(self) -> dict[str, Any]:
        self._fresh = False
        self._flush_pending_for_read()
        return self.runtime.browser.stop_network_capture(self.tab_id)

    def getCapturedNetwork(self, clear: bool = False) -> dict[str, Any]:
        self._fresh = False
        self._flush_pending_for_read()
        return self.runtime.browser.get_captured_network(self.tab_id, clear=bool(clear))

    start_capture = startCapture
    stop_capture = stopCapture
    get_captured_network = getCapturedNetwork

    def prepareAutofill(
        self,
        options: dict[str, Any] | str | None = None,
        *,
        purpose: str | None = None,
        selector: str = "",
        targetOrigin: str | None = None,
        target_origin: str | None = None,
    ) -> Any:
        from .autofill_bridge import prepare_autofill_plan

        eff_purpose = purpose
        eff_sel = selector
        eff_origin = _autofill_target_origin(
            {"targetOrigin": targetOrigin, "target_origin": target_origin}, options,
        )
        if isinstance(options, str):
            if not eff_purpose:
                eff_purpose = options
        elif isinstance(options, dict):
            eff_purpose = eff_purpose or (str(options["purpose"]) if options.get("purpose") else None)
            eff_sel = eff_sel or str(options.get("selector") or "")
            if filters := _tab_filters(options):
                self._ensure_initialized()
                self.runtime._get_agent_session(self.agent_id).cua.getTab({"session": self.tab_id}, **filters)
        plan = prepare_autofill_plan(
            self,
            target_origin=eff_origin or self._requested_origin,
            purpose=eff_purpose,
            selector=eff_sel,
        )
        # Extraction verified the live document, including an explicitly
        # requested new origin after a link navigation.
        self._requested_origin = plan["target_origin"]
        self._autofill_origin = plan["target_origin"]
        self._autofill_document = plan["formDocument"]
        # A bare row cannot distinguish two documents with identical locators.
        # Never transfer such a locator to a later document on this handle.
        for item in plan["fields"]:
            uid = item["uid"]
            self._field_bindings.setdefault((uid, item["field_id"]), (plan["formDocument"], plan["formFields"][uid]))
        return plan

    prepare_autofill = prepareAutofill
    autofillPlan = prepareAutofill
    autofill_plan = prepareAutofill

    def extractFormMetadata(
        self,
        options: dict[str, Any] | str | None = None,
        *,
        purpose: str | None = None,
        selector: str = "",
        targetOrigin: str | None = None,
        target_origin: str | None = None,
    ) -> Any:
        from .autofill_bridge import JsonList

        plan = self.prepareAutofill(
            options,
            purpose=purpose,
            selector=selector,
            targetOrigin=targetOrigin,
            target_origin=target_origin,
        )
        return JsonList(plan["fields"])

    extract_form_metadata = extractFormMetadata

    def applyAutofill(
        self,
        rows_or_plan: Any,
        values: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        *,
        otpCode: str | dict[str, Any] | None = None,
        otp_code: str | dict[str, Any] | None = None,
        chromeTabId: int | None = None,
        otpUid: str | None = None,
        otp_uid: str | None = None,
        targetOrigin: str | None = None,
        target_origin: str | None = None,
    ) -> TabHandle:
        from .autofill_bridge import build_autofill_steps

        eff_otp = otpCode if otpCode is not None else otp_code
        eff_otp_uid = otpUid if otpUid is not None else otp_uid
        eff_submit_uids: list[str] | None = None
        origin = _autofill_target_origin(
            {"targetOrigin": targetOrigin, "target_origin": target_origin}, options,
        )
        if isinstance(options, dict):
            if eff_otp is None and (options.get("otpCode") is not None or options.get("otp_code") is not None):
                eff_otp = options.get("otpCode") if options.get("otpCode") is not None else options.get("otp_code")
            if eff_otp_uid is None and (options.get("otpUid") is not None or options.get("otp_uid") is not None):
                eff_otp_uid = str(options.get("otpUid") if options.get("otpUid") is not None else options.get("otp_uid"))
            if options.get("submitUids") or options.get("submit_uids"):
                eff_submit_uids = list(options.get("submitUids") or options.get("submit_uids") or [])
        plan = rows_or_plan if isinstance(rows_or_plan, dict) else {}
        if plan.get("formDocument") and plan.get("documentToken") != plan["formDocument"]:
            raise ValueError("Autofill document changed. Prepare the form again.")
        for source in (plan, options or {}, {"chromeTabId": chromeTabId}):
            for key in ("chromeTabId", "chrome_tab_id"):
                if source.get(key) is not None and source[key] != self.chromeTabId:
                    raise ValueError("Autofill tab mismatch")
        steps = build_autofill_steps(
            rows_or_plan,
            values,
            otp_code=eff_otp,
            otp_uid=eff_otp_uid,
            submit_uids=eff_submit_uids,
            target_origin=origin or self._autofill_origin,
            field_bindings=self._field_bindings,
        )
        if steps and steps[0]["op"] == "autofill":
            delivery = values or eff_otp
            target = plan.get("target_origin")
            tab = plan.get("chromeTabId")
            if not target or not tab or not plan.get("documentToken") or not plan.get("documentId"):
                raise ValueError("Use the live prepareAutofill plan for handle delivery")
            for source in (plan, options or {}, delivery, dict(targetOrigin=targetOrigin, chromeTabId=chromeTabId)):
                if any(source.get(k) not in (None, target) for k in ("targetOrigin", "target_origin")):
                    raise ValueError("Autofill origin mismatch")
                if any(source.get(k) not in (None, tab) for k in ("chromeTabId", "chrome_tab_id")):
                    raise ValueError("Autofill tab mismatch")
            if self._uninitialized:
                raise ValueError("Autofill tab mismatch")
            for step in steps:
                step["formField"] = plan["formFields"][step["uid"]]
            requested_fields = list(delivery.get("fields") or [])
            matched_fields = [s["field"] for s in steps]
            deferred_fields = [f for f in requested_fields if f not in matched_fields]
            self._flush_pending_for_read()
            self._fresh = False
            self._autofill_receipt = self.runtime.browser.autofill(
                self.tab_id,
                tab,
                target,
                plan["documentToken"],
                plan["documentId"],
                steps,
                delivery["handle"],
                deferred_fields=deferred_fields or None,
            )
            self._autofill_result = {"filled": matched_fields, "deferred": deferred_fields}
            return self
        if self._autofill_document and not (isinstance(rows_or_plan, dict) and rows_or_plan.get("formDocument")):
            for step in steps:
                if step.setdefault("formDocument", self._autofill_document) != self._autofill_document:
                    raise ValueError("Autofill document changed. Prepare the form again.")
        return self._queue_form_steps(steps) if steps else self

    def autofillLogin(
        self, handle: dict[str, Any] | str, targetOrigin: str, *, chromeTabId: int | None = None,
    ) -> TabHandle:
        """Fill a saved login on this live Chrome tab without submitting."""
        if isinstance(handle, str):
            handle = {"handle": handle, "fields": ["username", "password"]}
        if not handle.get("handle") or not set(handle.get("fields") or []) <= {"username", "password"}:
            raise ValueError("Expected a saved login handle")
        if not targetOrigin:
            raise ValueError("An exact origin is required for a saved login")
        expected = self.chromeTabId
        if expected is None or (chromeTabId is not None and chromeTabId != expected):
            raise ValueError("Autofill tab mismatch")
        sess = self.runtime.browser._tabs.get(self.tab_id)
        if not sess or not sess.is_extension or sess._raw_page.is_closed() or sess._raw_page.chrome_tab_id != expected:
            raise ValueError("Autofill tab closed or replaced")
        plan = self.prepareAutofill("login", targetOrigin=targetOrigin)
        if plan["credential_handoff"]["mode"] == "signup_or_change":
            raise ValueError("Refusing to use a saved login for a password change")
        return self.applyAutofill(plan, handle, targetOrigin=targetOrigin, chromeTabId=expected)

    autofill_login = autofillLogin
    apply_autofill = applyAutofill
    fillMatchedFields = applyAutofill
    fill_matched_fields = applyAutofill

    def upload(self, target: str, files: str | list[str]) -> TabHandle:
        return self._queue_form_steps([{"op": "upload", "uid": str(target), "files": files}])

    def keep(self, reason: str = "handoff") -> TabHandle:
        self._ensure_initialized()
        reason = str(reason or "handoff")
        self.runtime.browser.set_tab_keep(self.tab_id, keep=True, reason=reason, ephemeral=False)
        self.keep_flag = True
        self.keep_reason = reason
        self.ephemeral = False
        return self

    def unkeep(self, *, ephemeral: bool | None = None) -> TabHandle:
        self._ensure_initialized()
        self.runtime.browser.set_tab_keep(self.tab_id, keep=False, reason="", ephemeral=ephemeral)
        self.keep_flag = False
        self.keep_reason = ""
        if ephemeral is not None:
            self.ephemeral = bool(ephemeral)
        return self

    def mute(self) -> TabHandle:
        self._ensure_initialized()
        self.runtime.browser.set_tab_muted(self.tab_id, muted=True)
        self.allow_audio = False
        return self

    def unmute(self) -> TabHandle:
        self._ensure_initialized()
        self.runtime.browser.set_tab_muted(self.tab_id, muted=False)
        self.allow_audio = True
        return self

    def close(self, options: dict[str, Any] | bool | None = None, *, force: bool = False) -> str:
        self._check_bound_target()
        self._fresh = False
        self._pending_steps.clear()
        self._pending_macros.clear()
        eff_force = bool(force)
        if isinstance(options, dict):
            eff_force = bool(eff_force or options.get("force"))
        elif isinstance(options, bool):
            eff_force = bool(eff_force or options)
        sess = self.runtime._get_agent_session(self.agent_id)
        sess.cua.handles.pop(self.tab_id, None)
        return self.runtime.browser.close_tab(self.tab_id, force=eff_force)

    def diff(self) -> str:
        return self.flush(diff=True)

    def snapshot(
        self,
        full_table: bool | dict[str, Any] = False,
        query: str = "",
        *,
        full: bool = False,
        fullPage: bool = False,
        full_page: bool = False,
    ) -> str:
        ft = False
        fp = bool(fullPage or full_page)
        force_full = bool(full)
        q = query
        if isinstance(full_table, dict):
            ft = bool(full_table.get("fullTable") or full_table.get("full_table"))
            fp = bool(fp or full_table.get("fullPage") or full_table.get("full_page"))
            force_full = bool(
                force_full
                or full_table.get("full")
                or (full_table.get("diff") is False)
            )
            q = str(full_table.get("query") or query or "")
        else:
            ft = bool(full_table)
        if self._fresh and not self.has_pending() and not ft and not fp and not q and not force_full:
            self._fresh = False
            return self.initial_state
        use_smart_diff = bool(self.has_pending() and not force_full and not ft and not fp and not q)
        return self.flush(diff=use_smart_diff, full_table=ft, full_page=fp, query=q)

    def expect(self, conditions: dict[str, Any] | None = None, **fields: Any) -> TabHandle:
        self._pending_steps.append({"op": "expect", "expect": {**(conditions or {}), **fields}})
        return self

    def flush(
        self,
        diff: bool = True,
        full_table: bool = False,
        query: str = "",
        full_page: bool = False,
        *, observe: str | None = None, quiet: bool = False, abortOnModal: bool = True,
    ) -> str:
        self._fresh = False
        pending_obs, self._pending_observe = self._pending_observe, None
        eff_observe = "none" if quiet else (observe or pending_obs)
        receipt, self._autofill_receipt = self._autofill_receipt, ""
        if receipt and diff and not self.has_pending() and not (full_table or query or full_page):
            self._check_bound_target()
            return receipt
        was_uninit = self._uninitialized
        self._uninitialized = False
        payload: dict[str, Any] = {
            "agent": self.agent_id,
            "session": self.tab_id,
            "mode": self.mode,
            "sessionLabel": self.session_name,
            "diff": False if (was_uninit and not self._pending_steps and diff) else diff,
        }
        if was_uninit:
            if "url" in self._init_req:
                payload["url"] = self._init_req["url"]
            if self.reuse_existing:
                payload["reuseExisting"] = True
            if self.ephemeral:
                payload["ephemeral"] = True
            if self.keep_flag:
                payload["keep"] = True
                if self.keep_reason:
                    payload["keepReason"] = self.keep_reason
            if not self.recycle:
                payload["recycle"] = False
            if self.allow_audio is not None:
                payload["audio"] = bool(self.allow_audio)
        if self.profile:
            payload["profile"] = str(self.profile)
        if self.window:
            payload["window"] = self.window
        if self.window_id is not None:
            payload["windowId"] = self.window_id
        if self.chrome_tab_id is not None:
            payload["chromeTabId"] = self.chrome_tab_id
        if self.require_extension:
            payload["requireExtension"] = True
        if self._force_ocr:
            payload["ocr"] = True
            self._force_ocr = False
        if full_table:
            payload["fullTable"] = True
        if full_page:
            payload["fullPage"] = True
        if query:
            payload["query"] = query
        if self._pending_steps:
            payload["steps"] = list(self._pending_steps)
            self._pending_steps.clear()
        if self._guarded_next:
            payload["_guarded"] = True
            self._guarded_next = False
        _execution_options(payload, eff_observe, abortOnModal)
        out = self.runtime.browser.execute_batch(payload)
        if was_uninit:
            self._pin_chrome_id()
            self._initial_state = out
        if self._pending_macros:
            macros = list(self._pending_macros)
            self._pending_macros.clear()
            for m in macros:
                entry = self.runtime.browser.save_macro(
                    name=m["name"],
                    steps=m["steps"],
                    description=m["description"],
                    tab_id=self.tab_id,
                )
                out += f'\n# macro saved name="{entry["name"]}" domain="{entry["domain"]}" steps={len(entry["steps"])}'
        return out


class CuaNamespace:
    _AGENT_TAB_ID_RE = re.compile(r"^(?:[a-zA-Z0-9_.-]+:)?t\d+$")

    def __init__(self, runtime: FasterMacUseRuntime, agent_id: str = "default") -> None:
        self.runtime = runtime
        self.agent_id = agent_id
        self.handles: dict[str, Any] = {}
        self._tab_seq: int = 1

    @staticmethod
    def _looks_like_url_or_domain(val: str) -> bool:
        s = val.strip()
        if not s or " " in s or CuaNamespace._AGENT_TAB_ID_RE.fullmatch(s):
            return False
        if _HAS_SCHEME_RE.match(s) or s.startswith("//"):
            return True
        if s.lower().startswith(("localhost:", "localhost/", "127.0.0.1")):
            return True
        host_part = s.split("/", 1)[0].split("?", 1)[0]
        return "." in host_part and not host_part.startswith(".") and not host_part.endswith(".")

    @property
    def _session_scope(self) -> str | None:
        """This namespace's agent id when it belongs to an identified harness session (`devin1`, `devin1.audit`)."""
        client, _ = self.runtime.browser.clients.lookup(self.agent_id)
        return self.agent_id if client is not None else None

    def _shares_session(self, tab_id: str) -> bool:
        client, _ = self.runtime.browser.clients.lookup(self.agent_id)
        return self.runtime.browser.in_scope(tab_id, client.short_id if client is not None else None)

    def _bind_existing_session(self, sess: Any, chrome_tab_id: int | None = None) -> TabHandle:
        tid = str(sess.tab_id)
        want_mode = "extension" if sess.is_extension else "headless"
        chrome_tid = sess._raw_page.chrome_tab_id if sess.is_extension else None
        if chrome_tab_id is not None and chrome_tid != chrome_tab_id:
            raise ValueError(f"Session {tid} does not match chromeTabId={chrome_tab_id}")
        win_id = getattr(sess._raw_page, "window_id", None) if sess.is_extension else None
        profile = sess._raw_page.profile_id if sess.is_extension else None
        existing = self.handles.get(tid)
        # tabReplaced updates the page in place. Leave old references and queued
        # form work pinned to the original tab, even when the session survives.
        if (
            isinstance(existing, TabHandle)
            and self.runtime.browser._tabs.get(tid) is sess
            and self.runtime.browser._is_session_alive(sess)
            and (existing.mode == want_mode or (existing.mode == "chrome" and sess.is_extension))
            and existing.chrome_tab_id == chrome_tid
            and existing.window_id in (None, win_id)
            and existing.profile in (None, profile)
        ):
            return existing
        h = TabHandle(
            self.runtime,
            tab_id=tid,
            url=None,
            mode=want_mode,
            session_name=str(sess.group_name or self.runtime.browser.group_title(self.agent_id)),
            agent_id=self.agent_id,
            window_id=int(win_id) if win_id is not None else None,
            chrome_tab_id=int(chrome_tid) if chrome_tid is not None else None,
            profile=profile,
            reuse_existing=True,
            require_extension=bool(sess.is_extension),
        )
        h._requested_origin = normalize_target_origin(sess.last_url)
        self.handles[tid] = h
        return h

    def _current_handle(self, handle: TabHandle) -> TabHandle:
        sess = self.runtime.browser._tabs[handle.tab_id]
        return self._bind_existing_session(sess) if sess.is_extension else handle

    def _lookup_handle_by_id(self, raw_id: str) -> TabHandle | None:
        key = str(raw_id or "").strip()
        if not key:
            return None
        candidates: list[str] = [key]
        if ":" not in key and self.agent_id != "default":
            candidates.append(f"{self.agent_id}:{key}")
        elif ":" in key:
            bare = key.split(":", 1)[1]
            if bare and bare not in candidates:
                candidates.append(bare)

        # 1. Exact/normalized match in current agent handles
        for cand in candidates:
            h = self.handles.get(cand)
            if isinstance(h, TabHandle):
                b_sess = self.runtime.browser._tabs.get(h.tab_id)
                if b_sess is not None and self.runtime.browser._is_session_alive(b_sess):
                    return self._current_handle(h)

        # 2. Cross-agent lookup in BrowserEngine._tabs (e.g. default agent inspecting `audit:t1`)
        for cand in candidates:
            # Only match bare `t1` fallback inside BrowserEngine._tabs if exact `key` wasn't agent-qualified
            if cand != key and ":" in key:
                continue
            b_sess = self.runtime.browser._tabs.get(cand)
            if b_sess is not None and self.runtime.browser._is_session_alive(b_sess):
                return self._bind_existing_session(b_sess)

        # 3. Cross-agent handles dict check
        for other_agent in list(self.runtime._agents.values()):
            if other_agent.cua is self:
                continue
            h_other = other_agent.cua.handles.get(key)
            if isinstance(h_other, TabHandle):
                b_sess = self.runtime.browser._tabs.get(h_other.tab_id)
                if b_sess is not None and self.runtime.browser._is_session_alive(b_sess):
                    return self._bind_existing_session(b_sess)
        return None

    def createBrowserTab(
        self,
        browser_id: str | dict[str, Any] | None = None,
        url: str = "about:blank",
        options: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> TabHandle:
        if isinstance(browser_id, dict):
            first = browser_id
        elif browser_id and (
            browser_id.startswith(("http://", "https://", "file://", "about:"))
            or (url == "about:blank" and self._looks_like_url_or_domain(browser_id)
                and browser_id not in ("chrome", "headless", "extension"))
        ):
            first = {"url": browser_id}
        else:
            first = {"mode": browser_id}
        opts = _tab_options(first, {"url": url} if url != "about:blank" else {}, options or {}, kwargs)
        actual_url = str(opts.get("url") or "about:blank")
        mode = opts.get("mode") or "chrome"
        if mode not in ("extension", "chrome"):
            mode = "headless"
        session_name = str(opts.get("sessionLabel") or self.runtime.browser.group_title(self.agent_id))
        explicit_tid = opts.get("session")
        chrome_tid = int(opts["chromeTabId"]) if "chromeTabId" in opts else None
        if chrome_tid is not None and explicit_tid and str(explicit_tid).isdigit() and int(explicit_tid) != chrome_tid:
            raise ValueError("Conflicting tab chromeTabId")
        reuse_existing = bool(opts.get("reuseExisting"))
        win_filter = str(opts["window"]) if opts.get("window") else None
        win_id = int(opts["windowId"]) if "windowId" in opts else None
        profile_opt = str(opts["profile"]).strip() if opts.get("profile") else None
        if reuse_existing and not explicit_tid:
            browser = self.runtime.browser
            requested_origin = normalize_target_origin(_normalize_nav_url(actual_url))
            for b_tid, b_s in reversed(list(browser._tabs.items())):
                if not self._shares_session(b_tid):
                    continue
                if b_s.is_extension and mode == "headless":
                    continue
                if not b_s.is_extension and mode == "extension":
                    continue
                if not browser._is_session_alive(b_s):
                    continue
                if not browser._matches_chrome_filters(b_s, profile_opt, win_id):
                    continue
                if win_filter and win_filter.lower() not in f"{b_s.last_url} {b_s.last_title}".lower():
                    continue
                live_ctid = getattr(b_s._raw_page, "chrome_tab_id", None) if b_s.is_extension else None
                if chrome_tid is not None:
                    if live_ctid != chrome_tid:
                        continue
                    browser._check_chrome_target(b_s, chrome_tid, reuse_url=actual_url)
                elif not _url_matches_target(b_s.last_url, actual_url):
                    continue
                handle = self._bind_existing_session(b_s, chrome_tid)
                if requested_origin:
                    handle._requested_origin = requested_origin
                return handle
        prefix = "" if self.agent_id == "default" else f"{self.agent_id}:"
        if explicit_tid:
            tab_id = str(explicit_tid)
        else:
            while f"{prefix}t{self._tab_seq}" in self.handles or f"{prefix}t{self._tab_seq}" in self.runtime.browser._tabs:
                self._tab_seq += 1
            tab_id = f"{prefix}t{self._tab_seq}"
            self._tab_seq += 1
        require_ext = mode == "extension"
        # When chromeTabId is explicitly supplied without a URL, preserve its live URL (url=None)
        eff_init_url: str | None = actual_url
        if chrome_tid is not None and (not actual_url or actual_url == "about:blank") and "url" not in opts:
            eff_init_url = None
        sess_obj = self.runtime._agents.get(self.agent_id)
        defer_init = bool(sess_obj is not None and getattr(sess_obj, "defer_handle_init", False))
        handoff_opt = bool(opts.get("handoff"))
        keep_opt = bool(opts.get("keep")) or handoff_opt
        keep_reason_opt = str(opts.get("keepReason") or ("handoff" if handoff_opt else ""))
        ephemeral_opt = bool(opts.get("ephemeral"))
        recycle_raw = opts.get("recycle")
        recycle_opt = True if recycle_raw is None else bool(recycle_raw)
        h = TabHandle(
            self.runtime,
            tab_id=tab_id,
            url=eff_init_url,
            mode=mode,
            session_name=session_name,
            agent_id=self.agent_id,
            window=win_filter,
            window_id=win_id if mode != "headless" else None,
            chrome_tab_id=chrome_tid,
            reuse_existing=reuse_existing,
            require_extension=require_ext,
            ephemeral=ephemeral_opt,
            keep=keep_opt,
            keep_reason=keep_reason_opt,
            recycle=recycle_opt,
            allow_audio=opts.get("audio"),
            profile=profile_opt,
            defer_init=defer_init,
        )
        self.handles[tab_id] = h
        return h

    def _materialize_deferred_handles(self, exclude: Any = None) -> None:
        for h in list(self.handles.values()):
            if h is exclude:
                continue
            if isinstance(h, (TabHandle, AppHandle)) and getattr(h, "_uninitialized", False):
                h._ensure_initialized()

    def listTabs(self, query: str | dict[str, Any] = "", **kwargs: Any) -> str:
        self._materialize_deferred_handles()
        opts: dict[str, Any] = {}
        q_str = ""
        if isinstance(query, dict):
            opts.update(query)
            q_str = str(opts.get("query") or opts.get("url") or "")
        elif query is not None:
            q_str = str(query)
        if kwargs:
            opts.update(kwargs)
            if not q_str and (opts.get("query") or opts.get("url")):
                q_str = str(opts.get("query") or opts.get("url") or "")
        raw_win_id = opts.get("windowId")
        return _TabListStr(
            self.runtime.browser.list_tabs(
                query=q_str,
                window=str(opts["window"]) if opts.get("window") else None,
                window_id=int(raw_win_id) if raw_win_id is not None else None,
                session_name=opts.get("sessionLabel"),
                profile=str(opts["profile"]).strip() if opts.get("profile") else None,
                include_internal=bool(opts.get("includeInternal") or opts.get("include_internal")),
                mode=str(opts.get("mode") or "chrome"),
                stale=bool(opts.get("stale") or opts.get("lifecycle")),
            )
        )

    list_tabs = listTabs

    def cleanupTabs(self, options: dict[str, Any] | bool | None = None, **kwargs: Any) -> str:
        opts: dict[str, Any] = {}
        if isinstance(options, dict):
            opts.update(options)
        if kwargs:
            opts.update(kwargs)
        res = self.runtime.run_maintenance_sweep(
            prune_clients=False,
            keep_chrome_ids={int(tid) for tid in opts.get("keepTabIds") or []},
            dry_run=bool(opts.get("dryRun") or opts.get("dry_run")),
            force_safe_reap=bool(opts.get("forceSafeReap") or opts.get("force_safe_reap")),
            mode=str(opts["mode"]) if opts.get("mode") else None,
        )
        if str(opts.get("format") or "").lower() == "json":
            return json.dumps(res, ensure_ascii=False)
        return self.runtime.browser.format_sweep_report(res)

    cleanup_tabs = cleanupTabs
    sweepTabs = cleanupTabs
    sweep_tabs = cleanupTabs

    def closedTabs(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.runtime.browser.list_closed_tabs(limit=limit)

    closed_tabs = closedTabs

    def reopenClosedTab(self, index: int = 0, *, active: bool = True) -> dict[str, Any]:
        return self.runtime.browser.reopen_last_closed_tab(index=index, active=active)

    reopen_closed_tab = reopenClosedTab

    def listExtensions(self, query: str | dict[str, Any] = "", **kwargs: Any) -> str:
        opts: dict[str, Any] = {}
        q_str = ""
        if isinstance(query, dict):
            opts.update(query)
            q_str = str(opts.get("query") or opts.get("name") or "")
        elif query is not None:
            q_str = str(query)
        if kwargs:
            opts.update(kwargs)
            if not q_str and (opts.get("query") or opts.get("name")):
                q_str = str(opts.get("query") or opts.get("name") or "")
        payload: dict[str, Any] = {"query": q_str}
        if isinstance(opts.get("enabled"), bool):
            payload["enabled"] = opts["enabled"]
        ext_type = opts.get("type") or opts.get("ext_type") or opts.get("extType")
        if ext_type:
            payload["type"] = str(ext_type)
        raw_wid = opts.get("windowId") if opts.get("windowId") is not None else opts.get("window_id")
        if raw_wid is not None:
            payload["windowId"] = int(raw_wid)
        if opts.get("format"):
            payload["format"] = str(opts["format"])
        return _TabListStr(self.runtime.browser.execute_batch({"listExtensions": payload}))

    list_extensions = listExtensions

    def setExtensionEnabled(
        self,
        id_or_name: str | dict[str, Any] = "",
        enabled: bool | None = None,
        **kwargs: Any,
    ) -> str:
        opts: dict[str, Any] = {}
        target = ""
        if isinstance(id_or_name, dict):
            opts.update(id_or_name)
        elif id_or_name is not None:
            target = str(id_or_name)
        if kwargs:
            opts.update(kwargs)
        if not target:
            target = str(
                opts.get("id")
                or opts.get("extensionId")
                or opts.get("idOrName")
                or opts.get("id_or_name")
                or opts.get("name")
                or opts.get("extension")
                or ""
            )
        eff_enabled = opts["enabled"] if "enabled" in opts else enabled
        payload: dict[str, Any] = {"id": target, "enabled": eff_enabled}
        raw_wid = opts.get("windowId") if opts.get("windowId") is not None else opts.get("window_id")
        if raw_wid is not None:
            payload["windowId"] = int(raw_wid)
        if opts.get("format"):
            payload["format"] = str(opts["format"])
        return self.runtime.browser.execute_batch({"setExtensionEnabled": payload})

    set_extension_enabled = setExtensionEnabled

    def installExtension(
        self,
        path: str | dict[str, Any],
        opts: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> str:
        payload: dict[str, Any] = dict(opts) if isinstance(opts, dict) else {}
        payload.update(kwargs)
        if isinstance(path, dict):
            payload = {**path, **payload}
        else:
            payload["path"] = str(path or "")
        return self.runtime.browser.execute_batch({"installExtension": payload})

    install_extension = installExtension

    def triggerExtensionAction(
        self,
        id_or_name: str | dict[str, Any],
        tab_or_opts: Any = None,
        **kwargs: Any,
    ) -> str:
        payload: dict[str, Any] = {}
        if isinstance(id_or_name, dict):
            payload.update(id_or_name)
        else:
            payload["id"] = str(id_or_name or "")
        if isinstance(tab_or_opts, dict):
            payload.update(tab_or_opts)
        elif isinstance(tab_or_opts, TabHandle):
            tab_or_opts._check_bound_target()
            chrome_id = tab_or_opts.chromeTabId
            if chrome_id is not None:
                payload.setdefault("chromeTabId", chrome_id)
            try:
                cur_url = tab_or_opts.url()
                if cur_url:
                    payload.setdefault("url", str(cur_url))
            except (OSError, RuntimeError, TimeoutError, ValueError):
                cur_url = ""
        elif isinstance(tab_or_opts, int) and not isinstance(tab_or_opts, bool):
            payload.setdefault("chromeTabId", int(tab_or_opts))
        elif isinstance(tab_or_opts, str) and tab_or_opts.strip():
            payload.setdefault("url" if "://" in tab_or_opts else "targetId", tab_or_opts.strip())
        payload.update(kwargs)
        return self.runtime.browser.execute_batch({"triggerExtensionAction": payload})

    trigger_extension_action = triggerExtensionAction

    def getTab(self, criteria: dict[str, Any] | str | int | None = None, **kwargs: Any) -> TabHandle:
        self._materialize_deferred_handles()
        if isinstance(criteria, str) and re.match(r"^https?://", criteria.strip(), re.I):
            criteria = {"url": criteria.strip()}
        # Direct Chrome integer tabId (`cua.getTab(501)`)
        if isinstance(criteria, int) and not isinstance(criteria, bool) and not kwargs:
            sess = self.runtime.browser.attach_existing_tab(
                chrome_tab_id=int(criteria),
                group_color=self.runtime.browser._get_agent_color(self.agent_id),
                scope=self._session_scope,
            )
            if sess is not None:
                return self._bind_existing_session(sess, criteria)
            raise RuntimeError(
                f"Chrome tab {int(criteria)} not found; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
            )

        if kwargs:
            merged: dict[str, Any] = {}
            if isinstance(criteria, dict):
                merged.update(criteria)
            elif isinstance(criteria, int) and not isinstance(criteria, bool):
                merged["chromeTabId"] = int(criteria)
            elif isinstance(criteria, str) and criteria:
                if criteria.strip().isdigit():
                    merged["chromeTabId"] = int(criteria)
                elif self._AGENT_TAB_ID_RE.fullmatch(criteria) or self._lookup_handle_by_id(criteria) is not None:
                    merged["session"] = criteria
                elif self._looks_like_url_or_domain(criteria):
                    merged["url"] = criteria
                else:
                    merged["window"] = criteria
            criteria = _tab_options(merged, kwargs)

        if isinstance(criteria, str) and criteria:
            stripped = criteria.strip()
            if stripped.isdigit():
                sess = self.runtime.browser.attach_existing_tab(
                    chrome_tab_id=int(stripped),
                    group_color=self.runtime.browser._get_agent_color(self.agent_id),
                    scope=self._session_scope,
                )
                if sess is not None:
                    return self._bind_existing_session(sess, int(stripped))
                found_num_h = self._lookup_handle_by_id(stripped)
                if found_num_h is not None:
                    return found_num_h
                raise RuntimeError(
                    f"Chrome tab {int(stripped)} not found; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
                )
            found_h = self._lookup_handle_by_id(stripped)
            if found_h is not None:
                return found_h
            # Never spawn an `about:blank` tab with window="<agent>:t1" when a handle ID doesn't exist
            if self._AGENT_TAB_ID_RE.fullmatch(stripped):
                raise RuntimeError(
                    f"Tab handle '{stripped}' not found; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
                )
            needle = stripped.lower()
            ext_connected = self.runtime.browser.extension_connected
            live_candidates: list[TabHandle] = []
            for h in reversed(list(self.handles.values())):
                if isinstance(h, TabHandle):
                    b_s = self.runtime.browser._tabs.get(h.tab_id)
                    if b_s is not None and self.runtime.browser._is_session_alive(b_s):
                        if needle in h._live_url().lower() or needle in h._live_title().lower():
                            live_candidates.append(h)
            if live_candidates:
                if ext_connected:
                    for h in live_candidates:
                        b_s = self.runtime.browser._tabs.get(h.tab_id)
                        if b_s is not None and b_s.is_extension:
                            return self._current_handle(h)
                return self._current_handle(live_candidates[0])

            # Check other agent sessions' live tabs before attaching via MV3 bridge
            for b_tid, b_s in reversed(list(self.runtime.browser._tabs.items())):
                if self._shares_session(b_tid) and self.runtime.browser._is_session_alive(b_s):
                    if needle in (b_s.last_url or "").lower() or needle in (b_s.last_title or "").lower():
                        if not ext_connected or b_s.is_extension:
                            return self._bind_existing_session(b_s)

            # Attach-only to matching live Chrome tab via MV3 bridge without navigating or spawning a new tab
            is_url_or_domain = self._looks_like_url_or_domain(stripped)
            attached = self.runtime.browser.attach_existing_tab(
                url_pattern=stripped if is_url_or_domain else None,
                window=None if is_url_or_domain else stripped,
                group_color=self.runtime.browser._get_agent_color(self.agent_id),
                scope=self._session_scope,
            )
            if attached is not None:
                return self._bind_existing_session(attached)

            raise RuntimeError(
                f"No matching tab found for '{stripped}'; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
            )

        if isinstance(criteria, dict):
            criteria = _tab_options(criteria)
            want_url = criteria.get("url")
            tid = str(criteria["session"]).strip() if "session" in criteria else None
            raw_ctid = criteria.get("chromeTabId")
            if raw_ctid is None and tid and tid.isdigit():
                raw_ctid = int(tid)
                if criteria.get("mode") == "headless":
                    raise ValueError("A headless tab cannot satisfy a Chrome tab ID")
            origin = None
            if want_url and (tid is not None or raw_ctid is not None or "://" in str(want_url)):
                url = _normalize_nav_url(want_url)
                origin = normalize_target_origin(url)
                if not origin and re.match(r"^https?://", url, re.I):
                    raise ValueError("Invalid requested tab origin")

            want_mode = criteria.get("mode")
            want_session = criteria.get("sessionLabel")

            def selected(handle: TabHandle, live_url: str | None = None) -> TabHandle:
                if want_mode in ("headless", "extension") and raw_ctid is None:
                    sess = self.runtime.browser._tabs[handle.tab_id]
                    if sess.is_extension != (want_mode == "extension"):
                        raise ValueError("Requested tab has a different mode")
                if want_session and handle.session_name != str(want_session):
                    raise ValueError("Requested tab has a different session label")
                if origin:
                    live = live_url or handle._live_url()
                    if normalize_target_origin(live) != origin:
                        raise ValueError("Requested tab has a different origin")
                    if "://" in str(want_url) and not _url_matches_target(live, str(want_url)):
                        raise ValueError("Requested tab has a different URL path")
                    handle._requested_origin = origin
                return handle

            profile = criteria.get("profile")
            raw_win_id = criteria.get("windowId")
            win_id = int(raw_win_id) if raw_win_id is not None else None
            if raw_ctid is not None:
                sess = self.runtime.browser.attach_existing_tab(
                    chrome_tab_id=int(raw_ctid),
                    profile=profile,
                    window_id=win_id,
                    group_color=self.runtime.browser._get_agent_color(self.agent_id),
                    scope=self._session_scope,
                )
                if sess is not None:
                    self.runtime.browser._check_chrome_target(sess, int(raw_ctid), profile, win_id)
                    if tid is not None and tid not in (str(raw_ctid), sess.tab_id, sess.tab_id.removeprefix(f"{self.agent_id}:")):
                        raise ValueError(f"Conflicting session for chromeTabId={raw_ctid}")
                    return selected(self._bind_existing_session(sess, int(raw_ctid)))
                raise RuntimeError(
                    f"Chrome tab {int(raw_ctid)} not found; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
                )

            if tid is not None:
                found_h = self._lookup_handle_by_id(tid)
                if found_h is None:
                    raise RuntimeError(
                        f"Tab handle '{tid}' not found; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
                    )
                sess = self.runtime.browser._tabs[found_h.tab_id]
                self.runtime.browser._check_chrome_target(sess, None, profile, win_id)
                return selected(found_h)

            if _TAB_FILTERS.intersection(criteria):
                want_win = criteria.get("window")

                def matches_url(live_url: str) -> bool:
                    if not want_url or want_url == "about:blank":
                        return True
                    if "://" in str(want_url):
                        return _url_matches_target(live_url, str(want_url))
                    return str(want_url).lower().rstrip("/") in live_url.lower()

                matched_handles: list[TabHandle] = []
                for h in reversed(list(self.handles.values())):
                    if not isinstance(h, TabHandle):
                        continue
                    b_s = self.runtime.browser._tabs.get(h.tab_id)
                    if b_s is None or not self.runtime.browser._is_session_alive(b_s):
                        continue
                    if want_session and h.session_name != str(want_session):
                        continue
                    if want_mode == "headless" and b_s.is_extension:
                        continue
                    if want_mode == "extension" and not b_s.is_extension:
                        continue
                    if not self.runtime.browser._matches_chrome_filters(b_s, profile, win_id):
                        continue
                    h_url = h._live_url()
                    if not matches_url(h_url):
                        continue
                    if want_win:
                        wl = str(want_win).lower()
                        if (
                            wl not in h_url.lower()
                            and wl not in h._live_title().lower()
                            and not (h.window and wl == h.window.lower())
                        ):
                            continue
                    matched_handles.append(h)

                if matched_handles and want_mode is None and self.runtime.browser.extension_connected:
                    matched_handles.sort(
                        key=lambda item: (
                            0
                            if (
                                self.runtime.browser._tabs.get(item.tab_id) is not None
                                and self.runtime.browser._tabs[item.tab_id].is_extension
                            )
                            else 1
                        )
                    )

                for h in matched_handles:
                    u_val = h._live_url()
                    if u_val and u_val != "about:blank":
                        return selected(self._current_handle(h), u_val)
                if matched_handles and not want_url and not want_win:
                    return self._current_handle(matched_handles[0])

                # Also check live sessions in the same agent scope (e.g. opened via declarative execute())
                for b_tid, b_s in reversed(list(self.runtime.browser._tabs.items())):
                    if not (self._shares_session(b_tid) and self.runtime.browser._is_session_alive(b_s)):
                        continue
                    if want_session and str(getattr(b_s, "group_name", "") or "") != str(want_session):
                        continue
                    if want_mode == "headless" and b_s.is_extension:
                        continue
                    if want_mode == "extension" and not b_s.is_extension:
                        continue
                    if not self.runtime.browser._matches_chrome_filters(b_s, profile, win_id):
                        continue
                    b_url = str(getattr(b_s, "last_url", "") or getattr(b_s._raw_page, "url", "") or "")
                    b_title = str(getattr(b_s, "last_title", "") or "")
                    if not matches_url(b_url):
                        continue
                    if want_win:
                        wl = str(want_win).lower()
                        if wl not in b_url.lower() and wl not in b_title.lower():
                            continue
                    return selected(self._bind_existing_session(b_s))

                # Attach-only via MV3 bridge; never silently spawn a new tab on miss
                if want_mode != "headless":
                    attached = self.runtime.browser.attach_existing_tab(
                        url_pattern=str(want_url) if want_url and str(want_url) != "about:blank" else None,
                        window=str(want_win) if want_win else None,
                        window_id=win_id,
                        profile=profile,
                        session_name=str(want_session) if want_session else None,
                        group_color=self.runtime.browser._get_agent_color(self.agent_id),
                        scope=self._session_scope,
                    )
                    if attached is not None and matches_url(attached.last_url):
                        return selected(self._bind_existing_session(attached))

                raise RuntimeError(
                    f"No matching tab found for {criteria!r}; call cua.listTabs() to see active tabs or cua.createBrowserTab(...) to open a new tab"
                )

        for h in reversed(list(self.handles.values())):
            if isinstance(h, TabHandle):
                b_s = self.runtime.browser._tabs.get(h.tab_id)
                if b_s is not None and self.runtime.browser._is_session_alive(b_s):
                    u_val = h._live_url()
                    if u_val and u_val != "about:blank":
                        return self._current_handle(h)
        for h in reversed(list(self.handles.values())):
            if isinstance(h, TabHandle):
                b_s = self.runtime.browser._tabs.get(h.tab_id)
                if b_s is not None and self.runtime.browser._is_session_alive(b_s):
                    return self._current_handle(h)
        for b_tid, b_s in reversed(list(self.runtime.browser._tabs.items())):
            if self._shares_session(b_tid) and self.runtime.browser._is_session_alive(b_s):
                b_url = str(getattr(b_s, "last_url", "") or getattr(b_s._raw_page, "url", "") or "")
                if b_url and b_url != "about:blank":
                    return self._bind_existing_session(b_s)
        for b_tid, b_s in reversed(list(self.runtime.browser._tabs.items())):
            if self._shares_session(b_tid) and self.runtime.browser._is_session_alive(b_s):
                return self._bind_existing_session(b_s)
        if self.runtime.browser.extension_connected:
            attached = self.runtime.browser.attach_existing_tab(
                group_color=self.runtime.browser._get_agent_color(self.agent_id),
                scope=self._session_scope,
            )
            if attached is not None:
                return self._bind_existing_session(attached)
        raise RuntimeError(
            "No active tab found to attach; call cua.listTabs() to see open tabs or cua.createBrowserTab(...) to open a new tab"
        )

    def getBridgeStatus(self) -> str:
        return self.runtime.browser.execute_batch({"bridgeStatus": True})

    def reloadExtension(
        self,
        id_or_name: str | dict[str, Any] | None = None,
        opts: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> str:
        if id_or_name is None and not opts and not kwargs:
            return self.runtime.browser.execute_batch({"reloadExtension": True})
        payload: dict[str, Any] = dict(opts) if isinstance(opts, dict) else {}
        payload.update(kwargs)
        if isinstance(id_or_name, dict):
            payload = {**id_or_name, **payload}
        elif id_or_name is not None:
            payload.setdefault("id", str(id_or_name))
        return self.runtime.browser.execute_batch({"reloadExtension": payload})

    reload_extension = reloadExtension

    def getPerfReport(self, options: dict[str, Any] | int | None = None) -> str:
        from fmu.telemetry import build_perf_report, clear_perf_logs, get_log_dir

        if isinstance(options, int):
            return build_perf_report(days=options)
        if isinstance(options, dict):
            if options.get("clear"):
                removed = clear_perf_logs()
                return f'# fmu-perf cleared={removed} logs="{get_log_dir()}"'
            days = int(options.get("days", 7))
            fmt = str(options.get("format", "markdown"))
            return build_perf_report(days=days, fmt=fmt)
        return build_perf_report()

    def clearPerfLogs(self) -> str:
        from fmu.telemetry import clear_perf_logs, get_log_dir

        removed = clear_perf_logs()
        return f'# fmu-perf cleared={removed} logs="{get_log_dir()}"'

    def guide(
        self,
        target: TabHandle | AppHandle,
        steps: list[dict[str, Any]],
        *,
        ttlMs: int = 8000,
        includeInCapture: bool = False,
    ) -> str:
        """Show numbered targets with optional captions and leave the user in control.

        Captions duplicating the target's visible label collapse to the compact number badge;
        distinct instructions and unlabeled/icon-only targets keep their caption text.
        """
        return target.dryRun(steps, ttlMs=ttlMs, includeInCapture=includeInCapture)

    def getApp(
        self,
        identifier: str,
        window: str | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> AppHandle:
        win_str: str | None = None
        if isinstance(window, dict):
            w_val = window.get("window")
            win_str = str(w_val) if w_val else None
        elif window is not None:
            win_str = str(window)
        if kwargs.get("window"):
            win_str = str(kwargs["window"])
        options = {**window, **kwargs} if isinstance(window, dict) else kwargs
        cross_space = options.get("allowCrossSpace") is True
        key = f"app:{identifier}:{win_str or ''}" + (":crossSpace" if cross_space else "")
        sess_obj = self.runtime._agents.get(self.agent_id)
        defer_init = bool(sess_obj is not None and getattr(sess_obj, "defer_handle_init", False))
        if key not in self.handles:
            self.handles[key] = AppHandle(
                self.runtime,
                identifier,
                window=win_str,
                agent_id=self.agent_id,
                defer_init=defer_init,
                allowCrossSpace=cross_space,
            )
        else:
            h: AppHandle = self.handles[key]
            h._prefer_diff = not options.get("full", False) and options.get("diff") is not False
            h._uninitialized = True
            h._fresh = True
            if not defer_init:
                h._ensure_initialized()
        return self.handles[key]

    def saveMacro(
        self,
        name: str,
        steps: list[dict[str, Any]] | None = None,
        domain: str | None = None,
        description: str = "",
    ) -> str:
        entry = self.runtime.browser.save_macro(
            name=name, steps=steps, domain=domain, description=description
        )
        return f'# macro saved name="{entry["name"]}" domain="{entry["domain"]}" steps={len(entry["steps"])}'

    def listMacros(self, domain: str | None = None) -> str:
        items = self.runtime.browser.list_macros(domain=domain)
        lines = [f"# macros count={len(items)}"]
        for m in items:
            lines.append(
                f'@macro name="{m.get("name")}" domain="{m.get("domain")}" steps={len(m.get("steps") or m.get("guardedSteps") or [])}'
            )
        return "\n".join(lines)

    def deleteMacro(self, name: str, domain: str | None = None) -> str:
        ok = self.runtime.browser.delete_macro(name=name, domain=domain)
        return f'# macro deleted name="{name}" ok={str(ok).lower()}'

    def fetch(self, url: str, opts: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        """Tier 2 zero-tab authenticated fetch via Chrome's MV3 service worker (0 tabs, full cookies/TLS)."""
        spec = _normalize_fetch_opts(opts, kwargs)
        if spec.get("tier") == "http":
            from fmu.headlessify import execute_http_tier1

            return execute_http_tier1(
                str(url),
                method=str(spec.get("method") or "GET"),
                headers=spec.get("headers") if isinstance(spec.get("headers"), dict) else None,
                body=spec.get("body"),
            )
        return self.runtime.browser.bg_fetch(str(url), spec)

    def listSites(self) -> list[dict[str, Any]]:
        from fmu.headlessify import list_adapters

        out: list[dict[str, Any]] = []
        for a in list_adapters():
            acts = a.get("actions") or {}
            out.append(
                {
                    "site": a.get("site"),
                    "domain": a.get("domain"),
                    "auto_learned": bool(a.get("auto_learned")),
                    "actions": sorted(acts.keys()),
                }
            )
        return out

    def runSite(
        self,
        site: str,
        action: str = "auto",
        args: dict[str, Any] | None = None,
        opts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from fmu.headlessify import run_site_action

        o = dict(opts or {})
        raw_flag = bool(o.get("raw"))
        raw_mc = o.get("maxChars") if "maxChars" in o else o.get("max_chars")
        if raw_mc is None:
            eff_max_chars = 0 if raw_flag else 16000
        else:
            mc_int = int(raw_mc)
            eff_max_chars = 0 if mc_int <= 0 else max(1024, mc_int)
        return run_site_action(
            site,
            action,
            args or {},
            pages=max(1, int(o.get("pages") or 1)),
            max_chars=eff_max_chars,
            auto_heal=bool(o.get("autoHeal") or o.get("auto_heal")),
            confirm_write=bool(o.get("confirmWrite") or o.get("confirm_write")),
            raw=raw_flag,
            adapter_path=o.get("adapterPath") or o.get("adapter_path"),
            max_age_ms=int(o.get("maxAgeMs") or o.get("max_age_ms") or 0),
            changes_only=bool(o.get("changesOnly") or o.get("changes_only")),
            watch_id=str(o.get("watchId") or o.get("watch_id") or ""),
            bg_fetch_fn=self.runtime.browser.bg_fetch,
            tab_fetch_fn=self.runtime._lazy_site_tab_fetch,
        )

    def runSiteBatch(
        self,
        calls: list[dict[str, Any]] | None = None,
        opts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from fmu.headlessify import run_site_batch, run_site_each

        o = dict(opts or {})
        conc = max(1, min(6, int(o.get("concurrency") or 4)))
        raw_mc = o.get("maxChars") if "maxChars" in o else o.get("max_chars")
        eff_max_chars = 16000 if raw_mc is None else (0 if int(raw_mc) <= 0 else max(1024, int(raw_mc)))
        if o.get("each"):
            return run_site_each(
                str(o.get("site") or ""),
                str(o.get("action") or ""),
                str(o["each"]),
                list(o.get("values") or []),
                base_args=o.get("args") if isinstance(o.get("args"), dict) else None,
                concurrency=conc,
                bg_fetch_fn=self.runtime.browser.bg_fetch,
                bg_fetch_batch_fn=self.runtime.browser.bg_fetch_batch,
                tab_fetch_fn=self.runtime._lazy_site_tab_fetch,
                max_chars=eff_max_chars,
            )
        return run_site_batch(
            list(calls or o.get("calls") or []),
            concurrency=conc,
            bg_fetch_fn=self.runtime.browser.bg_fetch,
            bg_fetch_batch_fn=self.runtime.browser.bg_fetch_batch,
            tab_fetch_fn=self.runtime._lazy_site_tab_fetch,
            max_chars=eff_max_chars,
        )

    def do(self, target: str, goal: str = "", opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """[3.1] Goal-first unified routing across Rungs 0..5 with transparent fallback receipt."""
        from fmu.site_router import route_goal

        o = dict(opts or {})
        return route_goal(
            target,
            goal,
            action=str(o.get("action") or ""),
            args=o.get("args") if isinstance(o.get("args"), dict) else None,
            max_age_ms=int(o.get("maxAgeMs") or o.get("max_age_ms") or 0),
            max_chars=max(1024, int(o.get("maxChars") or o.get("max_chars") or 16000)),
            bg_fetch_fn=self.runtime.browser.bg_fetch,
            tab_fetch_fn=self.runtime._lazy_site_tab_fetch,
            webmcp_fn=self.runtime._route_webmcp_fallback,
            browser_fn=self.runtime._route_browser_fallback,
            allow_browser_fallback=bool(o.get("allowBrowserFallback", True)),
            confirm_write=bool(o.get("confirmWrite") or o.get("confirm_write")),
        )

    def fetchBatch(self, requests: list[dict[str, Any]], concurrency: int = 4) -> dict[str, Any]:
        """[4.5] Single-IPC bounded concurrent MV3 batch fetch."""
        return self.runtime.browser.bg_fetch_batch(requests, concurrency=concurrency)

    def matchSiteUrl(self, url: str) -> dict[str, Any] | None:
        """[3.7] Match a concrete URL against installed Site2CLI adapters without regexes."""
        return self.runtime.browser.match_adapter_for_url(url)

    def opencli(
        self,
        *args: Any,
        timeout: float = 60.0,
        tabId: int | None = None,
        keepTab: bool = False,
        raw: bool = False,
    ) -> dict[str, Any]:
        """Run any jackwener/OpenCLI site adapter over FMU's existing MV3 extension (0 extra extension/daemon)."""
        from fmu.cdp_relay import run_opencli

        if len(args) == 1 and isinstance(args[0], (list, tuple)):
            cli_args = [str(x) for x in args[0]]
        else:
            cli_args = [str(x) for x in args]
        return run_opencli(
            cli_args,
            bridge=self.runtime.browser.ensure_bridge(),
            timeout=float(timeout),
            tab_id=int(tabId) if tabId is not None else None,
            keep_tab=bool(keepTab),
            raw=bool(raw),
        )

    def headlessifyProbe(self, domain: str, url: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        from fmu.headlessify import normalize_domain, probe_and_verify_action, save_adapter, synthesize_actions_from_trace
        if isinstance(opts, dict) and isinstance(opts.get("actionSpec"), dict):
            from fmu.site_compiler import probe_site
            return probe_site({**opts, "domain": domain, "url": url}, self.runtime.browser.bg_fetch, self.runtime.browser.tab_fetch)

        o = dict(opts or {})
        dom = normalize_domain(domain or url)
        probe_url = str(url)
        probe_event = {
            "url": probe_url,
            "method": str(o.get("method") or "GET").upper(),
            "status": 200,
            "mime_type": "application/json",
            "resource_type": "fetch",
            "request_body": o.get("body") if o.get("body") is not None else o.get("request_body"),
            "request_headers": o.get("headers") if isinstance(o.get("headers"), dict) else {},
        }
        query = o.get("query")
        if isinstance(query, dict) and query:
            parsed = urlparse(probe_url)
            probe_url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, parsed.query + ("&" if parsed.query else "") + urlencode(query, doseq=True), parsed.fragment))
            probe_event["url"] = probe_url
        synth = synthesize_actions_from_trace(
            [probe_event],
            allow_sensitive=bool(o.get("allowSensitive") or o.get("allow_sensitive")),
        )
        site_spec = synth.get(dom)
        if not site_spec or not site_spec.get("actions"):
            return {"ok": False, "error": f"Could not build probe candidate for {url}"}
        aname, cand = next(iter(site_spec["actions"].items()))
        if o.get("action"):
            aname = str(o["action"]).strip()
        if isinstance(o.get("auth"), dict):
            cand.setdefault("request", {})["auth"] = dict(o["auth"])
        res = probe_and_verify_action(
            dom,
            cand,
            bg_fetch_fn=self.runtime.browser.bg_fetch,
            tab_fetch_fn=self.runtime.browser.tab_fetch,
            allow_write=bool(o.get("allowWrite") or o.get("allow_write")),
        )
        if res.get("ok") and o.get("save", True):
            site_spec["actions"] = {aname: res["action"]}
            saved = save_adapter(site_spec, merge=True)
            res["saved_path"] = str(saved)
            res["action_name"] = aname
        return res

    list_sites = listSites
    run_site = runSite
    run_site_batch = runSiteBatch
    headlessify_probe = headlessifyProbe

    def getCursors(self) -> str:
        return self.runtime.get_cursors()

    def getStatus(self) -> str:
        return get_menubar_status(socket_path=self.runtime.mac.socket_path)

    def highlightWindow(self) -> str:
        return highlight_target_window(socket_path=self.runtime.mac.socket_path)

    def toggleZoom(self) -> str:
        return self.runtime.mac.execute({"toggleZoom": True})

    def stop(self, reason: str = "User stopped fmu") -> str:
        return engage_user_stop(reason=reason, socket_path=self.runtime.mac.socket_path)

    def resume(self) -> str:
        return clear_user_stop(socket_path=self.runtime.mac.socket_path)

    def _resolve_tab_refs(self, raw: Any) -> tuple[set[int], set[str]]:
        chrome_ids: set[int] = set()
        tab_ids: set[str] = set()
        if raw is None:
            return chrome_ids, tab_ids
        items = raw if isinstance(raw, (list, tuple, set)) else [raw]
        for item in items:
            if item is None:
                continue
            if isinstance(item, TabHandle):
                item._check_bound_target()
                tab_ids.add(item.tab_id)
                cid = item.id
                if isinstance(cid, int) and not isinstance(cid, bool):
                    chrome_ids.add(cid)
            elif isinstance(item, int) and not isinstance(item, bool):
                chrome_ids.add(item)
            else:
                s = str(item).strip()
                if not s:
                    continue
                if s.isdigit():
                    chrome_ids.add(int(s))
                else:
                    found = self._lookup_handle_by_id(s)
                    if found is not None:
                        tab_ids.add(found.tab_id)
                        cid = found.id
                        if isinstance(cid, int) and not isinstance(cid, bool):
                            chrome_ids.add(cid)
                    else:
                        tab_ids.add(s)
                        if ":" not in s and self.agent_id != "default":
                            tab_ids.add(f"{self.agent_id}:{s}")
        return chrome_ids, tab_ids

    @staticmethod
    def _sub_agent_close_tag(sub: str) -> str | None:
        if not sub or re.fullmatch(r"agent-\d+", sub):
            return None
        first = sub.split(".", 1)[0]
        if first.startswith("cua-"):
            return first
        return sub

    def closeTab(
        self,
        target: TabHandle | int | str,
        options: dict[str, Any] | bool | None = None,
        *,
        force: bool = False,
    ) -> str:
        self._materialize_deferred_handles()
        eff_force = bool(force)
        if isinstance(options, dict):
            eff_force = bool(eff_force or options.get("force"))
        elif isinstance(options, bool):
            eff_force = bool(eff_force or options)
        if isinstance(target, TabHandle):
            return target.close(force=eff_force)
        if isinstance(target, int) and not isinstance(target, bool):
            out = self.runtime.browser.close_chrome_tab(target, force=eff_force)
            self.runtime._prune_closed_tab_handles()
            return out
        s = str(target or "").strip()
        if s.isdigit():
            out = self.runtime.browser.close_chrome_tab(int(s), force=eff_force)
            self.runtime._prune_closed_tab_handles()
            return out
        found = self._lookup_handle_by_id(s)
        if found is not None:
            return found.close(force=eff_force)
        out = self.runtime.browser.close_tab(s, force=eff_force)
        self.runtime._prune_closed_tab_handles()
        return out

    close_tab = closeTab

    def closeMyTabs(self, options: dict[str, Any] | list[Any] | None = None, **kwargs: Any) -> str:
        self._materialize_deferred_handles()
        opts: dict[str, Any] = {}
        if isinstance(options, dict):
            opts.update(options)
        elif options is not None:
            opts["keep"] = options
        if kwargs:
            opts.update(kwargs)
        keep_chrome, keep_tabs = self._resolve_tab_refs(opts.get("keep"))
        keep_chrome.update(int(tid) for tid in opts.get("keepTabIds") or [])
        only_chrome: set[int] | None = None
        only_tabs: set[str] | None = None
        if opts.get("tabs") is not None:
            only_chrome, only_tabs = self._resolve_tab_refs(opts.get("tabs"))
        if opts.get("all"):
            scope: str | None = None
            agent_tag: str | None = None
        else:
            client, sub = self.runtime.browser.clients.lookup(self.agent_id)
            if client is not None:
                scope = client.short_id
                agent_tag = self._sub_agent_close_tag(sub)
            elif self.agent_id != "default":
                scope = self.agent_id
                agent_tag = self._sub_agent_close_tag(self.agent_id)
            else:
                scope = None
                agent_tag = None
        out = self.runtime.browser.close_agent_tabs(
            scope=scope,
            agent_tag=agent_tag,
            keep_chrome_ids=keep_chrome or None,
            keep_tab_ids=keep_tabs or None,
            only_chrome_ids=only_chrome,
            only_tab_ids=only_tabs,
            force=bool(opts.get("force")),
            include_pinned=opts.get("includePinned") is True,
            as_json=opts.get("format") == "json",
        )
        self.runtime._prune_closed_tab_handles()
        return out

    close_my_tabs = closeMyTabs
    closeAgentTabs = closeMyTabs
    close_agent_tabs = closeMyTabs

    def _autofill_reference(self, source: Any) -> Any:
        if type(source) is int:
            return {"chromeTabId": source}
        if isinstance(source, str):
            stripped = source.strip()
            if re.fullmatch(r"https?://\S+", stripped, re.I):
                return {"url": stripped, "reuseExisting": True}
            if stripped.isdigit():
                return {"chromeTabId": int(stripped)}
            if "\n" not in stripped and not stripped.startswith(("@u", "@a", "@e", "@ocr", "<", "#", "+", "~")):
                if self._AGENT_TAB_ID_RE.fullmatch(stripped) or self._lookup_handle_by_id(stripped) is not None:
                    return {"session": stripped}
        return source

    def _resolve_autofill_source(self, source: Any) -> Any:
        if source is None:
            for h in reversed(list(self.handles.values())):
                if isinstance(h, TabHandle):
                    return h
            raise ValueError(
                "No active tab handle found; pass a TabHandle, tab id, URL, or snapshot string to cua.prepareAutofill(...)"
            )
        if isinstance(source, TabHandle):
            return source
        source = self._autofill_reference(source)
        if isinstance(source, dict):
            if "fields" in source:
                return source
            source = _tab_options(source)
            if any(k in source for k in ("chromeTabId", "session", "window")):
                return self.getTab(source)
            if source.get("url") and "snapshot" not in source and "html" not in source:
                if source.get("reuseExisting"):
                    return self.getTab(source)
                return self.createBrowserTab(source)
            if source.get("html"):
                return str(source["html"])
            if source.get("snapshot"):
                return str(source["snapshot"])
            if _TAB_FILTERS.intersection(source):
                return self.getTab(source)
            return source
        return source

    def prepareAutofill(
        self,
        source: Any = None,
        options: dict[str, Any] | str | None = None,
        *,
        purpose: str | None = None,
        selector: str = "",
        targetOrigin: str | None = None,
        target_origin: str | None = None,
    ) -> Any:
        from .autofill_bridge import prepare_autofill_plan

        eff_purpose = purpose
        eff_sel = selector
        eff_origin = _autofill_target_origin(
            {"targetOrigin": targetOrigin, "target_origin": target_origin}, options, source,
        )
        if isinstance(options, str):
            if not eff_purpose:
                eff_purpose = options
        elif isinstance(options, dict):
            eff_purpose = eff_purpose or (str(options["purpose"]) if options.get("purpose") else None)
            eff_sel = eff_sel or str(options.get("selector") or "")
        if isinstance(source, dict) and "fields" not in source:
            eff_purpose = eff_purpose or (str(source["purpose"]) if source.get("purpose") else None)
            eff_sel = eff_sel or str(source.get("selector") or "")
        if isinstance(options, dict) and (filters := _tab_filters(options)):
            source = self._autofill_reference(source)
            if isinstance(source, TabHandle):
                source._check_bound_target()
                source = {"session": source.tab_id}
            if source is None or isinstance(source, dict):
                source = _tab_options(source or {}, filters)
        resolved = self._resolve_autofill_source(source)
        if isinstance(resolved, TabHandle):
            return resolved.prepareAutofill(
                purpose=eff_purpose,
                selector=eff_sel,
                targetOrigin=eff_origin,
            )
        return prepare_autofill_plan(
            resolved,
            target_origin=eff_origin,
            purpose=eff_purpose,
            selector=eff_sel,
        )

    prepare_autofill = prepareAutofill
    autofillPlan = prepareAutofill
    autofill_plan = prepareAutofill

    def extractFormMetadata(
        self,
        source: Any = None,
        options: dict[str, Any] | str | None = None,
        *,
        purpose: str | None = None,
        selector: str = "",
        targetOrigin: str | None = None,
        target_origin: str | None = None,
    ) -> Any:
        from .autofill_bridge import JsonList

        plan = self.prepareAutofill(
            source,
            options,
            purpose=purpose,
            selector=selector,
            targetOrigin=targetOrigin,
            target_origin=target_origin,
        )
        return JsonList(plan["fields"])

    extract_form_metadata = extractFormMetadata

    def buildAutofillSteps(
        self,
        rows_or_plan: Any,
        values: dict[str, Any] | None = None,
        *,
        otpCode: str | None = None,
        otp_code: str | None = None,
        submitUids: list[str] | None = None,
        submit_uids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        from .autofill_bridge import build_autofill_steps

        return build_autofill_steps(
            rows_or_plan,
            values,
            otp_code=otpCode if otpCode is not None else otp_code,
            submit_uids=submitUids or submit_uids,
        )

    build_autofill_steps = buildAutofillSteps

    def getState(self) -> str:
        items = [f"{k}:{type(v).__name__}" for k, v in self.handles.items()]
        return f"# cua agent={self.agent_id} handles=[{', '.join(items)}]"


# Only adjacent, side-effect-free output statements. Never interpret eval JS,
# dynamic selectors, expressions, assignments, or control flow as independent.
_LITERAL_TEXT = re.compile(
    r"""(?P<print>print\()?([A-Za-z_]\w*)\.textValue\((["'])([ #.a-zA-Z0-9_-]*)\3\)(?(print)\))"""
)


def _text_run(
    items: list[tuple[str, str, str]], start: int, env: dict[str, Any], default_print: Any,
) -> list[tuple[bool, str]]:
    matches = []
    for kind, src, _ in items[start:start + 16]:
        match = _LITERAL_TEXT.fullmatch(src) if kind == "stmt" else None
        if not match or (matches and match[2] != matches[0][2]):
            break
        if match[1] and env.get("print") is not default_print:
            break
        matches.append(match)
    if len(matches) < 2:
        return []
    tab = env.get(matches[0][2])
    if (type(tab) is not TabHandle or tab.mode != "headless" or tab._uninitialized
            or tab.has_pending() or tab._guarded_next or "textValue" in vars(tab)):
        return []
    browser = tab.runtime.browser
    session = browser._tabs.get(tab.tab_id)
    if (tab.chrome_tab_id is not None or tab.require_extension or session is None
            or session.is_extension or browser._is_cdp_chrome):
        return []
    values = tab._read_value("", None, text_reads=(session, [m[4] for m in matches]))
    return [(bool(m[1]), value) for m, value in zip(matches, values, strict=True)]


class _ConsoleProxy:
    def __init__(self, sink: list[str]) -> None:
        self._sink = sink
        self._open_line_idx: int | None = None

    def log(self, *args: Any, sep: str = " ", end: str = "\n", **_kwargs: Any) -> None:
        parts = [a.flush() if isinstance(a, (AppHandle, TabHandle)) else str(a) for a in args]
        sep_str = " " if sep is None else str(sep)
        end_str = "\n" if end is None else str(end)
        text = sep_str.join(parts)
        ends_nl = end_str.endswith("\n")
        chunk = text + (end_str[:-1] if ends_nl else end_str)
        if self._open_line_idx is not None and self._open_line_idx == len(self._sink) - 1:
            self._sink[-1] += chunk
        else:
            self._sink.append(chunk)
        self._open_line_idx = None if ends_nl else len(self._sink) - 1


class _JsonProxy:
    """Exposes both JS (JSON.stringify / JSON.parse) and Python (json.dumps / json.loads) APIs."""

    @staticmethod
    def stringify(obj: Any, _replacer: Any = None, indent: int | None = None) -> str:
        return json.dumps(obj, indent=indent if isinstance(indent, int) else None, ensure_ascii=False)

    @staticmethod
    def parse(text: str) -> Any:
        return json.loads(text)

    @staticmethod
    def dumps(*args: Any, **kwargs: Any) -> str:
        return json.dumps(*args, **kwargs)

    @staticmethod
    def loads(*args: Any, **kwargs: Any) -> Any:
        return json.loads(*args, **kwargs)


_JSON_PROXY = _JsonProxy()


def _fmu_len(obj: Any) -> Any:
    if hasattr(obj, "length") and not isinstance(obj, (str, bytes, list, tuple, dict, set)):
        return getattr(obj, "length")
    return len(obj)


def _fmu_includes(obj: Any, sub: Any) -> bool:
    return sub in obj


def _fmu_trim(obj: Any) -> Any:
    return obj.strip() if isinstance(obj, str) else obj


def _fmu_lower(obj: Any) -> str:
    return obj.lower() if isinstance(obj, str) else str(obj).lower()


def _fmu_upper(obj: Any) -> str:
    return obj.upper() if isinstance(obj, str) else str(obj).upper()


def _fmu_startswith(obj: Any, prefix: Any, *rest: Any) -> bool:
    return str(obj).startswith(prefix, *rest)


def _fmu_endswith(obj: Any, suffix: Any, *rest: Any) -> bool:
    return str(obj).endswith(suffix, *rest)


def _fmu_slice(obj: Any, start: Any = None, end: Any = None) -> Any:
    return obj[start:end]


def _fmu_join(recv: Any, sep: Any = ",") -> str:
    if isinstance(recv, str):
        return recv.join(sep)
    return str(sep).join(str(x) for x in recv)


def _fmu_destr(val: Any, *keys: str) -> tuple[Any, ...]:
    return tuple(val.get(k) if isinstance(val, dict) else getattr(val, k, None) for k in keys)


def _fmu_dir(obj: Any = None) -> list[str]:
    if obj is None:
        return []
    return sorted(a for a in dir(obj) if not a.startswith("_"))


class _FmuReplReturn(BaseException):
    def __init__(self, value: Any = None) -> None:
        super().__init__()
        self.value = value


class _TopLevelReturnRewriter(ast.NodeTransformer):
    """Rewrite module-level `return` inside control-flow blocks into `_FmuReplReturn` raises."""

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return node

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        return node

    def visit_Return(self, node: ast.Return) -> ast.AST:
        val_node = node.value if node.value is not None else ast.Constant(value=None)
        exc_call = ast.Call(
            func=ast.Name(id="_FmuReplReturn", ctx=ast.Load()),
            args=[val_node],
            keywords=[],
        )
        return ast.copy_location(ast.Raise(exc=exc_call, cause=None), node)


_SAFE_REPL_MODULES: frozenset[str] = frozenset(
    {
        "ast",
        "base64",
        "binascii",
        "bisect",
        "collections",
        "copy",
        "csv",
        "dataclasses",
        "datetime",
        "decimal",
        "difflib",
        "enum",
        "fractions",
        "functools",
        "hashlib",
        "heapq",
        "hmac",
        "html",
        "itertools",
        "json",
        "math",
        "numbers",
        "operator",
        "pprint",
        "random",
        "re",
        "statistics",
        "string",
        "textwrap",
        "time",
        "typing",
        "unicodedata",
        "urllib",
        "urllib.parse",
        "uuid",
    }
)


def _fmu_safe_import(
    name: str,
    globals: dict[str, Any] | None = None,
    locals: dict[str, Any] | None = None,
    fromlist: tuple[str, ...] | list[str] = (),
    level: int = 0,
) -> Any:
    mod_name = str(name or "").strip()
    root = mod_name.split(".", 1)[0]
    allowed = mod_name in _SAFE_REPL_MODULES or (root in _SAFE_REPL_MODULES and root != "urllib")
    if allowed and mod_name == "urllib":
        if not fromlist or any(str(item) != "parse" for item in fromlist):
            allowed = False
    if level != 0 or not allowed:
        raise ImportError(f"Module {mod_name!r} is not permitted in cua_repl")
    return __import__(mod_name, globals, locals, fromlist, level)


_REPL_SAFE_BUILTINS: dict[str, Any] = {
    "__build_class__": __build_class__,
    "__import__": _fmu_safe_import,
    "_FmuReplReturn": _FmuReplReturn,
    "_fmu_destr": _fmu_destr,
    "len": len,
    "_fmu_len": _fmu_len,
    "_fmu_includes": _fmu_includes,
    "_fmu_trim": _fmu_trim,
    "_fmu_lower": _fmu_lower,
    "_fmu_upper": _fmu_upper,
    "_fmu_startswith": _fmu_startswith,
    "_fmu_endswith": _fmu_endswith,
    "_fmu_slice": _fmu_slice,
    "_fmu_join": _fmu_join,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "list": list,
    "dict": dict,
    "tuple": tuple,
    "set": set,
    "frozenset": frozenset,
    "slice": slice,
    "min": min,
    "max": max,
    "sum": sum,
    "sorted": sorted,
    "round": round,
    "abs": abs,
    "pow": pow,
    "divmod": divmod,
    "ord": ord,
    "chr": chr,
    "any": any,
    "all": all,
    "zip": zip,
    "map": map,
    "filter": filter,
    "reversed": reversed,
    "next": next,
    "iter": iter,
    "repr": repr,
    "enumerate": enumerate,
    "range": range,
    "isinstance": isinstance,
    "issubclass": issubclass,
    "hasattr": hasattr,
    "getattr": getattr,
    "setattr": setattr,
    "delattr": delattr,
    "dir": _fmu_dir,
    "callable": callable,
    "type": type,
    "BaseException": BaseException,
    "Exception": Exception,
    "ValueError": ValueError,
    "TypeError": TypeError,
    "KeyError": KeyError,
    "IndexError": IndexError,
    "AttributeError": AttributeError,
    "RuntimeError": RuntimeError,
    "LookupError": LookupError,
    "StopIteration": StopIteration,
    "AssertionError": AssertionError,
}

_TAB_CHAIN_METHODS: frozenset[str] = frozenset(
    {
        "goto",
        "navigate",
        "click",
        "tap",
        "clickRel",
        "click_rel",
        "longPress",
        "long_press",
        "hold",
        "longPressRel",
        "long_press_rel",
        "moveCursor",
        "move",
        "hover",
        "fill",
        "set",
        "select",
        "press",
        "pressKey",
        "key",
        "type",
        "typeText",
        "menu",
        "wait",
        "sleep",
        "waitFor",
        "waitForVisualChange",
        "waitForVisualQuiet",
        "expect",
        "wait_for",
        "waitUntil",
        "requireWait",
        "waitForValue",
        "wait_for_value",
        "waitForCaptchaClear",
        "wait_for_captcha_clear",
        "waitForCaptcha",
        "wait_for_captcha",
        "solveCaptcha",
        "solve_captcha",
        "captchaTiles",
        "captcha_tiles",
        "text",
        "readText",
        "readMain",
        "textValue",
        "eval",
        "evaluate",
        "evalValue",
        "evaluateValue",
        "evaluate_value",
        "callTool",
        "saveMacro",
        "ocr",
        "ocrValue",
        "scroll",
        "swipe",
        "drag",
        "screenshot",
        "screenshotValue",
        "setViewport",
        "viewport",
        "set_viewport",
        "resetViewport",
        "reset_viewport",
        "layoutAudit",
        "layout_audit",
        "errors",
        "clearErrors",
        "clear_errors",
        "fetch",
        "startCapture",
        "start_capture",
        "stopCapture",
        "stop_capture",
        "getCapturedNetwork",
        "get_captured_network",
        "prepareAutofill",
        "prepare_autofill",
        "autofillPlan",
        "autofill_plan",
        "extractFormMetadata",
        "extract_form_metadata",
        "autofillLogin",
        "autofill_login",
        "applyAutofill",
        "apply_autofill",
        "fillMatchedFields",
        "fill_matched_fields",
        "upload",
        "close",
        "diff",
        "snapshot",
        "flush",
    }
)


def _split_top_level_commas(inner: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in inner:
        if ch in ("(", "[", "{"):
            depth += 1
            cur.append(ch)
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def _find_top_level_colon(entry: str) -> int:
    depth = 0
    for idx, ch in enumerate(entry):
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0:
            return idx
    return -1


def _is_block_brace(prefix: str) -> bool:
    s = prefix.rstrip()
    if not s:
        return False
    if re.search(r"(?:^|[\s;{}()])(?:try|else|finally|do|catch)$", s):
        return True
    if s.endswith(")"):
        depth = 0
        i = len(s) - 1
        while i >= 0:
            if s[i] == ")":
                depth += 1
            elif s[i] == "(":
                depth -= 1
                if depth == 0:
                    break
            i -= 1
        if depth == 0:
            before = s[:i].rstrip()
            if re.search(r"(?:^|[\s;{}()])(?:if|for|while|catch|switch)$", before):
                return True
    return False


def _has_top_level_comp_for_in(inner: str) -> bool:
    """Return True if `inner` has a top-level Python comprehension `for ... in ...` clause."""
    depth = 0
    top_chunks: list[str] = []
    for ch in inner:
        if ch in ("(", "[", "{"):
            depth += 1
            top_chunks.append(" ")
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
            top_chunks.append(" ")
        elif depth == 0:
            top_chunks.append(ch)
    return bool(re.search(r"\bfor\b.+\bin\b", "".join(top_chunks)))


def _rewrite_braces(expr: str) -> str:
    """Recursively transpile JS object literals, shorthand `{ fields, iframes }`, and `...spread` into Python dicts."""
    out: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        if expr[i] != "{":
            out.append(expr[i])
            i += 1
            continue
        depth = 1
        j = i + 1
        while j < n and depth > 0:
            if expr[j] == "{":
                depth += 1
            elif expr[j] == "}":
                depth -= 1
            j += 1
        if depth != 0:
            out.append(expr[i:])
            break
        inner = expr[i + 1 : j - 1]
        if _is_block_brace("".join(out)):
            out.append("{" + _rewrite_braces(inner) + "}")
            i = j
            continue
        if not inner.strip():
            out.append("{}")
            i = j
            continue
        if _has_top_level_comp_for_in(inner):
            out.append("{" + _rewrite_braces(inner) + "}")
            i = j
            continue
        raw_parts = _split_top_level_commas(inner)
        new_parts: list[str] = []
        for raw_p in raw_parts:
            p = raw_p.strip()
            if not p:
                continue
            if p.startswith("..."):
                new_parts.append(f"**({_rewrite_braces(p[3:].strip())})")
                continue
            if p.startswith("**"):
                new_parts.append(f"**{_rewrite_braces(p[2:].strip())}")
                continue
            colon_idx = _find_top_level_colon(p)
            if colon_idx >= 0:
                k = p[:colon_idx].strip()
                raw_v = p[colon_idx + 1 :].strip()
                v = _rewrite_braces(raw_v)
                if (
                    re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$]*", k)
                    and not re.fullmatch(r"__STR_\d+__", k)
                    and k not in ("True", "False", "None")
                ):
                    k = f'"{k}"'
                elif k.startswith("[") and k.endswith("]"):
                    k = f"({_rewrite_braces(k[1:-1].strip())})"
                new_parts.append(f"{k}: {v}")
            else:
                if (
                    re.fullmatch(r"[a-zA-Z_]\w*", p)
                    and not re.fullmatch(r"__STR_\d+__", p)
                    and p not in ("True", "False", "None")
                ):
                    new_parts.append(f'"{p}": {p}')
                else:
                    new_parts.append(_rewrite_braces(p))
        out.append("{" + ", ".join(new_parts) + "}")
        i = j
    return "".join(out)


def _has_depth0_assign(stmt: str) -> bool:
    if stmt.startswith(("if ", "elif ", "while ", "assert ", "return ", "for ")):
        return False
    depth = 0
    n = len(stmt)
    for idx, ch in enumerate(stmt):
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
        elif ch == "=" and depth == 0:
            prev_ch = stmt[idx - 1] if idx > 0 else ""
            next_ch = stmt[idx + 1] if idx + 1 < n else ""
            if prev_ch not in ("!", "<", ">", "=", ":") and next_ch not in ("=", ">"):
                return True
    return False


def _rewrite_value_evals(stmt: str) -> str:
    """Rewrite `.eval(...)` / `.text(...)` to `.evalValue(...)` / `.textValue(...)` when used as a value rather than a chained/standalone step."""
    expects_value = stmt.startswith(("return ", "assert ")) or _has_depth0_assign(stmt)
    eval_re = re.compile(r"\.(eval|evaluate|text|readText|readMain|screenshot|ocr)\s*\(")
    pos = 0
    while True:
        m = eval_re.search(stmt, pos)
        if not m:
            break
        m_name = m.group(1)
        dot_idx = m.start()
        open_paren = m.end() - 1
        outer_depth = 0
        for ch in stmt[:dot_idx]:
            if ch in ("(", "[", "{"):
                outer_depth += 1
            elif ch in (")", "]", "}"):
                outer_depth = max(0, outer_depth - 1)
        depth = 1
        k = open_paren + 1
        while k < len(stmt) and depth > 0:
            if stmt[k] in ("(", "[", "{"):
                depth += 1
            elif stmt[k] in (")", "]", "}"):
                depth -= 1
            k += 1
        if depth != 0:
            break
        after = stmt[k:]
        chain_m = re.match(r"^\s*\.\s*([a-zA-Z_]\w*)", after)
        if chain_m and chain_m.group(1) in _TAB_CHAIN_METHODS:
            pos = open_paren + 1
            continue
        has_trailing_op = bool(after.strip())
        if expects_value or outer_depth > 0 or has_trailing_op:
            if m_name in ("text", "readText", "readMain"):
                repl = ".textValue("
            elif m_name == "screenshot":
                repl = ".screenshotValue("
            elif m_name == "ocr":
                repl = ".ocrValue("
            else:
                repl = ".evalValue("
            stmt = stmt[:dot_idx] + repl + stmt[open_paren + 1 :]
            pos = dot_idx + len(repl)
        else:
            pos = open_paren + 1
    return stmt


@dataclass
class AgentSession:
    agent_id: str
    cua: CuaNamespace
    context_tracker: ContextWindowTracker
    repl_env: dict[str, Any]
    lock: Any
    active_outputs: list[str] | None = None
    defer_handle_init: bool = False


_JS_METHOD_HELPERS: dict[str, str] = {
    "includes": "_fmu_includes",
    "trim": "_fmu_trim",
    "toLowerCase": "_fmu_lower",
    "toUpperCase": "_fmu_upper",
    "startsWith": "_fmu_startswith",
    "endsWith": "_fmu_endswith",
    "slice": "_fmu_slice",
    "join": "_fmu_join",
}
_JS_METHOD_RE = re.compile(r"\.(includes|trim|toLowerCase|toUpperCase|startsWith|endsWith|slice|join)\s*\(")


def _extract_postfix_receiver(expr: str, dot_pos: int) -> tuple[int, int, str]:
    k = dot_pos - 1
    while k >= 0 and expr[k] == " ":
        k -= 1
    atom_end = k + 1
    stepped_bracket = False
    while k >= 0:
        ch = expr[k]
        if ch in (")", "]"):
            close_ch = ch
            open_ch = "(" if close_ch == ")" else "["
            depth = 1
            k -= 1
            while k >= 0 and depth > 0:
                if expr[k] == close_ch:
                    depth += 1
                elif expr[k] == open_ch:
                    depth -= 1
                k -= 1
            stepped_bracket = True
            # Only continue backward if immediately attached to an identifier, `.`, `)`, or `]` (postfix call/index)
            if k >= 0 and (expr[k].isalnum() or expr[k] in ("_", ".", ")", "]")):
                continue
            break
        if ch.isalnum() or ch in ("_", "."):
            k -= 1
            continue
        break
    atom_start = k + 1
    atom = expr[atom_start:atom_end].strip()
    if not stepped_bracket and atom in ("return", "elif", "else", "and", "or", "not", "in", "is", "if", "assert"):
        return atom_start, atom_end, ""
    return atom_start, atom_end, atom


def _rewrite_js_methods(expr: str) -> str:
    """Rewrite common JS String/Array methods (`.includes()`, `.slice()`, `.join()`, `.trim()`, `.startsWith()`) into Python helpers."""
    pos = 0
    while True:
        m = _JS_METHOD_RE.search(expr, pos)
        if not m:
            return expr
        method_name = m.group(1)
        helper_fn = _JS_METHOD_HELPERS[method_name]
        dot_pos = m.start()
        open_paren = m.end() - 1
        atom_start, _atom_end, atom = _extract_postfix_receiver(expr, dot_pos)
        if not atom:
            pos = m.end()
            continue
        depth = 1
        p = open_paren + 1
        while p < len(expr) and depth > 0:
            if expr[p] in ("(", "[", "{"):
                depth += 1
            elif expr[p] in (")", "]", "}"):
                depth -= 1
            p += 1
        if depth != 0:
            return expr
        args_inner = _rewrite_js_methods(expr[open_paren + 1 : p - 1]).strip()
        # Adding the receiver makes a bare generator a second argument.
        if method_name == "join" and re.search(r"\bfor\b", args_inner):
            args_inner = f"({args_inner.removesuffix(',')})"
        if args_inner:
            repl = f"{helper_fn}({atom}, {args_inner})"
        else:
            repl = f"{helper_fn}({atom})"
        expr = f"{expr[:atom_start]}{repl}{expr[p:]}"
        pos = 0


def _rewrite_js_length(expr: str) -> str:
    """Rewrite JS `.length` property reads (`s.length`, `arr[0].length`) to `_fmu_len(...)`."""
    pos = 0
    while True:
        m = re.search(r"\.length\b(?!\s*(?:\(|=(?!=)))", expr[pos:])
        if not m:
            return expr
        dot_pos = pos + m.start()
        end_pos = pos + m.end()
        atom_start, _atom_end, atom = _extract_postfix_receiver(expr, dot_pos)
        if not atom:
            pos = end_pos
            continue
        expr = f"{expr[:atom_start]}_fmu_len({atom}){expr[end_pos:]}"
        pos = 0


_RAW_EVAL_CALL_RE = re.compile(r"\.(?:eval|evaluate|evalValue|evaluateValue|evaluate_value|waitForValue|wait_for_value)\s*\(")
_RAW_JS_FN_START_RE = re.compile(
    r"^(?:async\s+)?(?:function\b|\([^()]*\)\s*=>|[a-zA-Z_$][a-zA-Z0-9_$]*\s*=>)"
)
_JS_REGEX_PREV_CHARS = frozenset("=([,:!&|?{};+-*%^~<>")


def _scan_js_callback_end(src: str, start: int) -> int:
    """Scan from right after `.eval(` to the end of the callback arg (`)` at depth 0 or `,` at depth 1)."""
    n = len(src)
    i = start
    depth = 1
    in_str: str | None = None
    in_regex = False
    in_regex_cls = False
    in_line_comment = False
    in_block_comment = False
    escape = False
    last_sig = "("
    last_word = ""

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue
        if escape:
            escape = False
            i += 1
            continue
        if in_str is not None:
            if ch == "\\":
                escape = True
            elif ch == in_str:
                in_str = None
                last_sig = '"'
                last_word = ""
            i += 1
            continue
        if in_regex:
            if ch == "\\":
                escape = True
            elif ch == "[":
                in_regex_cls = True
            elif ch == "]" and in_regex_cls:
                in_regex_cls = False
            elif ch == "/" and not in_regex_cls:
                in_regex = False
                last_sig = "/"
                last_word = ""
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            i += 1
            continue
        if ch == "/" and (
            last_sig in _JS_REGEX_PREV_CHARS
            or last_word in ("return", "typeof", "void", "delete", "throw", "case", "in", "of")
        ):
            in_regex = True
            in_regex_cls = False
            i += 1
            continue
        if ch in ("(", "[", "{"):
            depth += 1
            last_sig = ch
            last_word = ""
            i += 1
            continue
        if ch in (")", "]", "}"):
            depth -= 1
            if depth == 0 and ch == ")":
                return i
            last_sig = ch
            last_word = ""
            i += 1
            continue
        if ch == "," and depth == 1:
            return i
        if ch.isalpha() or ch in ("_", "$"):
            w_start = i
            while i < n and (src[i].isalnum() or src[i] in ("_", "$")):
                i += 1
            last_word = src[w_start:i]
            last_sig = last_word[-1]
            continue
        if not ch.isspace():
            last_sig = ch
            last_word = ""
        i += 1
    return -1


def _is_raw_js_fn_or_iife(tail: str) -> bool:
    s = tail.lstrip()
    if _RAW_JS_FN_START_RE.match(s):
        return True
    if s.startswith("async"):
        after_async = s[5:].lstrip()
        if after_async.startswith("("):
            close_p = _scan_balanced_block(after_async, 0, "(", ")")
            if close_p > 0 and re.match(r"^\s*=>", after_async[close_p + 1 :]):
                return True
    if s.startswith("("):
        close_p = _scan_balanced_block(s, 0, "(", ")")
        if close_p > 0:
            rest = s[close_p + 1 :].lstrip()
            if rest.startswith("=>"):
                return True
            if _is_raw_js_fn_or_iife(s[1:close_p]):
                return True
    return False


def _is_already_invoked_iife(cb_src: str) -> bool:
    s = cb_src.strip()
    if not s.startswith("("):
        return False
    fn_close = _scan_balanced_block(s, 0, "(", ")")
    if fn_close < 0 or fn_close >= len(s) - 1:
        return False
    rest = s[fn_close + 1 :].lstrip()
    if not rest.startswith("("):
        return False
    call_close = _scan_balanced_block(rest, 0, "(", ")")
    return call_close == len(rest.rstrip().rstrip(";")) - 1


def _scan_normal_py_eval_arg_end(code: str, arg_start: int) -> int:
    n = len(code)
    i = arg_start
    depth = 1
    in_str: str | None = None
    escape = False
    while i < n:
        ch = code[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_str is not None:
            if ch == "\\":
                escape = True
                i += 1
                continue
            if len(in_str) == 3:
                if code[i : i + 3] == in_str:
                    in_str = None
                    i += 3
                    continue
                i += 1
                continue
            if ch == "\n":
                return -1
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "#":
            nl = code.find("\n", i)
            if nl < 0:
                return -1
            i = nl + 1
            continue
        if code[i : i + 3] in ('"""', "'''"):
            in_str = code[i : i + 3]
            i += 3
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            i += 1
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth -= 1
            if depth == 0 and ch == ")":
                return i
        elif ch == "," and depth == 1:
            return i
        i += 1
    return -1


def _repair_broken_quoted_eval_arg(code: str, arg_start: int, ws_end: int) -> tuple[str, int] | None:
    q = code[ws_end]
    if q not in ('"', "'"):
        return None
    if code[ws_end : ws_end + 3] == q * 3 and code[ws_end : ws_end + 4] != q * 4:
        return None
    norm_end = _scan_normal_py_eval_arg_end(code, arg_start)
    if norm_end > ws_end:
        cand = code[ws_end:norm_end].strip()
        try:
            ast.parse(cand, mode="eval")
            return None
        except SyntaxError:
            pass
    n = len(code)
    k = ws_end
    depth = 1
    escape = False
    arg_end = -1
    while k < n:
        ch = code[k]
        if escape:
            escape = False
            k += 1
            continue
        if ch == "\\":
            escape = True
            k += 1
            continue
        if ch == "\n" and depth <= 1:
            break
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                arg_end = k
                break
        elif ch == "," and depth == 1:
            before_comma = code[ws_end:k].rstrip()
            after_comma = code[k + 1 :].lstrip()
            if (
                len(before_comma) >= 2
                and before_comma[-1] == q
                and re.match(r"^(?:\{|maxChars\b|\d+\b)", after_comma)
            ):
                arg_end = k
                break
        k += 1
    if arg_end <= ws_end:
        return None
    raw_arg = code[ws_end:arg_end].strip()
    if len(raw_arg) < 2 or raw_arg[0] != q or raw_arg[-1] != q:
        return None
    inner_js = raw_arg[1:-1]
    return json.dumps(inner_js, ensure_ascii=False), arg_end


def _quote_raw_eval_callbacks(code: str) -> str:
    """Wrap unquoted JS callbacks/IIFEs and repair unescaped nested quotes in `.eval(...)` before REPL parsing."""
    if not _RAW_EVAL_CALL_RE.search(code):
        return code
    out: list[str] = []
    n = len(code)
    i = 0
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    escape = False

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""
        if in_line_comment:
            out.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                out.append("*/")
                in_block_comment = False
                i += 2
            else:
                out.append(ch)
                i += 1
            continue
        if escape:
            out.append(ch)
            escape = False
            i += 1
            continue
        if in_str is not None:
            if len(in_str) == 3 and code[i : i + 3] == in_str:
                out.append(in_str)
                in_str = None
                i += 3
                continue
            out.append(ch)
            if ch == "\\":
                escape = True
            elif len(in_str) == 1 and ch == in_str:
                in_str = None
            i += 1
            continue
        if (ch == "/" and nxt == "/") or ch == "#":
            in_line_comment = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            out.append("/*")
            i += 2
            continue
        if code[i : i + 3] in ('"""', "'''"):
            in_str = code[i : i + 3]
            out.append(in_str)
            i += 3
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == ".":
            m = _RAW_EVAL_CALL_RE.match(code, i)
            if m:
                open_paren = m.end() - 1
                arg_start = open_paren + 1
                ws_end = arg_start
                while ws_end < n and code[ws_end].isspace():
                    ws_end += 1
                if ws_end < n and _is_raw_js_fn_or_iife(code[ws_end:]):
                    arg_end = _scan_js_callback_end(code, arg_start)
                    if arg_end > ws_end:
                        cb_src = code[ws_end:arg_end].strip().rstrip(";")
                        js_expr = cb_src if _is_already_invoked_iife(cb_src) else f"({cb_src})()"
                        out.append(code[i : open_paren + 1])
                        out.append(json.dumps(js_expr, ensure_ascii=False))
                        i = arg_end
                        continue
                if ws_end < n and code[ws_end] in ('"', "'"):
                    repaired = _repair_broken_quoted_eval_arg(code, arg_start, ws_end)
                    if repaired is not None:
                        fixed_lit, arg_end = repaired
                        out.append(code[i : open_paren + 1])
                        out.append(fixed_lit)
                        i = arg_end
                        continue
        out.append(ch)
        i += 1
    return "".join(out)


_PY_BLOCK_KW_RE = re.compile(
    r"^(?:@(?!\w+\s*=)|(?:async\s+)?(?:if|elif|else|for|while|try|except|finally|with|def|class)\b|(?:match|case)\b)"
)
_PY_CONT_KW_RE = re.compile(r"^(?:elif|else|except|finally|case)\b")


def _scan_balanced_block(src: str, open_idx: int, open_ch: str = "{", close_ch: str = "}") -> int:
    """Return index of matching `close_ch` for `src[open_idx] == open_ch`, respecting strings & comments, or -1."""
    n = len(src)
    if open_idx < 0 or open_idx >= n or src[open_idx] != open_ch:
        return -1
    depth = 1
    i = open_idx + 1
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    escape = False
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue
        if escape:
            escape = False
            i += 1
            continue
        if in_str is not None:
            if ch == "\\":
                escape = True
                i += 1
                continue
            if len(in_str) == 3 and src[i : i + 3] == in_str:
                in_str = None
                i += 3
                continue
            if len(in_str) == 1 and ch == in_str:
                in_str = None
            i += 1
            continue
        if (ch == "/" and nxt == "/") or ch == "#":
            in_line_comment = True
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if src[i : i + 3] in ('"""', "'''"):
            in_str = src[i : i + 3]
            i += 3
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_top_level_suite_colon(text: str) -> int:
    """Find first `:` at bracket depth 0 outside strings/comments, or 0 for decorators, or -1."""
    s = text.lstrip()
    if s.startswith("@"):
        return 0
    n = len(text)
    i = 0
    depth = 0
    in_str: str | None = None
    escape = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if escape:
            escape = False
            i += 1
            continue
        if in_str is not None:
            if ch == "\\":
                escape = True
                i += 1
                continue
            if len(in_str) == 3 and text[i : i + 3] == in_str:
                in_str = None
                i += 3
                continue
            if len(in_str) == 1 and ch == in_str:
                in_str = None
            i += 1
            continue
        if (ch == "/" and nxt == "/") or ch == "#":
            nl = text.find("\n", i)
            if nl < 0:
                break
            i = nl + 1
            continue
        if ch == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                break
            i = end + 2
            continue
        if text[i : i + 3] in ('"""', "'''"):
            in_str = text[i : i + 3]
            i += 3
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            i += 1
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0:
            return i
        i += 1
    return -1


def _format_repl_syntax_error(exc: SyntaxError, normalized_src: str, raw_src: str) -> SyntaxError:
    line_no = exc.lineno or 1
    src_lines = normalized_src.splitlines()
    bad_line = src_lines[line_no - 1].strip() if 1 <= line_no <= len(src_lines) else normalized_src.strip()
    msg = exc.msg or "invalid syntax"
    if re.search(r"\b(?:try|catch|finally|if|else|for|while|switch)\b[^{;\n]*\{", raw_src):
        hint = (
            f"{msg} (line {line_no}: {bad_line!r}) — cua_repl executes Python control flow "
            "(`try:/except:`, `if:/else:`, `for:`) with indentation rather than JS `{ ... }` blocks"
        )
    else:
        hint = f"{msg} (line {line_no}: {bad_line!r})"
    return SyntaxError(hint, (exc.filename or "<repl>", line_no, exc.offset, exc.text))


def format_agent_tabs_report(report: dict[str, Any]) -> str:
    c = report["counts"]
    lines = [
        f'# agent tabs total={c["total"]} windows={c["windows"]} groups={c["groups"]} human={c["human"]} '
        f'agent={c["agent"]} active={c["active"]} idle={c["idle"]} orphaned={c["orphaned"]} keep={c["keep"]} '
        f'reapable={c["reapable"]} idle_or_orphaned={report["idleOrOrphanedPct"]}% ttl={report["idleTtlSec"]}s'
    ]
    for t in report["tabs"]:
        flags = " ".join(
            f for f, on in (("keep", t["keep"]), ("touched", t["userTouched"]), ("reapable", t["reapable"])) if on
        )
        item_tag = f" item={t['orcaItem']}" if t.get("orcaItem") else ""
        lines.append(
            f'@tab id={t["tabId"]} win={t["windowId"]} group="{t["groupTitle"]}" status={t["status"]}{item_tag} '
            f'idle={t["idleSec"]}s owner_pid={t["ownerPid"]} alive={t["ownerAlive"]} '
            f'{t["url"]}' + (f" protected={t['protectedReason']}" if t["protectedReason"] else "") + (f" [{flags}]" if flags else "")
        )
    if "reaped" in report:
        verb = "would_close" if report.get("dryRun") else "closed"
        lines.append(f'# cleanup {verb}={len(report["reaped"])} skipped={len(report["skipped"])}')
        lines.extend(f'@{verb} id={r["tabId"]} {r["url"]}' for r in report["reaped"])
        lines.extend(f'@skipped id={r.get("tabId")} reason={r.get("reason")}' for r in report["skipped"])
    return "\n".join(lines)


class FasterMacUseRuntime:
    def __init__(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import threading

        self._is_mcp_stdio = len(sys.argv) >= 2 and sys.argv[1] in ("mcp", "--mcp")
        self._threading = threading
        self._global_lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="fmu-agent")
        self.mac = MacNativeEngine(in_daemon=True)
        self.browser = BrowserEngine()
        self.browser._on_tabs_pruned = self._prune_closed_tab_handles
        self.bounds_agents: set[str] = set()
        self.mac.bounds_agents = self.browser.bounds_agents = self.bounds_agents
        self._agents: dict[str, AgentSession] = {}
        self._seen_hosts: set[tuple[int, int]] = set()
        self._site_warm_tabs: dict[str, tuple[Any, float]] = {}
        default_sess = self._get_agent_session("default")
        self.cua = default_sess.cua
        self.context_tracker = default_sess.context_tracker
        self._repl_env = default_sess.repl_env

    def _get_agent_session(self, agent_id: str = "default") -> AgentSession:
        key = str(agent_id or "default").strip() or "default"
        with self._global_lock:
            if key not in self._agents:
                cua_ns = CuaNamespace(self, agent_id=key)
                tracker = ContextWindowTracker()
                env: dict[str, Any] = {"cua": cua_ns}
                self._agents[key] = AgentSession(
                    agent_id=key,
                    cua=cua_ns,
                    context_tracker=tracker,
                    repl_env=env,
                    lock=self._threading.RLock(),
                )
            return self._agents[key]

    def get_cursors(self) -> str:
        web_cursors = dict(self.browser.cursors)
        mac_lines: list[str] = []
        try:
            mac_raw = self.mac.execute({"getCursors": True})
            mac_lines = [line for line in mac_raw.splitlines() if line.startswith("@cursor ")]
        except (OSError, RuntimeError, TimeoutError):
            mac_lines = []
        out_lines: list[str] = []
        for aid in sorted(web_cursors.keys()):
            c = web_cursors[aid]
            out_lines.append(
                f'@cursor agent="{c["agent"]}" surface=web tab="{c["target"]}" '
                f'group="{c["group"]}" uid={c["uid"]} pos=({c["x"]},{c["y"]}) op={c["op"]}'
            )
        out_lines.extend(mac_lines)
        return f"# cursors count={len(out_lines)}\n" + "\n".join(out_lines)

    def _split_depth0_lines(self, code: str) -> list[tuple[str, str]]:
        """Split code on newlines at bracket depth 0 outside strings & comments, preserving leading indentation."""
        lines: list[tuple[str, str]] = []
        buf: list[str] = []
        in_str: str | None = None
        in_line_comment = False
        in_block_comment = False
        escape = False
        depth = 0
        i = 0
        n = len(code)

        def _flush_buf() -> None:
            raw = "".join(buf)
            buf.clear()
            lstripped = raw.lstrip(" \t")
            stripped = lstripped.strip()
            if stripped:
                indent = raw[: len(raw) - len(lstripped)]
                lines.append((indent, stripped))

        while i < n:
            ch = code[i]
            nxt = code[i + 1] if i + 1 < n else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                    if depth == 0:
                        _flush_buf()
                    else:
                        buf.append("\n")
                i += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    buf.append(" ")
                    i += 2
                else:
                    i += 1
                continue
            if escape:
                buf.append(ch)
                escape = False
                i += 1
                continue
            if in_str is not None:
                if ch == "\\":
                    buf.append(ch)
                    escape = True
                    i += 1
                    continue
                if len(in_str) == 3 and code[i : i + 3] == in_str:
                    buf.append(in_str)
                    in_str = None
                    i += 3
                    continue
                if len(in_str) == 1 and ch == in_str:
                    in_str = None
                buf.append(ch)
                i += 1
                continue
            if (ch == "/" and nxt == "/") or ch == "#":
                in_line_comment = True
                i += 2 if ch == "/" else 1
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if code[i : i + 3] in ('"""', "'''"):
                in_str = code[i : i + 3]
                buf.append(in_str)
                i += 3
                continue
            if ch in ('"', "'", "`"):
                in_str = ch
                buf.append(ch)
                i += 1
                continue
            if ch in ("(", "{", "["):
                depth += 1
            elif ch in (")", "}", "]"):
                depth = max(0, depth - 1)
            if ch == "\n" and depth == 0:
                _flush_buf()
            else:
                buf.append(ch)
            i += 1
        _flush_buf()
        return lines

    def _split_semicolons(self, text: str) -> list[str]:
        """Split a single logical line on `;` at bracket depth 0 outside strings & comments."""
        parts: list[str] = []
        buf: list[str] = []
        in_str: str | None = None
        escape = False
        depth = 0
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            nxt = text[i + 1] if i + 1 < n else ""
            if escape:
                buf.append(ch)
                escape = False
                i += 1
                continue
            if in_str is not None:
                if ch == "\\":
                    buf.append(ch)
                    escape = True
                    i += 1
                    continue
                if len(in_str) == 3 and text[i : i + 3] == in_str:
                    buf.append(in_str)
                    in_str = None
                    i += 3
                    continue
                if len(in_str) == 1 and ch == in_str:
                    in_str = None
                buf.append(ch)
                i += 1
                continue
            if (ch == "/" and nxt == "/") or ch == "#":
                nl = text.find("\n", i)
                if nl < 0:
                    break
                if depth > 0:
                    buf.append("\n")
                i = nl + 1
                continue
            if ch == "/" and nxt == "*":
                end = text.find("*/", i + 2)
                if end < 0:
                    break
                buf.append(" ")
                i = end + 2
                continue
            if text[i : i + 3] in ('"""', "'''"):
                in_str = text[i : i + 3]
                buf.append(in_str)
                i += 3
                continue
            if ch in ('"', "'", "`"):
                in_str = ch
                buf.append(ch)
                i += 1
                continue
            if ch in ("(", "{", "["):
                depth += 1
            elif ch in (")", "}", "]"):
                depth = max(0, depth - 1)
            if ch == ";" and depth == 0:
                s = "".join(buf).strip()
                if s:
                    parts.append(s)
                buf = []
            else:
                buf.append(ch)
            i += 1
        tail = "".join(buf).strip()
        if tail:
            parts.append(tail)
        return parts

    def _split_statements(self, code: str) -> list[str]:
        stmts: list[str] = []
        for _indent, line_text in self._split_depth0_lines(code):
            stmts.extend(self._split_semicolons(line_text))
        return stmts

    @staticmethod
    def _is_py_block_header(text: str) -> bool:
        return bool(_PY_BLOCK_KW_RE.match(text) and _find_top_level_suite_colon(text) >= 0)

    @staticmethod
    def _is_py_continuation(text: str) -> bool:
        return bool(_PY_CONT_KW_RE.match(text) and _find_top_level_suite_colon(text) >= 0)

    def _group_repl_chunks(self, code: str) -> list[tuple[str, Any]]:
        """Group REPL code into flat `stmt` items, indented `py_block` suites, and `js_try` blocks."""
        raw_lines = self._split_depth0_lines(code)
        chunks: list[tuple[str, Any]] = []
        i = 0
        n = len(raw_lines)
        while i < n:
            indent_str, text = raw_lines[i]
            if re.match(r"^try\s*\{", text):
                combined = [text]
                base_ind = len(indent_str.expandtabs(4))
                i += 1
                while i < n:
                    n_ind_str, n_text = raw_lines[i]
                    if len(n_ind_str.expandtabs(4)) == base_ind and re.match(r"^(?:catch|finally)\b", n_text):
                        combined.append(n_text)
                        i += 1
                    else:
                        break
                chunks.append(("js_try", "\n".join(combined)))
                continue
            if self._is_py_block_header(text):
                base_ind = len(indent_str.expandtabs(4))
                block_lines: list[tuple[str, str]] = [(indent_str, text)]
                expect_block = text.lstrip().startswith("@")
                i += 1
                while i < n:
                    n_ind_str, n_text = raw_lines[i]
                    n_ind = len(n_ind_str.expandtabs(4))
                    if n_ind > base_ind:
                        block_lines.append((n_ind_str, n_text))
                        expect_block = expect_block and n_text.lstrip().startswith("@")
                        i += 1
                    elif n_ind == base_ind and (
                        self._is_py_continuation(n_text)
                        or (expect_block and self._is_py_block_header(n_text))
                    ):
                        block_lines.append((n_ind_str, n_text))
                        expect_block = n_text.lstrip().startswith("@")
                        i += 1
                    else:
                        break
                chunks.append(("py_block", block_lines))
                continue
            for sub in self._split_semicolons(text):
                chunks.append(("stmt", sub))
            i += 1
        return chunks

    def _normalize_inline_py_stmt(self, text: str) -> str:
        """Normalize one non-header statement inside a Python suite, desugaring JS destructuring if needed."""
        subs = self._split_semicolons(text)
        out_subs: list[str] = []
        for sub in subs:
            norm = self._normalize_js_stmt(sub)
            if not norm:
                continue
            destr_m = re.match(r"^__OBJ_DESTR__([a-zA-Z0-9_,]+)__\s*=\s*(.+)$", norm, re.DOTALL)
            if destr_m:
                keys = [k for k in destr_m.group(1).split(",") if k]
                rhs = destr_m.group(2).strip()
                keys_args = ", ".join(json.dumps(k) for k in keys)
                lhs = f"{keys[0]}," if len(keys) == 1 else ", ".join(keys)
                norm = f"{lhs} = _fmu_destr({rhs}, {keys_args})"
            out_subs.append(norm)
        return "; ".join(out_subs)

    def _normalize_py_block(self, block_lines: list[tuple[str, str]]) -> str:
        """Normalize each line inside an indented Python compound block while preserving indentation."""
        out_lines: list[str] = []
        for indent_str, text in block_lines:
            if text.startswith("@"):
                norm = self._normalize_js_stmt(text)
                if norm:
                    out_lines.append(f"{indent_str}{norm}")
                continue
            if _PY_BLOCK_KW_RE.match(text):
                colon_idx = _find_top_level_suite_colon(text)
                if colon_idx >= 0:
                    head = text[: colon_idx + 1]
                    tail = text[colon_idx + 1 :].strip()
                    norm_head = self._normalize_js_stmt(head)
                    if tail:
                        norm_tail = self._normalize_inline_py_stmt(tail)
                        out_lines.append(f"{indent_str}{norm_head} {norm_tail}".rstrip())
                    else:
                        out_lines.append(f"{indent_str}{norm_head}")
                    continue
            norm_line = self._normalize_inline_py_stmt(text)
            if norm_line:
                out_lines.append(f"{indent_str}{norm_line}")
        return textwrap.dedent("\n".join(out_lines))

    def _chunks_to_py_lines(self, code: str) -> list[str]:
        """Convert arbitrary JS/Python REPL code into valid Python lines for embedding in a suite."""
        py_lines: list[str] = []
        for kind, payload in self._group_repl_chunks(code):
            if kind == "js_try":
                transpiled = self._transpile_js_try_block(payload)
                if transpiled is None:
                    py_lines.append(self._normalize_js_stmt(payload))
                else:
                    py_lines.extend(transpiled.splitlines())
            elif kind == "py_block":
                norm_block = self._normalize_py_block(payload)
                if norm_block:
                    py_lines.extend(norm_block.splitlines())
            else:
                norm_stmt = self._normalize_inline_py_stmt(payload)
                if norm_stmt:
                    py_lines.append(norm_stmt)
        return py_lines

    def _transpile_js_try_block(self, text: str) -> str | None:
        """Transpile JS `try { ... } catch (e) { ... } [finally { ... }]` into Python `try:/except:/finally:`."""
        m = re.match(r"^try\s*\{", text)
        if not m:
            return None
        try_open = m.end() - 1
        try_close = _scan_balanced_block(text, try_open, "{", "}")
        if try_close < 0:
            return None
        try_body = text[try_open + 1 : try_close]
        pos = try_close + 1
        n = len(text)
        while pos < n and text[pos].isspace():
            pos += 1

        catch_clause: tuple[str | None, str] | None = None
        if re.match(r"catch\b", text[pos:]):
            pos += 5
            while pos < n and text[pos].isspace():
                pos += 1
            err_name: str | None = None
            if pos < n and text[pos] == "(":
                p_close = _scan_balanced_block(text, pos, "(", ")")
                if p_close < 0:
                    return None
                raw_err = text[pos + 1 : p_close].strip()
                if raw_err:
                    if not re.fullmatch(r"[a-zA-Z_]\w*", raw_err):
                        return None
                    err_name = raw_err
                pos = p_close + 1
                while pos < n and text[pos].isspace():
                    pos += 1
            if pos >= n or text[pos] != "{":
                return None
            c_close = _scan_balanced_block(text, pos, "{", "}")
            if c_close < 0:
                return None
            catch_clause = (err_name, text[pos + 1 : c_close])
            pos = c_close + 1
            while pos < n and text[pos].isspace():
                pos += 1

        finally_body: str | None = None
        if re.match(r"finally\b", text[pos:]):
            pos += 7
            while pos < n and text[pos].isspace():
                pos += 1
            if pos >= n or text[pos] != "{":
                return None
            f_close = _scan_balanced_block(text, pos, "{", "}")
            if f_close < 0:
                return None
            finally_body = text[pos + 1 : f_close]
            pos = f_close + 1

        if (catch_clause is None and finally_body is None) or text[pos:].strip().rstrip(";"):
            return None

        def _render_suite(body_src: str) -> list[str]:
            lines = self._chunks_to_py_lines(textwrap.dedent(body_src))
            return [f"    {ln}" for ln in lines] if lines else ["    pass"]

        out = ["try:"]
        out.extend(_render_suite(try_body))
        if catch_clause is not None:
            err_var, catch_src = catch_clause
            out.append(f"except Exception as {err_var}:" if err_var else "except Exception:")
            out.extend(_render_suite(catch_src))
        if finally_body is not None:
            out.append("finally:")
            out.extend(_render_suite(finally_body))
        return "\n".join(out)

    def _transpile_template_literal(self, raw_bt: str) -> str:
        content = raw_bt[1:-1]
        parts: list[str] = []
        lit_buf: list[str] = []
        has_interp = False
        i = 0
        n = len(content)
        while i < n:
            ch = content[i]
            if ch == "\\" and i + 1 < n:
                nxt = content[i + 1]
                esc_map = {"`": "`", "$": "$", "\\": "\\", "n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"'}
                lit_buf.append(esc_map.get(nxt, "\\" + nxt))
                i += 2
                continue
            if ch == "$" and i + 1 < n and content[i + 1] == "{":
                depth = 1
                k = i + 2
                in_q: str | None = None
                esc = False
                while k < n and depth > 0:
                    c2 = content[k]
                    if esc:
                        esc = False
                        k += 1
                        continue
                    if in_q:
                        if c2 == "\\":
                            esc = True
                        elif c2 == in_q:
                            in_q = None
                        k += 1
                        continue
                    if c2 in ("'", '"', "`"):
                        in_q = c2
                    elif c2 == "{":
                        depth += 1
                    elif c2 == "}":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                if depth == 0:
                    has_interp = True
                    if lit_buf:
                        parts.append(json.dumps("".join(lit_buf), ensure_ascii=False))
                        lit_buf = []
                    expr_py = self._normalize_js_stmt(content[i + 2 : k])
                    parts.append(f"str({expr_py})")
                    i = k + 1
                    continue
            lit_buf.append(ch)
            i += 1
        if not has_interp:
            return json.dumps("".join(lit_buf), ensure_ascii=False)
        if lit_buf:
            parts.append(json.dumps("".join(lit_buf), ensure_ascii=False))
        if not parts:
            return '""'
        if len(parts) == 1:
            return parts[0]
        return "(" + " + ".join(parts) + ")"

    def _normalize_js_stmt(self, stmt: str) -> str:
        literals: dict[str, str] = {}

        def _save_str_or_strip_comment(m: re.Match[str]) -> str:
            raw_s = m.group(0)
            if raw_s.startswith("/*"):
                return " "
            if raw_s.startswith(("//", "#")):
                return ""
            if raw_s.startswith("`") and raw_s.endswith("`"):
                raw_s = self._transpile_template_literal(raw_s)
            elif not raw_s.startswith(('"""', "'''")) and ("\n" in raw_s or "\r" in raw_s):
                raw_s = re.sub(r"\\\r?\n", "", raw_s)
                raw_s = raw_s.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\r")
            key = f"__STR_{len(literals)}__"
            literals[key] = raw_s
            return key

        masked = re.sub(
            r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:\\[\s\S]|[^"\\])*"|\'(?:\\[\s\S]|[^\'\\])*\'|`(?:\\[\s\S]|[^`\\])*`|/\*[\s\S]*?\*/|//[^\n]*|#[^\n]*',
            _save_str_or_strip_comment,
            stmt,
        ).strip()
        if not masked:
            return ""
        masked = re.sub(r"\s+", " ", masked).strip()
        masked = re.sub(r"^(?:let|const|var)\s+", "", masked)
        masked = re.sub(r"\bawait\s+", "", masked)
        masked = masked.replace("!==", "!=").replace("===", "==")
        masked = re.sub(r"!(?!=)\s*", " not ", masked)
        masked = masked.replace("&&", " and ").replace("||", " or ")
        masked = re.sub(r"\btrue\b", "True", masked)
        masked = re.sub(r"\bfalse\b", "False", masked)
        masked = re.sub(r"\bnull\b", "None", masked)
        masked = re.sub(r"\bundefined\b", "None", masked)
        obj_destr_m = re.match(
            r"^\{\s*([a-zA-Z_]\w*(?:\s*,\s*[a-zA-Z_]\w*)*)\s*\}\s*=\s*(?!=)(.+)$",
            masked,
        )
        if obj_destr_m:
            keys_csv = ",".join(k.strip() for k in obj_destr_m.group(1).split(",") if k.strip())
            rhs_norm = _rewrite_braces(obj_destr_m.group(2).strip())
            masked = f"__OBJ_DESTR__{keys_csv}__ = {rhs_norm}"
        else:
            masked = _rewrite_braces(masked)
        masked = _rewrite_value_evals(masked)
        masked = _rewrite_js_methods(masked)
        masked = _rewrite_js_length(masked)
        return re.sub(r"__STR_\d+__", lambda m: literals.get(m[0], m[0]), masked).strip()

    def execute_repl_code(self, code: str, agent_id: str = "default") -> str:
        from fmu.telemetry import _telemetry_ctx, reset_telemetry_context, set_telemetry_context

        sess = self._get_agent_session(agent_id)
        with sess.lock, _tab_request(self.browser):
            outer_ep = getattr(_telemetry_ctx, "entrypoint", None)
            outer_bid = getattr(_telemetry_ctx, "batch_id", None)
            bid = outer_bid or f"repl-{int(time.time() * 1000) % 1_000_000_000:x}"
            prev_ctx = set_telemetry_context(entrypoint=outer_ep or "repl", batch_id=bid)
            prepared_code = _quote_raw_eval_callbacks(textwrap.dedent(code))
            raw_chunks = self._group_repl_chunks(prepared_code)
            exec_items: list[tuple[str, str, str]] = []
            for kind, payload in raw_chunks:
                if kind == "js_try":
                    transpiled = self._transpile_js_try_block(payload)
                    if transpiled is not None:
                        exec_items.append(("block", transpiled, payload))
                    else:
                        norm = self._normalize_js_stmt(payload)
                        if norm:
                            exec_items.append(("stmt", norm, payload))
                elif kind == "py_block":
                    norm_block = self._normalize_py_block(payload)
                    if norm_block:
                        raw_block = "\n".join(f"{ind}{txt}" for ind, txt in payload)
                        exec_items.append(("block", norm_block, raw_block))
                else:
                    norm = self._normalize_js_stmt(payload)
                    if norm:
                        exec_items.append(("stmt", norm, payload))

            outputs: list[str] = []
            last_handle: AppHandle | TabHandle | None = None
            console = _ConsoleProxy(outputs)
            sess.repl_env["__builtins__"] = _REPL_SAFE_BUILTINS
            default_print = console.log
            sess.repl_env["print"] = default_print
            sess.repl_env["console"] = console
            sess.repl_env["JSON"] = _JSON_PROXY
            sess.repl_env.setdefault("json", json)
            sess.active_outputs = outputs
            sess.defer_handle_init = len(exec_items) > 1
            fresh_before = {
                id(h)
                for h in sess.cua.handles.values()
                if isinstance(h, (AppHandle, TabHandle))
            }
            _consumes_pending_re = re.compile(
                r"\.(?:dryRun|guide|evalValue|evaluateValue|evaluate_value|textValue|prepareAutofill|prepare_autofill|autofillPlan|autofill_plan|extractFormMetadata|extract_form_metadata)\s*\("
            )

            def _emit_expr_val(val: Any) -> None:
                nonlocal last_handle
                if isinstance(val, (AppHandle, TabHandle)):
                    if last_handle is not None and last_handle is not val and last_handle.has_pending():
                        outputs.append(last_handle.flush())
                    last_handle = val
                elif isinstance(val, str):
                    outputs.append(val)
                elif val is not None:
                    try:
                        outputs.append(json.dumps(val, ensure_ascii=False))
                    except Exception:
                        outputs.append(str(val))

            try:
                consumed = 0
                for index, (kind, item_src, raw_src) in enumerate(exec_items):
                    if index < consumed:
                        continue
                    stmt_allows_stopped = is_standalone_stop_control_code(item_src, allow_stop=True)
                    if not stmt_allows_stopped and is_user_stopped():
                        return USER_STOPPED_ERROR

                    if ".textValue(" in item_src and index + 1 < len(exec_items):
                        reads = _text_run(exec_items, index, sess.repl_env, default_print)
                        if reads:
                            consumed = index + len(reads)
                            for printed, value in reads:
                                (console.log if printed else _emit_expr_val)(value)
                            if is_user_stopped():
                                return USER_STOPPED_ERROR
                            continue

                    if kind == "block":
                        try:
                            tree = ast.parse(item_src, mode="exec")
                            tree = _TopLevelReturnRewriter().visit(tree)
                            ast.fix_missing_locations(tree)
                            tail_expr: ast.Expression | None = None
                            if tree.body and isinstance(tree.body[-1], ast.Expr):
                                tail_expr = ast.Expression(body=tree.body[-1].value)
                                ast.fix_missing_locations(tail_expr)
                                tree = ast.Module(body=tree.body[:-1], type_ignores=[])
                            exec_code = compile(tree, "<repl>", "exec")
                            tail_code = compile(tail_expr, "<repl>", "eval") if tail_expr is not None else None
                        except SyntaxError as exc:
                            raise _format_repl_syntax_error(exc, item_src, raw_src) from exc
                        try:
                            if tree.body:
                                exec(exec_code, sess.repl_env)
                            if tail_code is not None:
                                _emit_expr_val(eval(tail_code, sess.repl_env))
                        except _FmuReplReturn as ret:
                            val = ret.value
                            if isinstance(val, (AppHandle, TabHandle)):
                                outputs.append(val.flush())
                                last_handle = None
                            elif val is not None:
                                outputs.append(str(val))
                            break
                        if not stmt_allows_stopped and is_user_stopped():
                            return USER_STOPPED_ERROR
                        continue

                    stmt = item_src
                    obj_destr_exec = re.match(r"^__OBJ_DESTR__([a-zA-Z0-9_,]+)__\s*=\s*(.+)$", stmt, re.DOTALL)
                    tuple_assign_m = (
                        None
                        if obj_destr_exec
                        else re.match(
                            r"^([\[\(]?[a-zA-Z_]\w*(?:\s*,\s*[a-zA-Z_]\w*)+[\]\)]?)\s*=\s*(?!=)(.+)$",
                            stmt,
                            re.DOTALL,
                        )
                    )
                    assign_m = (
                        None
                        if (obj_destr_exec or tuple_assign_m)
                        else re.match(r"^([a-zA-Z_]\w*)\s*=\s*(?!=)(.+)$", stmt, re.DOTALL)
                    )
                    try:
                        if obj_destr_exec:
                            keys = [k for k in obj_destr_exec.group(1).split(",") if k]
                            rhs = obj_destr_exec.group(2).strip()
                            if last_handle is not None and last_handle.has_pending() and not _consumes_pending_re.search(rhs):
                                outputs.append(last_handle.flush())
                                if is_user_stopped():
                                    return USER_STOPPED_ERROR
                            val = eval(rhs, sess.repl_env)
                            for k in keys:
                                sess.repl_env[k] = val.get(k) if isinstance(val, dict) else getattr(val, k, None)
                        elif tuple_assign_m and not stmt.startswith(("if ", "assert ", "return ")):
                            raw_lhs = tuple_assign_m.group(1).strip().lstrip("[(").rstrip("])")
                            names = [n.strip() for n in raw_lhs.split(",") if n.strip()]
                            rhs = tuple_assign_m.group(2).strip()
                            if last_handle is not None and last_handle.has_pending() and not _consumes_pending_re.search(rhs):
                                outputs.append(last_handle.flush())
                                if is_user_stopped():
                                    return USER_STOPPED_ERROR
                            val = list(eval(rhs, sess.repl_env))
                            for idx_n, nm in enumerate(names):
                                sess.repl_env[nm] = val[idx_n] if idx_n < len(val) else None
                        elif assign_m and not stmt.startswith(("if ", "assert ", "return ")):
                            var_name = assign_m.group(1)
                            rhs = assign_m.group(2).strip()
                            if last_handle is not None and last_handle.has_pending() and not _consumes_pending_re.search(rhs):
                                outputs.append(last_handle.flush())
                                if is_user_stopped():
                                    return USER_STOPPED_ERROR
                            exec(stmt, sess.repl_env)
                            val = sess.repl_env[var_name]
                            if isinstance(val, (AppHandle, TabHandle)):
                                last_handle = val
                                if len(exec_items) == 1:
                                    val._fresh = False
                                    outputs.append(val.initial_state)
                        elif stmt.startswith("return "):
                            ret_expr = stmt[7:].strip()
                            if last_handle is not None and last_handle.has_pending() and not _consumes_pending_re.search(ret_expr):
                                outputs.append(last_handle.flush())
                                if is_user_stopped():
                                    return USER_STOPPED_ERROR
                            val = eval(ret_expr, sess.repl_env)
                            if isinstance(val, (AppHandle, TabHandle)):
                                outputs.append(val.flush())
                                last_handle = None
                            elif val is not None:
                                outputs.append(str(val))
                            break
                        else:
                            stmt_tree = ast.parse(stmt, mode="exec")
                            if len(stmt_tree.body) == 1 and isinstance(stmt_tree.body[0], ast.Expr):
                                expr_node = ast.Expression(body=stmt_tree.body[0].value)
                                ast.fix_missing_locations(expr_node)
                                _emit_expr_val(eval(compile(expr_node, "<repl>", "eval"), sess.repl_env))
                            elif stmt_tree.body:
                                if last_handle is not None and last_handle.has_pending():
                                    outputs.append(last_handle.flush())
                                    if is_user_stopped():
                                        return USER_STOPPED_ERROR
                                stmt_tree = _TopLevelReturnRewriter().visit(stmt_tree)
                                ast.fix_missing_locations(stmt_tree)
                                try:
                                    exec(compile(stmt_tree, "<repl>", "exec"), sess.repl_env)
                                except _FmuReplReturn as ret:
                                    val = ret.value
                                    if isinstance(val, (AppHandle, TabHandle)):
                                        outputs.append(val.flush())
                                        last_handle = None
                                    elif val is not None:
                                        outputs.append(str(val))
                                    break
                    except SyntaxError as exc:
                        raise _format_repl_syntax_error(exc, stmt, raw_src) from exc
                    if not stmt_allows_stopped and is_user_stopped():
                        return USER_STOPPED_ERROR

                if last_handle is not None and last_handle.has_pending():
                    if is_user_stopped():
                        return USER_STOPPED_ERROR
                    outputs.append(last_handle.flush())
                for h in list(sess.cua.handles.values()):
                    if isinstance(h, (AppHandle, TabHandle)) and h.has_pending():
                        if is_user_stopped():
                            return USER_STOPPED_ERROR
                        outputs.append(h.flush())
                for h in list(sess.cua.handles.values()):
                    if isinstance(h, (AppHandle, TabHandle)) and getattr(h, "_uninitialized", False):
                        if is_user_stopped():
                            return USER_STOPPED_ERROR
                        h._ensure_initialized()
                if last_handle is not None and not outputs and last_handle._fresh:
                    last_handle._fresh = False
                    outputs.append(last_handle.initial_state)
                elif not outputs and isinstance(last_handle, AppHandle):
                    outputs.append(last_handle.flush())
                elif not outputs:
                    for h in list(sess.cua.handles.values()):
                        if isinstance(h, (AppHandle, TabHandle)) and id(h) not in fresh_before and h._fresh:
                            h._fresh = False
                            outputs.append(h.initial_state)
            finally:
                sess.active_outputs = None
                sess.defer_handle_init = False
                reset_telemetry_context(prev_ctx)

            from fmu.autofill_broker import HANDLE
            result = HANDLE.sub("[redacted]", "\n".join(outputs).strip())
            sess.context_tracker.record_turn("repl", result)
            return result

    def execute_parallel(self, tasks: list[dict[str, Any]]) -> str:
        from fmu.telemetry import reset_telemetry_context, set_telemetry_context

        if is_user_stopped():
            return USER_STOPPED_ERROR
        if not tasks:
            return "# parallel tasks=0"
        par_bid = f"par-{int(time.time() * 1000) % 1_000_000_000:x}"
        notify_menubar_status(
            "working",
            surface="parallel",
            target=f"{len(tasks)} agents",
            op="swarm",
            agent="parallel",
            step_count=len(tasks),
        )

        def _run_subtask(sub_payload: dict[str, Any]) -> str:
            prev_c = set_telemetry_context(entrypoint="parallel", batch_id=par_bid)
            try:
                return self.execute(sub_payload)
            finally:
                reset_telemetry_context(prev_c)

        try:
            futures = []
            for idx, sub_req in enumerate(tasks):
                req_copy = dict(sub_req)
                if not req_copy.get("agent") and not req_copy.get("cursor"):
                    req_copy["agent"] = f"agent-{idx + 1}"
                futures.append((req_copy["agent"], self._pool.submit(copy_context().run, _run_subtask, req_copy)))
            parts: list[str] = []
            for aid, fut in futures:
                try:
                    res = fut.result()
                except Exception as exc:
                    res = f"! error: {type(exc).__name__}: {exc}"
                parts.append(f"=== [{aid}] ===\n{res}")
            return "\n".join(parts)
        finally:
            notify_menubar_status(
                "done",
                surface="parallel",
                target=f"{len(tasks)} agents",
                op="swarm",
                agent="parallel",
            )

    def _close_warm_site_tabs(self, *, max_age: float | None = 60.0, timeout_s: float | None = None) -> None:
        if timeout_s == 0.0 and max_age is None:
            with self._global_lock:
                self._site_warm_tabs.clear()
            return

        def inspect_and_close() -> None:
            now = time.monotonic()
            with self._global_lock:
                expired: list[tuple[str, Any]] = []
                for dom, (handle, ts) in list(self._site_warm_tabs.items()):
                    alive = self.browser._is_session_alive(
                        self.browser._tabs.get(getattr(handle, "tab_id", ""))
                    )
                    if not alive or max_age is None or (now - ts) >= max_age:
                        self._site_warm_tabs.pop(dom, None)
                        if alive:
                            expired.append((dom, handle))
                while len(self._site_warm_tabs) > 4:
                    oldest_dom = min(self._site_warm_tabs, key=lambda k: self._site_warm_tabs[k][1])
                    handle, _ = self._site_warm_tabs.pop(oldest_dom)
                    expired.append((oldest_dom, handle))
            for _dom, handle in expired:
                try:
                    handle.close()
                except (OSError, RuntimeError, ValueError):
                    pass

        if timeout_s is None:
            inspect_and_close()
            return
        import threading

        task = threading.Thread(target=inspect_and_close, name="fmu-warm-tab-close", daemon=True)
        task.start()
        task.join(timeout=max(0.0, float(timeout_s)))

    def _lazy_site_tab_fetch(self, domain: str, url: str, opts: dict[str, Any]) -> dict[str, Any]:
        """Reuse a warm per-host background Agent tab for T3 page_fetch without leaking tabs."""
        self._close_warm_site_tabs(max_age=60.0)
        existing = self.browser._find_session_for_tab_or_domain(domain)
        if existing is not None:
            with self._global_lock:
                if domain in self._site_warm_tabs:
                    self._site_warm_tabs[domain] = (self._site_warm_tabs[domain][0], time.monotonic())
            return self.browser.tab_fetch(domain, url, opts)
        target = urlparse(url)
        origin = f"{target.scheme}://{target.netloc}"
        handle = self._get_agent_session("default").cua.createBrowserTab(
            "chrome",
            origin + "/",
            {"sessionLabel": "Agent", "ephemeral": True, "reuseExisting": True},
        )
        with self._global_lock:
            self._site_warm_tabs[domain] = (handle, time.monotonic())
        self._close_warm_site_tabs(max_age=60.0)
        return self.browser.tab_fetch(domain, url, opts)

    def _route_webmcp_fallback(self, url: str, goal: str, call_args: dict[str, Any]) -> dict[str, Any]:
        """Rung 3 WebMCP fallback over an already-attached tab for `url`."""
        if not goal or self.browser._find_session_for_tab_or_domain(url) is None:
            return {"ok": False, "error": "no_live_webmcp_tab"}
        listed = self.browser.webmcp_op("list", url=url)
        tools = [t for t in (listed.get("tools") or []) if isinstance(t, dict) and t.get("name")]
        if not tools:
            return {"ok": False, "error": "no_webmcp_tools"}
        goal_l = goal.lower()
        chosen = next((t for t in tools if str(t["name"]).lower() == goal_l), None) or next(
            (t for t in tools if any(tok in str(t["name"]).lower() or tok in str(t.get("description") or "").lower() for tok in goal_l.split() if len(tok) > 2)),
            None,
        )
        if chosen is None:
            return {"ok": False, "error": "no_matching_webmcp_tool"}
        inv = self.browser.webmcp_op("invoke", url=url, name=str(chosen["name"]), args=call_args)
        return {"ok": bool(inv.get("ok")), "tool": chosen["name"], "data": inv.get("result"), "error": inv.get("error", "")}

    def _route_browser_fallback(self, target: str, goal: str, call_args: dict[str, Any]) -> dict[str, Any]:
        """Rung 4 background Chrome CUA fallback with guaranteed ephemeral tab cleanup."""
        sess = self.browser.create_tab(target, mode="chrome", session_name="Agent", reuse_existing=False)
        try:
            obs = "article" if ("article" in goal.lower() or "read" in goal.lower()) else "snapshot"
            req: dict[str, Any] = {"tab": sess.tab_id, "steps": []}
            if obs == "article":
                req["observe"] = "article"
            text = self.browser.execute_batch(req)
            return {"ok": True, "url": sess.last_url, "observe": obs, "data": text}
        finally:
            self.browser.close_tab(sess.tab_id, force=True)

    def _handle_headlessify_request(self, spec: Any) -> str:
        from fmu.headlessify import (
            load_adapter,
            normalize_domain,
            probe_and_verify_action,
            save_adapter,
            synthesize_actions_from_trace,
        )

        if not isinstance(spec, dict):
            return json.dumps({"ok": False, "error": "headlessify payload must be a JSON object"})
        op = str(spec.get("op") or "suggest").strip().lower()

        if op == "probe":
            action_spec = spec.get("actionSpec") if isinstance(spec.get("actionSpec"), dict) else None
            spec_req = action_spec.get("request") if isinstance(action_spec, dict) and isinstance(action_spec.get("request"), dict) else {}
            url = str(spec.get("url") or spec_req.get("url") or "").strip()
            dom = normalize_domain(spec.get("domain") or url)
            if not url:
                return json.dumps({"ok": False, "error": "headlessify probe requires 'url'"})
            if action_spec is not None:
                from fmu.site_compiler import probe_site
                return json.dumps(probe_site({**spec, "domain": dom, "url": url}, self.browser.bg_fetch, self._lazy_site_tab_fetch), ensure_ascii=False, indent=2)
            probe_event = {
                "url": url,
                "method": str(spec.get("method") or "GET").upper(),
                "status": 200,
                "mime_type": "application/json",
                "resource_type": "fetch",
                "request_body": spec.get("body") if spec.get("body") is not None else spec.get("request_body"),
                "request_headers": spec.get("headers") if isinstance(spec.get("headers"), dict) else {},
            }
            query = spec.get("query")
            if isinstance(query, dict) and query:
                parsed = urlparse(url)
                sep = "&" if parsed.query else ""
                url = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, parsed.query + sep + urlencode(query, doseq=True), parsed.fragment))
                probe_event["url"] = url
            synth = synthesize_actions_from_trace(
                [probe_event],
                allow_sensitive=bool(spec.get("allowSensitive") or spec.get("allow_sensitive")),
            )
            site_spec = synth.get(dom)
            if not site_spec or not site_spec.get("actions"):
                return json.dumps({"ok": False, "error": f"Could not synthesize candidate for {url}"})
            aname, cand = next(iter(site_spec["actions"].items()))
            if spec.get("action"):
                aname = str(spec["action"]).strip()
            for field in ("method", "body", "query", "headers"):
                if field in spec and spec[field] is not None:
                    cand.setdefault("request", {})[field] = spec[field]
            if isinstance(spec.get("auth"), dict):
                cand.setdefault("request", {})["auth"] = dict(spec["auth"])
            res = probe_and_verify_action(
                dom,
                cand,
                bg_fetch_fn=self.browser.bg_fetch,
                tab_fetch_fn=self.browser.tab_fetch,
                allow_write=bool(spec.get("allowWrite") or spec.get("allow_write")),
            )
            if res.get("ok") and spec.get("save", True):
                site_spec["actions"] = {aname: res["action"]}
                saved = save_adapter(site_spec, merge=True)
                res["saved_path"] = str(saved)
                res["action_name"] = aname
            return json.dumps(res, ensure_ascii=False, indent=2)

        if op == "heal":
            from fmu.headlessify import execute_http_tier1
            from fmu.site_compiler import heal_site
            from fmu.site_browser import login
            from fmu import site_heal

            site_arg = str(spec.get("domain") or spec.get("site") or "").strip()
            action_arg = str(spec.get("action") or "").strip() or None
            heal_args = spec.get("args") if isinstance(spec.get("args"), dict) else None
            adapter = load_adapter(site_arg)
            relogin = None
            if adapter and adapter.get("login_url") and adapter.get("autofill_service"):
                login_url = str(adapter["login_url"])
                service = str(adapter["autofill_service"])
                login_cua = self._get_agent_session("default").cua

                def relogin(endpoint: str) -> bool:
                    return login(login_cua, endpoint, login_url, service)

            def rerecord(_domain_name: str = "", current_action: str = ""):
                if not adapter:
                    return {}
                dom_h = str(adapter.get("domain") or site_arg)
                target_action = current_action or action_arg or next(
                    (k for k, v in (adapter.get("actions") or {}).items() if isinstance(v, dict) and v.get("side_effect", "read") == "read"),
                    None,
                )
                if not target_action:
                    return {}

                def _chrome_capture(target_url: str, capture_opts: dict[str, Any]) -> list[dict[str, Any]]:
                    agent_s = self._get_agent_session("default")
                    tab = agent_s.cua.createBrowserTab("chrome", "about:blank", {"sessionLabel": "Agent", "ephemeral": True})
                    try:
                        self.browser.start_network_capture(tab.tab_id, capture_opts)
                        tab.goto(target_url).diff()
                        stopped = self.browser.stop_network_capture(tab.tab_id)
                        records = list(stopped.get("records") or [])
                        blocked_writes = list(stopped.get("blockedWrites") or [])
                        return records + blocked_writes
                    finally:
                        tab.close()

                recap = site_heal.recapture_site_action(adapter, target_action, capture_fn=_chrome_capture)
                if recap.get("became_write"):
                    return recap
                if recap.get("ok") and isinstance(recap.get("action"), dict):
                    return {dom_h: {"actions": {target_action: recap["action"]}}}
                return {}

            res = heal_site(
                site_arg,
                action_arg,
                args=heal_args,
                relogin=relogin,
                rerecord=rerecord,
                rescan_fetch_fn=lambda u: execute_http_tier1(u, method="GET", timeout_s=10.0),
                enforce_cooldown=not bool(spec.get("force")),
                force=bool(spec.get("force")),
                bg_fetch_fn=self.browser.bg_fetch,
                tab_fetch_fn=self._lazy_site_tab_fetch,
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if op in ("authstatus", "auth_status"):
            from fmu.site_auth import auth_status

            sites_filter = spec.get("sites") if isinstance(spec.get("sites"), list) else None
            full = bool(spec.get("full"))
            bg_fn = self.browser.bg_fetch if (full or self.browser.extension_connected()) else None
            tab_fn = self._lazy_site_tab_fetch if full else None
            rows = auth_status(
                sites_filter,
                full=full,
                bg_fetch_fn=bg_fn,
                tab_fetch_fn=tab_fn,
            )
            return json.dumps(rows, ensure_ascii=False, indent=2)

        if op in ("authrefresh", "auth_refresh"):
            from fmu.site_auth import auth_refresh

            sites_filter = spec.get("sites") if isinstance(spec.get("sites"), list) else None
            force = bool(spec.get("force"))
            res = auth_refresh(
                sites_filter,
                force=force,
                bg_fetch_fn=self.browser.bg_fetch,
                tab_fetch_fn=self._lazy_site_tab_fetch,
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if op in ("startcapture", "start_capture"):
            tab_ref = spec.get("tabId") or spec.get("tab")
            if not tab_ref and spec.get("url"):
                mode = str(spec.get("mode") or "chrome")
                agent_s = self._get_agent_session("default")
                tab_opts: dict[str, Any] = {
                    "reuseExisting": not bool(spec.get("ephemeral")),
                    "sessionLabel": str(spec.get("sessionLabel") or "Agent"),
                }
                if spec.get("ephemeral"):
                    tab_opts["ephemeral"] = True
                th = agent_s.cua.createBrowserTab(mode, str(spec["url"]), tab_opts)
                tab_ref = th.tab_id
            elif tab_ref and str(tab_ref).isdigit():
                agent_s = self._get_agent_session("default")
                th = agent_s.cua.getTab({"chromeTabId": int(tab_ref)})
                tab_ref = th.tab_id
            if not tab_ref:
                return json.dumps({"ok": False, "error": "startCapture requires 'tabId' or 'url'"})
            res = self.browser.start_network_capture(str(tab_ref), spec)
            return json.dumps(res, ensure_ascii=False)

        if op in ("stopcapture", "stop_capture"):
            tab_ref = str(spec.get("tabId") or spec.get("tab") or "")
            if not tab_ref:
                return json.dumps({"ok": False, "error": "stopCapture requires 'tabId'"})
            try:
                res = self.browser.stop_network_capture(tab_ref)
            finally:
                if spec.get("closeTab"):
                    self.browser.close_tab(tab_ref)
            save_har = spec.get("saveHar") or spec.get("save_har")
            if save_har and isinstance(res, dict) and res.get("records"):
                from fmu.site_har import save_capture

                out_p = save_har if isinstance(save_har, str) and save_har.lower() not in ("1", "true", "auto") else None
                meta = save_capture(
                    res.get("records") or [],
                    source_url=spec.get("url") or None,
                    name=spec.get("name") or None,
                    out_path=out_p,
                )
                res["harRunId"] = meta["run_id"]
                res["harPath"] = meta["path"]
                res["harMeta"] = meta
            return json.dumps(res, ensure_ascii=False)

        return json.dumps({"ok": False, "error": f"Unknown headlessify op: {op}"})

    def execute_for_client(self, req: dict[str, Any], ident: CallerIdentity | None) -> str:
        """Daemon entry: give each harness session its own agent namespace, tab group, and color."""
        from fmu.orca_context import resolve_orca_context
        from fmu.request import orca_context_var
        from fmu.tab_ledger import TabLedger

        control = ("bridgeStatus", "listTabs", "agentTabs", "agentSessions", "closeAgentTabs", "closeMyTabs",
                   "cleanupTabs", "sweepTabs", "closedTabs", "sessionEnd", "_bridgeRpc", "stop", "resume")
        for dead in self.browser.clients.take_dead():
            self._pool.submit(self._retire_client, dead)
        if not any(key in req for key in control):
            for idle in self._prune_idle_clients():
                if ident is None or idle.owner != ident.owner:
                    self._pool.submit(self.browser.retire_client, idle, idle=True)
        if req.get("sessionEnd"):
            if ident is None:
                return "# fmu session end ignored (unknown caller)"
            TabLedger().end_host(ident.host_pid, ident.host_start)
            self._seen_hosts.discard((ident.host_pid, ident.host_start))
            return f"# fmu session end recorded host={ident.harness}:{ident.host_pid}"
        orca_ctx = resolve_orca_context(req, host_pid=ident.host_pid if ident is not None else None)
        orca_tok = orca_context_var.set(orca_ctx)
        if ident is None:
            try:
                return self.execute(req)
            finally:
                orca_context_var.reset(orca_tok)
        clients = self.browser.clients
        client = clients.client_for(ident, reserved=lambda: TabLedger().reserved_labels(ident.owner), begin_request=True)
        if orca_ctx:
            client.orca_context = orca_ctx
        try:
            host_key = (ident.host_pid, ident.host_start)
            if host_key not in self._seen_hosts:
                self._seen_hosts.add(host_key)
                TabLedger().clear_host(*host_key)
            from fmu.telemetry import reset_telemetry_context, set_telemetry_context

            prev_ctx = set_telemetry_context(project=ident.project)
            try:
                return self.execute(self._scope_request(req, client.short_id))
            finally:
                reset_telemetry_context(prev_ctx)
        finally:
            orca_context_var.reset(orca_tok)
            clients.finish_request(client)

    def _prune_closed_tab_handles(self) -> None:
        with self._global_lock:
            for a_sess in self._agents.values():
                for hid, h in list(a_sess.cua.handles.items()):
                    if isinstance(h, TabHandle) and h.tab_id not in self.browser._tabs:
                        a_sess.cua.handles.pop(hid, None)

    def _prune_idle_clients(
        self,
        *,
        idle_sec: float | None = None,
        min_interval_s: float = 10.0,
        now: float | None = None,
    ) -> list[AgentClient]:
        from fmu.prefs import get_tab_cleanup_policy

        eff_idle = float(get_tab_cleanup_policy().get("sessionIdleSec", 1800)) if idle_sec is None else float(idle_sec)
        idle_clients = self.browser.clients.prune_idle(eff_idle, self.browser.active_session_short_ids, min_interval_s, now)
        if idle_clients:
            with self._global_lock:
                for client in idle_clients:
                    for key in [k for k in self._agents if k == client.short_id or k.startswith(f"{client.short_id}.")]:
                        self._agents.pop(key, None)
        return idle_clients

    def run_maintenance_sweep(
        self,
        *,
        dry_run: bool = False,
        force_safe_reap: bool = False,
        mode: str | None = None,
        now_ms: int | None = None,
        policy_override: dict[str, Any] | None = None,
        prune_clients: bool = True,
        keep_chrome_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        if prune_clients and not dry_run:
            for dead in self.browser.clients.take_dead(min_interval_s=0.0):
                self._retire_client(dead)
        live: list[dict[str, Any]] = []
        sweep_res = self.browser.sweep_tabs(
            dry_run=dry_run,
            mode=mode,
            force_safe_reap=force_safe_reap,
            now_ms=now_ms,
            policy_override=policy_override,
            live_tabs=live if not dry_run else None,
            keep_chrome_ids=keep_chrome_ids,
        )
        retired_idle: list[str] = []
        if not dry_run:
            now_s = (float(now_ms) / 1000.0) if now_ms is not None else None
            pol = sweep_res.get("policy") if isinstance(sweep_res.get("policy"), dict) else {}
            idle_clients = self._prune_idle_clients(
                idle_sec=float(pol.get("sessionIdleSec", 1800)),
                min_interval_s=0.0,
                now=now_s,
            ) if prune_clients else []
            for client in idle_clients:
                self.browser.retire_client(client, idle=True)
            retired_idle = [c.short_id for c in idle_clients]
            if isinstance(sweep_res.get("chrome"), dict):
                sweep_res["orphanReap"] = self.browser.reap_ledger_orphans(
                    live_tabs=live, policy=pol or None, now=now_s, keep_chrome_ids=keep_chrome_ids,
                )
            self._prune_closed_tab_handles()
        chrome = sweep_res.get("chrome") or {}
        orphans = sweep_res.get("orphanReap") or {}
        # An orphan can be kept in the idle pass and closed moments later.
        outcomes = {(t.get("profileId"), t["tabId"]) for t in orphans.get("reapedTabs", [])}
        skipped = {(t.get("profileId"), t["tabId"]): t for t in chrome.get("skipped", []) + orphans.get("skipped", [])}
        sweep_res.update(_skip_summary([t for key, t in skipped.items() if key not in outcomes]
                                       + sweep_res["headless"].get("skipped", [])))
        sweep_res["retiredIdleSessions"] = retired_idle
        return sweep_res

    def _retire_client(self, client: AgentClient) -> None:
        with self._global_lock:
            for key in [k for k in self._agents if k == client.short_id or k.startswith(f"{client.short_id}.")]:
                self._agents.pop(key, None)
        self.browser.retire_client(client)

    @classmethod
    def _scope_request(cls, req: dict[str, Any], base: str) -> dict[str, Any]:
        out = dict(req)
        raw = str(out.pop("cursor", None) or out.get("agent") or "").strip()
        if raw in ("", "default", base) or raw.startswith(f"{base}."):
            out["agent"] = raw if raw.startswith(f"{base}.") else base
        else:
            out["agent"] = f"{base}.{raw}"
        for key in ("session", "tab"):
            tid = out.get(key)
            if isinstance(tid, str) and tid and ":" not in tid and not tid.isdigit():
                out[key] = f"{out['agent']}:{tid}"
        if isinstance(out.get("parallel"), list):
            par_base = out["agent"]
            sub_prefix = par_base[len(base) + 1 :] if par_base.startswith(f"{base}.") else ""
            scoped_par: list[dict[str, Any]] = []
            for i, t in enumerate(out["parallel"]):
                if not isinstance(t, dict):
                    continue
                sub_raw = str(t.get("agent") or t.get("cursor") or "").strip()
                item_base = base if (sub_prefix and (sub_raw == sub_prefix or sub_raw.startswith(f"{sub_prefix}."))) else par_base
                scoped_par.append(cls._scope_request({**t, "agent": sub_raw or f"agent-{i + 1}"}, item_base))
            out["parallel"] = scoped_par
        return out

    def execute(self, req: dict[str, Any]) -> str:
        if getattr(self, "_is_mcp_stdio", False):
            return execute_via_daemon(req, Path(__file__).resolve().parent / "cli.py")

        from fmu.orca_context import resolve_orca_context
        from fmu.request import orca_context_var

        if orca_context_var.get() is None and any(k in req for k in ("_orca", "orcaItem", "orca_item", "orcaSession", "orca_session", "orcaDispatch", "orca_dispatch")):
            tok = orca_context_var.set(resolve_orca_context(req))
            try:
                return self.execute(req)
            finally:
                orca_context_var.reset(tok)

        from fmu.request import visual_request

        visual = visual_request(req)
        if visual:
            if visual.get("surface", "app" if "app" in visual else "web") == "app":
                return self.mac.execute(visual)
            return self.browser.execute_batch(visual)

        if req.get("clickStatusBar"):
            return self.mac.execute({"clickStatusBar": True})

        if req.get("stop"):
            return engage_user_stop(socket_path=self.mac.socket_path)

        if req.get("resume"):
            has_action = bool(
                req.get("app") or req.get("url") or req.get("code") or req.get("steps") or req.get("parallel")
            )
            if has_action:
                if is_user_stopped():
                    return USER_STOPPED_ERROR
            else:
                res_out = clear_user_stop(socket_path=self.mac.socket_path)
                if not req.get("reset"):
                    return res_out

        if req.get("statusBar") or req.get("getStatus"):
            return get_menubar_status(socket_path=self.mac.socket_path)

        if req.get("highlightWindow"):
            return highlight_target_window(socket_path=self.mac.socket_path)

        if "liveView" in req:
            return self.mac.execute({"liveView": bool(req["liveView"])})

        if "livePreview" in req:
            return self.mac.execute({"livePreview": bool(req["livePreview"])})

        if "popover" in req:
            return self.mac.execute({"popover": bool(req["popover"])})

        if "selectSession" in req:
            return self.mac.execute({"selectSession": str(req["selectSession"])})

        if req.get("menuOutline") or req.get("menuAction"):
            return self.mac.execute({k: req[k] for k in ("menuOutline", "menuAction") if req.get(k)})

        if req.get("togglePreview"):
            return self.mac.execute({"togglePreview": True})

        if req.get("toggleZoom"):
            return self.mac.execute({"toggleZoom": True})

        if req.get("dumpUiSnapshots"):
            return self.mac.execute({"dumpUiSnapshots": str(req["dumpUiSnapshots"])})

        if req.get("bridgeStatus"):
            return self.browser.execute_batch(req)

        if req.get("agentSessions"):
            sessions = self.browser.agent_sessions()
            if isinstance(req["agentSessions"], dict) and req["agentSessions"].get("format") == "json":
                return json.dumps(sessions, ensure_ascii=False)
            lines = [f"# agent sessions count={len(sessions)}"]
            for ses in sessions:
                lines.append(
                    f'@session id={ses["id"]} label="{ses["label"]}" color={ses["color"]} '
                    f'tabs={ses["tabs"]} idle={ses["idleSec"]}s'
                )
            return "\n".join(lines)

        if req.get("agentTabs") not in (None, False):
            spec = req["agentTabs"] if isinstance(req["agentTabs"], dict) else {}
            op = str(spec.get("op") or "status").lower()
            raw_item = spec.get("item") if spec.get("item") is not None else spec.get("orcaItem")
            report = self.browser.agent_tabs_report(
                cleanup=op == "cleanup",
                close=op == "close",
                dry_run=bool(spec.get("dryRun")),
                idle_minutes=float(spec["idleMinutes"]) if spec.get("idleMinutes") is not None else None,
                orphans_only=bool(spec.get("orphansOnly")),
                item=int(raw_item) if raw_item is not None else None,
                session=str(spec.get("session") or spec.get("orcaSession") or "").strip() or None,
                stale=bool(spec.get("stale")),
                force=bool(spec.get("force")),
            )
            if str(spec.get("format") or "text").lower() == "json":
                return json.dumps(report, ensure_ascii=False)
            return format_agent_tabs_report(report)

        if req.get("closeAgentTabs") or req.get("closeMyTabs"):
            spec = req.get("closeMyTabs") if isinstance(req.get("closeMyTabs"), dict) else (
                req.get("closeAgentTabs") if isinstance(req.get("closeAgentTabs"), dict) else {}
            )
            eff_all = bool(req.get("all") or spec.get("all"))
            eff_force = bool(req.get("force") or spec.get("force"))
            eff_owner = req.get("owner") or spec.get("owner")
            eff_agent_tag_raw = req.get("agentTag") or spec.get("agentTag")
            eff_keep = req.get("keep") if req.get("keep") is not None else spec.get("keep")
            eff_tabs = req.get("tabs") if req.get("tabs") is not None else spec.get("tabs")
            caller_agent = str(req.get("agent") or "default").strip() or "default"
            helper_cua = self._get_agent_session(caller_agent).cua
            keep_chrome, keep_tabs = helper_cua._resolve_tab_refs(eff_keep)
            keep_chrome.update(int(tid) for tid in spec.get("keepTabIds") or req.get("keepTabIds") or [])
            only_chrome: set[int] | None = None
            only_tabs: set[str] | None = None
            if eff_tabs is not None:
                only_chrome, only_tabs = helper_cua._resolve_tab_refs(eff_tabs)
            scope: str | None = None
            agent_tag: str | None = None
            if eff_all:
                scope = None
                agent_tag = None
            elif eff_agent_tag_raw is not None:
                agent_tag = str(eff_agent_tag_raw).strip()
                if not agent_tag:
                    return "# web agent tabs closed chrome=0 playwright=0"
                scope = None
            elif eff_owner:
                client, sub = self.browser.clients.lookup(str(eff_owner))
                if client is None:
                    return "# web agent tabs closed chrome=0 playwright=0"
                scope = client.short_id
                agent_tag = CuaNamespace._sub_agent_close_tag(sub)
            else:
                client, sub = self.browser.clients.lookup(str(req.get("agent") or ""))
                scope = client.short_id if client is not None else None
                agent_tag = CuaNamespace._sub_agent_close_tag(sub) if client is not None else (
                    CuaNamespace._sub_agent_close_tag(caller_agent) if caller_agent != "default" else None
                )
            out = self.browser.close_agent_tabs(
                scope=scope,
                agent_tag=agent_tag,
                keep_chrome_ids=keep_chrome or None,
                keep_tab_ids=keep_tabs or None,
                only_chrome_ids=only_chrome,
                only_tab_ids=only_tabs,
                force=eff_force,
                include_pinned=req.get("includePinned") is True or spec.get("includePinned") is True,
                as_json=(spec.get("format") or req.get("format")) == "json",
            )
            self._prune_closed_tab_handles()
            return out

        if req.get("listTabs") not in (None, False):
            return self.browser.execute_batch(req)

        if req.get("cleanupTabs") not in (None, False) or req.get("sweepTabs") not in (None, False):
            raw_spec = req.get("cleanupTabs") if req.get("cleanupTabs") not in (None, False) else req.get("sweepTabs")
            spec = raw_spec if isinstance(raw_spec, dict) else {}
            res = self.run_maintenance_sweep(
                prune_clients=False,
                keep_chrome_ids={int(tid) for tid in spec.get("keepTabIds") or req.get("keepTabIds") or []},
                dry_run=bool(spec.get("dryRun") or spec.get("dry_run") or req.get("dryRun")),
                force_safe_reap=bool(spec.get("forceSafeReap") or spec.get("force_safe_reap") or req.get("forceSafeReap")),
                mode=str(spec.get("mode") or req.get("mode")) if (spec.get("mode") or req.get("mode")) else None,
                now_ms=int(spec["nowMs"]) if spec.get("nowMs") is not None else None,
                policy_override=spec.get("policy") if isinstance(spec.get("policy"), dict) else None,
            )
            fmt = str(spec.get("format") or req.get("format") or "text").lower()
            if fmt == "json":
                return json.dumps(res, ensure_ascii=False)
            return self.browser.format_sweep_report(res)

        if req.get("closedTabs") not in (None, False):
            raw_ct = req.get("closedTabs")
            spec = raw_ct if isinstance(raw_ct, dict) else {}
            limit = int(spec.get("limit") or req.get("limit") or 20)
            items = self.browser.list_closed_tabs(limit=limit)
            if str(spec.get("format") or req.get("format") or "text").lower() == "json":
                return json.dumps(items, ensure_ascii=False)
            lines = [f"# closed agent tabs count={len(items)}"]
            for idx, it in enumerate(items):
                lines.append(
                    f'@closed idx={idx} bucket={it.get("bucket", "B")} reason={it.get("reason", "")} '
                    f'{json.dumps(str(it.get("title") or ""), ensure_ascii=False)} {it.get("url") or ""}'
                )
            return "\n".join(lines)

        if req.get("reopenClosedTab") not in (None, False):
            raw_ro = req.get("reopenClosedTab")
            spec = raw_ro if isinstance(raw_ro, dict) else {}
            idx = int(spec.get("index") if spec.get("index") is not None else (raw_ro if isinstance(raw_ro, int) and not isinstance(raw_ro, bool) else 0))
            active = spec.get("active", True) is not False
            res = self.browser.reopen_last_closed_tab(index=idx, active=active)
            if str(spec.get("format") or req.get("format") or "text").lower() == "json":
                return json.dumps(res, ensure_ascii=False)
            if not res.get("ok"):
                return f'# reopen failed: {res.get("error") or "unknown error"}'
            return f'# web tab reopened id={res.get("tabId")} {res.get("url")}'

        if req.get("listExtensions") not in (None, False):
            return self.browser.execute_batch(req)

        if req.get("listSites"):
            from fmu.headlessify import list_adapters

            return json.dumps(list_adapters(), ensure_ascii=False, indent=2)

        if req.get("bgFetch"):
            bf = req["bgFetch"] if isinstance(req["bgFetch"], dict) else {"url": str(req["bgFetch"])}
            res = self.browser.bg_fetch(str(bf.get("url") or ""), bf)
            return json.dumps(res, ensure_ascii=False)

        if req.get("bgFetchBatch"):
            bfb = req["bgFetchBatch"] if isinstance(req["bgFetchBatch"], dict) else {}
            res = self.browser.bg_fetch_batch(
                bfb.get("requests") if isinstance(bfb.get("requests"), list) else [],
                concurrency=int(bfb.get("concurrency") or 4),
            )
            return json.dumps(res, ensure_ascii=False)

        if req.get("do"):
            from fmu.site_router import route_goal

            d = req["do"] if isinstance(req["do"], dict) else {"target": str(req["do"])}
            res = route_goal(
                str(d.get("target") or d.get("url") or d.get("site") or ""),
                str(d.get("goal") or ""),
                action=str(d.get("action") or ""),
                args=d.get("args") if isinstance(d.get("args"), dict) else None,
                max_age_ms=int(d.get("maxAgeMs") or d.get("max_age_ms") or 0),
                max_chars=max(1024, int(d.get("maxChars") or d.get("max_chars") or 16000)),
                bg_fetch_fn=self.browser.bg_fetch,
                tab_fetch_fn=self._lazy_site_tab_fetch,
                webmcp_fn=self._route_webmcp_fallback,
                browser_fn=self._route_browser_fallback,
                allow_browser_fallback=bool(d.get("allowBrowserFallback", True)),
                confirm_write=bool(d.get("confirmWrite") or d.get("confirm_write")),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if req.get("webmcp"):
            wm = req["webmcp"] if isinstance(req["webmcp"], dict) else {"op": str(req["webmcp"])}
            res = self.browser.webmcp_op(
                str(wm.get("op") or "list"),
                tab_id=wm.get("tabId") or wm.get("tab_id"),
                url=str(wm.get("url") or ""),
                name=str(wm.get("name") or ""),
                args=wm.get("args") if isinstance(wm.get("args"), dict) else None,
                invocation_id=str(wm.get("id") or wm.get("invocationId") or ""),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if req.get("runSiteBatch"):
            from fmu.headlessify import run_site_batch, run_site_each

            rb = req["runSiteBatch"] if isinstance(req["runSiteBatch"], dict) else {}
            conc = max(1, min(6, int(rb.get("concurrency") or 4)))
            raw_mc = rb.get("maxChars") if "maxChars" in rb else rb.get("max_chars")
            eff_max_chars = 16000 if raw_mc is None else (0 if int(raw_mc) <= 0 else max(1024, int(raw_mc)))
            if rb.get("each"):
                res = run_site_each(
                    str(rb.get("site") or ""),
                    str(rb.get("action") or ""),
                    str(rb["each"]),
                    rb.get("values") if isinstance(rb.get("values"), list) else [],
                    base_args=rb.get("args") if isinstance(rb.get("args"), dict) else None,
                    concurrency=conc,
                    bg_fetch_fn=self.browser.bg_fetch,
                    bg_fetch_batch_fn=self.browser.bg_fetch_batch,
                    tab_fetch_fn=self._lazy_site_tab_fetch,
                    max_chars=eff_max_chars,
                )
            else:
                res = run_site_batch(
                    rb.get("calls") if isinstance(rb.get("calls"), list) else [],
                    concurrency=conc,
                    bg_fetch_fn=self.browser.bg_fetch,
                    bg_fetch_batch_fn=self.browser.bg_fetch_batch,
                    tab_fetch_fn=self._lazy_site_tab_fetch,
                    max_chars=eff_max_chars,
                )
            return json.dumps(res, ensure_ascii=False)

        if req.get("runSite"):
            from fmu.headlessify import run_site_action

            rs = req["runSite"] if isinstance(req["runSite"], dict) else {}
            site_name = str(rs.get("site") or "")
            auto_heal = bool(rs.get("autoHeal") or rs.get("auto_heal"))
            raw_flag = bool(rs.get("raw"))
            raw_mc = rs.get("maxChars") if "maxChars" in rs else rs.get("max_chars")
            if raw_mc is None:
                eff_max_chars = 0 if raw_flag else 16000
            else:
                mc_int = int(raw_mc)
                eff_max_chars = 0 if mc_int <= 0 else max(1024, mc_int)
            relogin = None
            if auto_heal:
                from fmu.headlessify import load_adapter
                from fmu.site_browser import login

                adapter = load_adapter(site_name, sites_dir=None)
                login_url = adapter.get("login_url") if adapter else None
                autofill_service = adapter.get("autofill_service") if adapter else None
                if login_url and autofill_service:
                    login_cua = self._get_agent_session("default").cua

                    def relogin(endpoint: str) -> bool:
                        return login(login_cua, endpoint, login_url, autofill_service)
            res = run_site_action(
                site_name,
                str(rs.get("action") or ""),
                rs.get("args") if isinstance(rs.get("args"), dict) else {},
                pages=max(1, int(rs.get("pages") or 1)),
                max_chars=eff_max_chars,
                auto_heal=auto_heal,
                relogin=relogin,
                confirm_write=bool(rs.get("confirmWrite") or rs.get("confirm_write")),
                raw=raw_flag,
                adapter_path=rs.get("adapterPath") or rs.get("adapter_path"),
                max_age_ms=int(rs.get("maxAgeMs") or rs.get("max_age_ms") or 0),
                changes_only=bool(rs.get("changesOnly") or rs.get("changes_only")),
                watch_id=str(rs.get("watchId") or rs.get("watch_id") or ""),
                threshold=str(rs.get("threshold") or ""),
                out_dir=rs.get("outDir") or rs.get("out_dir"),
                bg_fetch_fn=self.browser.bg_fetch,
                tab_fetch_fn=self._lazy_site_tab_fetch,
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if req.get("opencli") is not None:
            from fmu.cdp_relay import run_opencli

            oc = req["opencli"]
            if isinstance(oc, list):
                oc_args = [str(x) for x in oc]
                oc_opts: dict[str, Any] = {}
            elif isinstance(oc, str):
                oc_args = oc.split()
                oc_opts = {}
            elif isinstance(oc, dict):
                raw_args = oc.get("args")
                oc_args = [str(x) for x in raw_args] if isinstance(raw_args, list) else []
                oc_opts = oc
            else:
                oc_args = []
                oc_opts = {}
            tab_raw = oc_opts.get("tabId") if "tabId" in oc_opts else oc_opts.get("tab_id")
            res = run_opencli(
                oc_args,
                bridge=self.browser.ensure_bridge(),
                timeout=float(oc_opts.get("timeout", 60.0)),
                tab_id=int(tab_raw) if tab_raw is not None else None,
                keep_tab=bool(oc_opts.get("keepTab") or oc_opts.get("keep_tab")),
                raw=bool(oc_opts.get("raw")),
            )
            return json.dumps(res, ensure_ascii=False, indent=2)

        if req.get("headlessify"):
            return self._handle_headlessify_request(req["headlessify"])

        if "perfReport" in req and req["perfReport"]:
            from fmu.telemetry import build_perf_report, clear_perf_logs, get_log_dir

            pr = req["perfReport"]
            if isinstance(pr, dict):
                if pr.get("clear"):
                    removed = clear_perf_logs()
                    return f'# fmu-perf cleared={removed} logs="{get_log_dir()}"'
                return build_perf_report(
                    days=int(pr.get("days", 7)),
                    fmt=str(pr.get("format", "markdown")),
                )
            if isinstance(pr, int) and not isinstance(pr, bool):
                return build_perf_report(days=pr)
            return build_perf_report()

        if is_user_stopped():
            if not is_standalone_stop_control_request(req):
                return USER_STOPPED_ERROR

        if req.get("getCursors"):
            return self.get_cursors()

        if req.get("reloadExtension"):
            return self.browser.execute_batch({"reloadExtension": req["reloadExtension"]})

        if "installExtension" in req and req["installExtension"] is not None:
            return self.browser.execute_batch({"installExtension": req["installExtension"]})

        if "triggerExtensionAction" in req and req["triggerExtensionAction"] is not None:
            return self.browser.execute_batch({"triggerExtensionAction": req["triggerExtensionAction"]})

        if "setExtensionEnabled" in req and req["setExtensionEnabled"] is not None:
            return self.browser.execute_batch({"setExtensionEnabled": req["setExtensionEnabled"]})

        if req.get("autofillPlan") is not None or req.get("prepareAutofill") is not None:
            raw_spec = req["autofillPlan"] if req.get("autofillPlan") is not None else req["prepareAutofill"]
            explicit_agent_af = req.get("agent") or req.get("cursor")
            af_agent_id = str(explicit_agent_af or "default").strip() or "default"
            af_sess = self._get_agent_session(af_agent_id)
            origin = _autofill_target_origin(req, raw_spec)
            with af_sess.lock:
                raw_spec = af_sess.cua._autofill_reference(raw_spec)
                source = raw_spec
                if raw_spec is True or isinstance(raw_spec, dict):
                    source = _tab_options({} if raw_spec is True else raw_spec, _tab_filters(req))
                    if raw_spec is True:
                        if source.get("url"):
                            source["reuseExisting"] = True
                        source = source or None
                af_plan = af_sess.cua.prepareAutofill(
                    source,
                    purpose=str(req["purpose"]) if req.get("purpose") else None,
                    selector=str(req.get("selector") or ""),
                    targetOrigin=origin,
                )
                return json.dumps(af_plan, ensure_ascii=False, indent=2)

        if "parallel" in req and isinstance(req["parallel"], list):
            return self.execute_parallel(req["parallel"])

        explicit_agent = req.get("agent") or req.get("cursor")
        agent_id = str(explicit_agent or "default").strip() or "default"

        if req.get("reset"):
            if explicit_agent and agent_id not in ("default", "all"):
                self.mac.execute({"reset": True, "agent": agent_id})
                self.browser.reset(agent=agent_id)
                with self._global_lock:
                    for key in [k for k in self._agents if k == agent_id or k.startswith(f"{agent_id}.")]:
                        self._agents.pop(key, None)
                return f"# fmu runtime reset agent={agent_id}"
            self.mac.reset()
            self.browser.reset()
            with self._global_lock:
                self._agents.clear()
                default_sess = self._get_agent_session("default")
                self.cua = default_sess.cua
                self.context_tracker = default_sess.context_tracker
                self._repl_env = default_sess.repl_env
            return "# fmu runtime reset"

        if "code" in req and req["code"]:
            if not req.get("bounds"):
                return self.execute_repl_code(str(req["code"]), agent_id=agent_id)
            self.bounds_agents.add(agent_id)
            try:
                return self.execute_repl_code(str(req["code"]), agent_id=agent_id)
            finally:
                self.bounds_agents.discard(agent_id)

        sess = self._get_agent_session(agent_id)
        with sess.lock:
            raw_surface = str(req.get("surface") or ("app" if "app" in req else "web")).lower()
            surface = "web" if raw_surface in ("web", "browser") else raw_surface
            if surface == "app":
                out = self.mac.execute({**req, "agentLabel": self.browser.group_title(agent_id)})
                sess.context_tracker.record_turn(f"app:{req.get('app', '')}", out)
                return out

            out = self.browser.execute_batch(req)
            if req.get("fallbackApp") and ("! errors:" in out or req.get("escalateToMac")):
                mac_out = self.mac.execute(
                    {
                        "agent": agent_id,
                        "app": req["fallbackApp"],
                        "steps": req.get("fallbackSteps") or [],
                    }
                )
                out = f"{out}\n--- mac-ax-fallback ---\n{mac_out}"
            sess.context_tracker.record_turn(f"web:{req.get('session', 't1')}", out)
            return out

    def shutdown(self) -> None:
        from fmu.telemetry import flush_telemetry

        self._close_warm_site_tabs(max_age=None, timeout_s=0.0)
        self.browser.shutdown()
        self.mac.shutdown()
        self._pool.shutdown(wait=False, cancel_futures=True)
        flush_telemetry()


class _DaemonStopSignal(BaseException):
    """Raised in main-thread signal handler to interrupt accept() cleanly."""


def serve_runtime_daemon(socket_path: str = DEFAULT_RUNTIME_SOCK) -> None:
    import fcntl
    import signal
    import threading

    os.environ["FMU_RUNTIME_SOCK"] = socket_path
    lock_path = Path(f"{socket_path}.lock")
    lock_fp = open(lock_path, "a+", encoding="utf-8")
    locked = False
    for _ in range(30):
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            break
        except OSError:
            if Path(socket_path).exists():
                break
            time.sleep(0.02)
    if not locked:
        lock_fp.close()
        return

    sock_file = Path(socket_path)
    sock_file.unlink(missing_ok=True)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(socket_path)
    srv.listen(32)
    runtime = FasterMacUseRuntime()
    runtime._is_mcp_stdio = False
    runtime.browser.ensure_bridge()
    from contextlib import nullcontext
    from fmu.peaks import Peaks
    from fmu.telemetry import telemetry_enabled

    stop_ev = threading.Event()
    peaks = Peaks() if telemetry_enabled() else None
    if peaks:
        threading.Thread(target=peaks.sample, args=(runtime.browser, stop_ev),
                         name="fmu-cpu", daemon=True).start()
    shutdown_done = threading.Event()
    reply_sent = threading.Event()
    waiter_lock = threading.Lock()
    shutdown_waiters = 0
    in_shutdown = False
    prev_handlers: dict[int, Any] = {}

    if threading.current_thread() is threading.main_thread():
        def _on_stop_signal(_signum: int, _frame: Any) -> None:
            if not in_shutdown:
                raise _DaemonStopSignal()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _on_stop_signal)
            except (OSError, ValueError):
                pass

    def _maintenance_sweeper() -> None:
        from fmu.telemetry import record_perf_event, sanitize_error

        while not stop_ev.wait(30.0):
            if is_user_stopped():
                continue
            try:
                result = runtime.run_maintenance_sweep()
                skips = result.get("orphanReap", {}).get("skippedCounts")
                if skips:
                    record_perf_event({"surface": "maintenance", "op": "orphanReap",
                                       "skippedCount": sum(skips.values()), "skippedCounts": skips})
                error = (result.get("chrome") or {}).get("error")
            except (ConnectionError, TimeoutError, RuntimeError) as exc:
                error = str(exc)
            if error:
                record_perf_event({"surface": "maintenance", "op": "sweepTabs", "errors": [sanitize_error(error)]})

    threading.Thread(target=_maintenance_sweeper, name="fmu-tab-sweeper", daemon=True).start()

    raw_parent_pid = os.environ.get("FMU_PARENT_PID", "").strip()
    if sys.platform != "win32" and socket_path != SHARED_RUNTIME_SOCK and raw_parent_pid.isdigit() and int(raw_parent_pid) > 1:
        watch_parent_pid = int(raw_parent_pid)

        def _parent_watchdog() -> None:
            while not stop_ev.wait(0.5):
                try:
                    os.kill(watch_parent_pid, 0)
                except ProcessLookupError:
                    stop_ev.set()
                    try:
                        s_wake = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        s_wake.settimeout(0.5)
                        s_wake.connect(socket_path)
                        s_wake.close()
                    except OSError:
                        pass
                    return
                except PermissionError:
                    pass

        threading.Thread(target=_parent_watchdog, name="fmu-parent-watchdog", daemon=True).start()

    def _handle_client(conn: socket.socket) -> None:
        try:
            chunks: list[bytes] = []
            while True:
                buf = conn.recv(16384)
                if not buf:
                    break
                chunks.append(buf)
                if buf.endswith(b"\n"):
                    break
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if not raw:
                return
            req = json.loads(raw)
            if req.get("runtimeHandshake"):
                from fmu import __version__

                if req.get("peakReport"):
                    report = {"windows": peaks.report() if peaks else []}
                    conn.sendall((json.dumps(report) + "\n").encode())
                    return
                conn.sendall((json.dumps({"runtimeVersion": __version__, "conditionWaits": True, "formTargets": True}) + "\n").encode())
                return
            if req.get("shutdown_daemon"):
                from fmu import __version__
                from fmu.cli import allow_daemon_shutdown

                nonlocal shutdown_waiters
                allowed, reason = allow_daemon_shutdown(req, __version__)
                if not allowed:
                    conn.sendall(((reason or "Error: refused shutdown_daemon") + "\n").encode("utf-8"))
                    return
                with waiter_lock:
                    shutdown_waiters += 1
                    reply_sent.clear()
                stop_ev.set()
                try:
                    s_wake = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s_wake.settimeout(0.5)
                    s_wake.connect(socket_path)
                    s_wake.close()
                except OSError:
                    pass
                try:
                    if shutdown_done.wait(timeout=8.0):
                        conn.sendall(b"# fmu daemon stopped\n")
                    else:
                        conn.sendall(b"Error: fmu daemon shutdown did not complete before timeout\n")
                finally:
                    with waiter_lock:
                        shutdown_waiters -= 1
                        if shutdown_waiters == 0:
                            reply_sent.set()
                return
            from time import monotonic
            from fmu.cli import listener_timeout_s
            from fmu.request import listener_deadline

            # Include caller lookup, queueing and earlier actions in the same
            # window. A retained handle must use the current caller's deadline.
            token = listener_deadline.set(monotonic() + listener_timeout_s(req, include_uploads=False))
            try:
                ident = resolve_caller(peer_pid(conn), label=str(req.get("sessionLabel") or "").strip() or None)
                with peaks.request() if peaks else nullcontext():
                    resp = runtime.execute_for_client(req, ident)
            finally:
                listener_deadline.reset(token)
            conn.sendall((resp + "\n").encode("utf-8"))
        except Exception as exc:
            try:
                conn.sendall(f"Error: {exc}\n".encode("utf-8"))
            except OSError:
                pass
        finally:
            conn.close()

    try:
        while not stop_ev.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            if stop_ev.is_set():
                conn.close()
                break
            threading.Thread(target=_handle_client, args=(conn,), daemon=True).start()
    except _DaemonStopSignal:
        pass
    finally:
        in_shutdown = True
        stop_ev.set()
        srv.close()
        sock_file.unlink(missing_ok=True)
        runtime.shutdown()
        # Waiting daemons already hold descriptors for this inode.
        lock_fp.close()
        shutdown_done.set()
        with waiter_lock:
            has_waiters = shutdown_waiters > 0
        if has_waiters:
            reply_sent.wait(timeout=0.5)
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)
            except (OSError, ValueError):
                pass
