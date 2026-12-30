# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Shared request normalization for native and browser commands."""

from __future__ import annotations

from contextvars import ContextVar
import math
import re
import socket
import struct
from typing import Any

listener_deadline: ContextVar[float | None] = ContextVar("listener_deadline", default=None)
orca_context_var: ContextVar[dict[str, Any] | None] = ContextVar("orca_context", default=None)

_HAS_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def _normalize_nav_url(raw_url: str | None) -> str:
    s = str(raw_url or "").strip()
    if not s or s in ("about:blank", "*"):
        return s or "about:blank"
    if _HAS_SCHEME_RE.match(s):
        return s
    if s.startswith("//"):
        return "https:" + s
    low = s.lower()
    if low.startswith(("localhost", "127.0.0.1", "[::1]")):
        return "http://" + s
    return "https://" + s


_SHORTHAND_STEP_VERBS: tuple[tuple[str, str], ...] = (
    ("click", "target"),
    ("tap", "target"),
    ("longPress", "target"),
    ("long_press", "target"),
    ("hold", "target"),
    ("fill", "value"),
    ("set", "value"),
    ("type", "text"),
    ("select", "value"),
    ("upload", "files"),
    ("move", "target"),
    ("hover", "target"),
    ("press", "key"),
    ("key", "key"),
    ("menu", "menu"),
    ("waitFor", "target"),
    ("wait_for", "target"),
    ("waitUntil", "target"),
    ("wait", "ms"),
    ("sleep", "ms"),
    ("delay", "ms"),
    ("settle", "ms"),
    ("eval", "code"),
    ("evaluate", "code"),
    ("screenshot", "path"),
    ("ocr", ""),
    ("scroll", "dy"),
    ("drag", ""),
    ("swipe", "direction"),
    ("errors", ""),
    ("clearErrors", ""),
    ("goto", "url"),
    ("navigate", "url"),
    ("open", "url"),
)


_WAIT_CONDITIONS = frozenset((
    "text", "anyText", "selector", "url", "gone", "textGone", "selectorGone",
    "js", "expr", "changeJs", "changeExpr", "captchaClear", "captcha_clear",
))


def _normalize_waitfor_timeout_fields(step: dict[str, Any]) -> dict[str, Any]:
    sop = str(step.get("op") or step.get("action") or "").strip().lower()
    if sop in ("waitforeval", "wait_for_eval", "waitforchange", "wait_for_change"):
        out = dict(step)
        out["op"] = "waitFor"
        out.pop("action", None)
        expr_key = "changeJs" if "change" in sop else "js"
        if expr_key not in out:
            for alias in ("code", "js", "expr", "expression", "script", "value"):
                if out.get(alias) is not None:
                    out[expr_key] = str(out.pop(alias))
                    break
        step = out
    elif sop in ("waitfor", "wait_for", "waituntil") or (
        sop == "wait" and (step.get("required") or ("ms" not in step and not _WAIT_CONDITIONS.isdisjoint(step)))
    ):
        if step.get("op") != "waitFor":
            step = {**step, "op": "waitFor"}
    else:
        return step
    if step.get("timeoutMs") is not None:
        return step
    if "timeout_ms" in step and step["timeout_ms"] is not None:
        out = dict(step)
        out["timeoutMs"] = max(0, int(round(float(out.pop("timeout_ms")))))
        return out
    if step.get("timeout_s") is not None or step.get("timeoutSeconds") is not None:
        out = dict(step)
        raw_s = out.pop("timeout_s", None)
        if raw_s is None:
            raw_s = out.pop("timeoutSeconds", None)
        out["timeoutMs"] = max(0, int(round(float(raw_s) * 1000.0)))
        return out
    if "timeout" in step and step["timeout"] is not None:
        try:
            tv = float(step["timeout"])
        except (TypeError, ValueError):
            return step
        out = dict(step)
        out.pop("timeout", None)
        out["timeoutMs"] = max(0, int(round(tv * 1000.0 if 0 < tv <= 120 else tv)))
        return out
    return step


def _normalize_step_aliases(step: dict[str, Any]) -> dict[str, Any]:
    out = _normalize_waitfor_timeout_fields(step)
    sop = str(out.get("op") or out.get("action") or "").strip().lower()
    if sop in ("eval", "evaluate") and not out.get("code"):
        for alias in ("js", "script", "expression", "expr"):
            if out.get(alias) is not None:
                out = dict(out)
                out["code"] = str(out.pop(alias))
                break
    elif sop in ("click", "longpress", "long_press", "hold", "move", "hover", "cursor", "point", "select", "upload"):
        if not any(out.get(k) is not None for k in ("uid", "ref", "target", "selector", "css", "locator", "label", "id", "name", "x", "y", "rx", "ry")):
            if out.get("text") is not None:
                out = dict(out)
                out["target"] = str(out.pop("text"))
    return out


def normalize_step_dict(step: dict[str, Any]) -> dict[str, Any]:
    """Expand single-verb shorthand steps (e.g. {'click': '@u1'}, {'wait': 300}, {'key': 'Enter'})."""
    if not isinstance(step, dict):
        return step
    if step.get("op") or step.get("action"):
        return _normalize_step_aliases(step)
    for verb, param_key in _SHORTHAND_STEP_VERBS:
        matched_key = verb if verb in step else (verb.lower() if verb.lower() in step else None)
        if matched_key is None:
            continue
        raw_val = step[matched_key]
        out = {k: v for k, v in step.items() if k != matched_key}
        out["op"] = verb
        if isinstance(raw_val, dict):
            for rk, rv in raw_val.items():
                out.setdefault(rk, rv)
        elif param_key and not isinstance(raw_val, bool) and raw_val is not None:
            out.setdefault(param_key, raw_val)
        return _normalize_step_aliases(out)
    return step


def visual_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Remove executable fields before crossing either daemon or browser transport."""
    steps = req.get("steps", [])
    ops = ("annotate", "clearAnnotations", "guide", "dryRun")
    visual = None
    if isinstance(steps, list):
        visual = next((s for s in steps if isinstance(s, dict) and s.get("op") in ops), None)
    if not visual and not any(k in req for k in ops[:3]):
        if not req.get("dryRun") or (not steps and ("cleanupTabs" in req or "sweepTabs" in req)):
            return None
    result = {k: req[k] for k in (
        "agent", "cursor", "session", "tab", "app", "surface", "window", "windowIndex", "windowId",
        "url", "windowUrl", "mode", "chromeTabId", "profile", "fullPage", "includeWebArea", "rootUid",
        "allowCrossSpace", "includeInCapture", "ttlMs"
    ) if k in req}
    if visual and not req.get("dryRun"):
        if len(steps) != 1:
            raise ValueError("send annotation operations separately from action steps")
        op = visual["op"]
        for key in ("ttlMs", "includeInCapture"):
            if key in visual:
                result[key] = visual[key]
        if op == "annotate":
            req = {"annotate": visual.get("items")}
        elif op == "clearAnnotations":
            req = {"clearAnnotations": visual.get("ids", True)}
        else:
            req = {"guide": visual.get("steps")}
    if req.get("dryRun") or "guide" in req:
        plan = req.get("guide", req.get("previewSteps", steps))
        if not isinstance(plan, list) or not all(isinstance(s, dict) for s in plan):
            raise ValueError("dryRun requires an array of step objects")
        # A renderer only needs geometry, action names and coaching captions.
        # In particular, never send fill values, eval source or local upload paths.
        targets = []
        for raw in plan:
            step = normalize_step_dict(raw)
            if isinstance(step.get("target"), dict):
                step = {**step, **step["target"]}
                step.pop("target", None)
            target = {k: step[k] for k in (
                "op", "action", "uid", "ref", "target", "selector", "name", "label", "role", "index",
                "x", "y", "w", "h", "rx", "ry", "caption", "css", "locator", "id"
            ) if k in step}
            if not (step.get("op") or step.get("action")) and "text" in step:
                target.setdefault("caption", step["text"])
            targets.append(target)
        result.update(dryRun=True, previewSteps=targets)
    elif "annotate" in req:
        items = req["annotate"]
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise ValueError("annotate requires an array of items")
        result["annotate"] = [
            {**item, "target": {"target": item["target"]}} if isinstance(item.get("target"), str) else item
            for item in items
        ]
    else:
        ids = req["clearAnnotations"]
        if ids is not True and not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
            raise ValueError("clearAnnotations requires true or an array of IDs")
        result["clearAnnotations"] = ids
    return result


def validate_execution(req: dict[str, Any], *, native: bool) -> None:
    if req.get("observe", "diff") not in ("header", "verify", "diff", "article", "none"):
        raise ValueError("observe must be header, verify, diff, article or none")
    if "abortOnModal" in req and not isinstance(req["abortOnModal"], bool):
        raise ValueError("abortOnModal must be boolean")
    keys = {"axLabel", "ocrText", "visualChange"} if native else {"text", "selector", "urlContains", "js"}
    for obj in [req, *(req.get("steps") or [])]:
        if not isinstance(obj, dict) or "expect" not in obj:
            continue
        spec = obj["expect"]
        if not isinstance(spec, dict) or not keys.intersection(spec) or spec.keys() - keys - {"timeoutMs"}:
            raise ValueError("expect requires " + ", ".join(sorted(keys)))
        for key in keys.intersection(spec):
            value = spec[key]
            valid = value is True if key == "visualChange" else isinstance(value, str) and value.strip()
            if not valid:
                raise ValueError(f"invalid expect.{key}")
        timeout = spec.get("timeoutMs", 3000)
        if type(timeout) is not int or timeout < 0:
            raise ValueError("expect.timeoutMs must be a nonnegative integer")


def expect_wait_s(req: dict[str, Any]) -> float:
    spec = req.get("expect")
    ms = spec.get("timeoutMs", 3000) if isinstance(spec, dict) else 0
    return ms / 1000 if type(ms) is int and ms > 0 else 0.0


def step_wait_ms(step: dict[str, Any], *, guarded: bool = False) -> float:
    """Use the normalized step the runtime sees, including zero and the page default."""
    op = str(step.get("op") or step.get("action") or "").strip().lower()
    if op == "waitfor":
        keys = ("timeoutMs", "ms")
    elif op in ("wait", "sleep", "delay", "settle"):
        keys = ("ms",)
    elif guarded:
        return 0.0
    else:
        keys = ("timeoutMs", "timeout", "ms")
    for key in keys:
        value = step.get(key)
        if value is None:
            continue
        try:
            ms = float(value)
        except (TypeError, ValueError, OverflowError):
            ms = math.nan
        if not math.isfinite(ms):
            if guarded:
                raise ValueError("[WAIT_FAILED] Cannot determine the guarded wait duration")
            continue
        if op == "waitfor":
            return min(120000.0, max(0.0, ms))
        if ms > 0:
            return ms
    if op == "waitfor":
        return 5000.0
    return 0.0


def peer_pid(conn: Any) -> int | None:
    """PID of the process on the other end of a connected IPC socket, if supported."""
    from fmu.platform import get_platform_backend

    return get_platform_backend().process_inspector.resolve_peer_pid(conn)


FORM_ORIGIN_KEYS = ("targetOrigin", "target_origin", "expectedOrigin", "expected_origin")


def upload_paths(step: dict[str, Any]) -> Any:
    """Read paths only for an explicit upload or a resolved file input."""
    return step.get("files", step.get("value", step.get("text")))


def has_form_steps(steps: list[dict[str, Any]]) -> bool:
    return any(
        step.get("files") or str(step.get("op") or step.get("action")).strip().lower()
        in ("fill", "set", "type", "select", "upload")
        for step in steps
    )


def requires_form_target(req: dict[str, Any]) -> bool:
    # REPL calls can run a previously bound method or flush a pending form.
    # The current code string alone cannot identify that operation.
    if req.get("code") or req.get("prepareAutofill") is not None or req.get("autofillPlan") is not None:
        return True
    if req.get("steps"):
        steps = [normalize_step_dict(s) for s in req["steps"] if isinstance(s, dict)]
        if has_form_steps(steps):
            return True
        for source in (req, *steps):
            if ("chromeTabId" in source or "formDocument" in source or any(k in source for k in FORM_ORIGIN_KEYS)
                    or str(source.get("op") or source.get("action")).strip().lower() in ("webmcp", "calltool")):
                return True
    return any(requires_form_target(sub) for sub in req.get("parallel") or [] if isinstance(sub, dict))


def requires_condition_wait(req: dict[str, Any]) -> bool:
    # Handle methods fail at attribute lookup on an older interpreter.
    # Structured steps instead need a capable peer before dispatch.
    macro = req.get("saveMacro")
    if isinstance(macro, dict) and requires_condition_wait(macro):
        return True
    return any(
        normalize_step_dict(step).get("required")
        for step in req.get("steps") or [] if isinstance(step, dict)
    ) or any(requires_condition_wait(sub) for sub in req.get("parallel") or [] if isinstance(sub, dict))
