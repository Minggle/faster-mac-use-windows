# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""CDP key/input/eval/iframe helpers, URL/step normalizers, and preview utilities for Faster Mac Use."""

from __future__ import annotations

import base64
import json
import os
import random
from pathlib import Path
import re
import struct
import sys
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

from fmu.browser_runtime_js import _IFRAME_PROBE_JS
from fmu.platform import get_platform_backend
from fmu.prefs import load_prefs

if TYPE_CHECKING:
    from fmu.browser_session import BrowserTabSession

_HAS_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_LINE_UID_RE = re.compile(r"^(?:[+~-] )?(@u\d+) ")

try:
    from playwright.sync_api import Error as _PlaywrightError
except ImportError:
    _PlaywrightError = None  # type: ignore[assignment]

_BROWSER_OPS_ERRORS: tuple[type[BaseException], ...] = (
    (OSError, RuntimeError, TimeoutError, ValueError, KeyError, AttributeError, TypeError, _PlaywrightError)
    if _PlaywrightError is not None
    else (OSError, RuntimeError, TimeoutError, ValueError, KeyError, AttributeError, TypeError)
)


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


def _url_matches_target(live_url: str | None, requested_url: str | None) -> bool:
    live = str(live_url or "").strip()
    req = str(requested_url or "").strip()
    if not live or not req or req in ("about:blank", "*"):
        return False
    if live == req:
        return True
    live_l = live.lower()
    req_l = req.lower()
    if not _HAS_SCHEME_RE.match(req):
        stripped = re.sub(r"^/+|/+$", "", req_l)
        return bool(stripped) and stripped in live_l
    if req.endswith("/") and live == req[:-1]:
        return True
    if live.endswith("/") and req == live[:-1]:
        return True
    try:
        lp = urlparse(live)
        rp = urlparse(req)
        lh = (lp.hostname or "").lower().removeprefix("www.")
        rh = (rp.hostname or "").lower().removeprefix("www.")
        if lh and lh == rh and (rp.path in ("", "/")) and not rp.query and not rp.fragment:
            return True
    except ValueError:
        pass
    return False


def _same_origin_and_path(u1: str | None, u2: str | None) -> bool:
    if not u1 or not u2:
        return False
    try:
        p1 = urlparse(str(u1))
        p2 = urlparse(str(u2))
        if not p1.scheme or not p1.netloc:
            return False
        return (
            p1.scheme.lower() == p2.scheme.lower()
            and p1.netloc.lower() == p2.netloc.lower()
            and (p1.path.rstrip("/") or "/") == (p2.path.rstrip("/") or "/")
        )
    except ValueError:
        return False


def _fnv1a32(text: str) -> str:
    """Compute unsigned 32-bit FNV-1a hex digest matching JS charCodeAt hashes."""
    h = 0x811C9DC5
    for (unit,) in struct.iter_unpack("<H", text.encode("utf-16-le", errors="surrogatepass")):
        h ^= unit
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f"{h:08x}"


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def _normalize_field_value(text: str) -> str:
    """Strip spaces, dashes, and slashes for formatted PAN/expiry comparison."""
    return re.sub(r"[\s\-/]+", "", str(text or ""))


_CDP_SPECIAL_KEYS: dict[str, tuple[str, str, int, str | None]] = {
    "backspace": ("Backspace", "Backspace", 8, None),
    "tab": ("Tab", "Tab", 9, None),
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "escape": ("Escape", "Escape", 27, None),
    "esc": ("Escape", "Escape", 27, None),
    "space": (" ", "Space", 32, " "),
    "end": ("End", "End", 35, None),
    "home": ("Home", "Home", 36, None),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, None),
    "left": ("ArrowLeft", "ArrowLeft", 37, None),
    "arrowup": ("ArrowUp", "ArrowUp", 38, None),
    "up": ("ArrowUp", "ArrowUp", 38, None),
    "arrowright": ("ArrowRight", "ArrowRight", 39, None),
    "right": ("ArrowRight", "ArrowRight", 39, None),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, None),
    "down": ("ArrowDown", "ArrowDown", 40, None),
    "delete": ("Delete", "Delete", 46, None),
    "del": ("Delete", "Delete", 46, None),
}

_CDP_CHAR_KEYS: dict[str, tuple[str, int, bool]] = {
    " ": ("Space", 32, False),
    "-": ("Minus", 189, False),
    "_": ("Minus", 189, True),
    "=": ("Equal", 187, False),
    "+": ("Equal", 187, True),
    "[": ("BracketLeft", 219, False),
    "{": ("BracketLeft", 219, True),
    "]": ("BracketRight", 221, False),
    "}": ("BracketRight", 221, True),
    "\\": ("Backslash", 220, False),
    "|": ("Backslash", 220, True),
    ";": ("Semicolon", 186, False),
    ":": ("Semicolon", 186, True),
    "'": ("Quote", 222, False),
    '"': ("Quote", 222, True),
    ",": ("Comma", 188, False),
    "<": ("Comma", 188, True),
    ".": ("Period", 190, False),
    ">": ("Period", 190, True),
    "/": ("Slash", 191, False),
    "?": ("Slash", 191, True),
    "`": ("Backquote", 192, False),
    "~": ("Backquote", 192, True),
    "!": ("Digit1", 49, True),
    "@": ("Digit2", 50, True),
    "#": ("Digit3", 51, True),
    "$": ("Digit4", 52, True),
    "%": ("Digit5", 53, True),
    "^": ("Digit6", 54, True),
    "&": ("Digit7", 55, True),
    "*": ("Digit8", 56, True),
    "(": ("Digit9", 57, True),
    ")": ("Digit0", 48, True),
}


def _parse_cdp_key_spec(raw_key: str) -> dict[str, Any]:
    """Translate a key or modifier chord into CDP Input.dispatchKeyEvent fields."""
    key_str = str(raw_key or "Enter")
    modifiers = 0
    if len(key_str) > 1 and "+" in key_str:
        parts = [p.strip() for p in key_str.split("+") if p.strip()]
        if key_str.endswith("+") and parts:
            parts.append("+")
        main = parts[-1] if parts else key_str
        for mod in parts[:-1]:
            m = mod.lower()
            if m in ("alt", "opt", "option"):
                modifiers |= 1
            elif m in ("ctrl", "control"):
                modifiers |= 2
            elif m in ("meta", "cmd", "command", "super"):
                modifiers |= 4
            elif m == "shift":
                modifiers |= 8
            elif m == "cmdorctrl":
                modifiers |= get_platform_backend().browser_paths.cmd_or_ctrl_cdp_modifier()
    else:
        main = key_str

    low = main.lower()
    commands: list[str] = []
    if low in _CDP_SPECIAL_KEYS:
        key_val, code, vk, txt = _CDP_SPECIAL_KEYS[low]
        if modifiers == 0 and low == "backspace":
            commands = ["deleteBackward"]
        elif modifiers == 0 and low in ("delete", "del"):
            commands = ["deleteForward"]
        return {
            "key": key_val,
            "code": code,
            "vk": vk,
            "modifiers": modifiers,
            "text": txt if (modifiers & 7) == 0 else None,
            "unmodifiedText": txt if (modifiers & 7) == 0 else None,
            "commands": commands,
        }

    if len(main) == 1:
        ch = main
        if "0" <= ch <= "9":
            code = f"Digit{ch}"
            vk = ord(ch)
        elif "a" <= ch.lower() <= "z":
            if ch.isupper():
                modifiers |= 8
            elif modifiers & 8:
                ch = ch.upper()
            code = f"Key{ch.upper()}"
            vk = ord(ch.upper())
            if (modifiers & (4 | 2)) and not (modifiers & (1 | 8)) and ch.lower() == "a":
                commands = ["selectAll"]
        elif ch in _CDP_CHAR_KEYS:
            code, vk, need_shift = _CDP_CHAR_KEYS[ch]
            if need_shift:
                modifiers |= 8
        else:
            code = ""
            vk = ord(ch.upper()) if ord(ch) < 128 else 0
        no_cmd = (modifiers & (1 | 2 | 4)) == 0
        txt = ch if no_cmd and ord(ch) >= 32 else None
        unmod = (ch.lower() if "A" <= ch <= "Z" else ch) if no_cmd and ord(ch) >= 32 else None
        return {
            "key": ch,
            "code": code,
            "vk": vk,
            "modifiers": modifiers,
            "text": txt,
            "unmodifiedText": unmod,
            "commands": commands,
        }

    return {
        "key": main,
        "code": main,
        "vk": 0,
        "modifiers": modifiers,
        "text": None,
        "unmodifiedText": None,
        "commands": commands,
    }


def _short_menubar_target(raw_url: str | None) -> str:
    if not raw_url or raw_url in ("about:blank", "*"):
        return "Chrome"
    try:
        parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if not host:
            return "Chrome"
        if host in ("127.0.0.1", "localhost") and parsed.path and parsed.path != "/":
            return f"{host}{parsed.path}"[:18]
        return host[:18]
    except Exception:
        return "Chrome"

_PREVIEW_FILE_LOCK = threading.Lock()
_PREVIEW_SEQ = 0
_SCREENSHOT_SEQ = 0


def _preview_enabled() -> bool:
    if os.environ.get("FMU_PREVIEW") == "0" or os.environ.get("FMU_MENUBAR") == "0":
        return False
    prefs = load_prefs()
    return prefs.get("liveView", sys.platform != "win32") is not False and prefs.get("livePreview", True) is not False


def _write_web_preview_b64(b64_data: str | None) -> str | None:
    global _PREVIEW_SEQ
    if not b64_data or len(b64_data) < 64 or not _preview_enabled():
        return None
    try:
        raw = base64.b64decode(b64_data)
        if len(raw) < 48:
            return None
        final_path = get_platform_backend().status_notifier.preview_image_path()
        if final_path is None:
            return None
        final_path.parent.mkdir(parents=True, exist_ok=True)
        with _PREVIEW_FILE_LOCK:
            _PREVIEW_SEQ = (_PREVIEW_SEQ + 1) % 1_000_000
            tmp_path = final_path.parent / f"fmu-preview-web-{os.getpid()}-{_PREVIEW_SEQ & 3}.tmp.jpg"
            tmp_path.write_bytes(raw)
            os.replace(tmp_path, final_path)
            return str(final_path)
    except (ValueError, OSError):
        return None


DEFAULT_MAX_EVAL_CHARS = 16000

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


def _normalize_waitfor_timeout_fields(step: dict[str, Any]) -> dict[str, Any]:
    sop = str(step.get("op") or step.get("action") or "").lower()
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
        sop = "waitfor"
    if sop not in ("waitfor", "wait_for", "waituntil"):
        return step
    if "timeoutMs" in step:
        return step
    if "timeout_ms" in step and step["timeout_ms"] is not None:
        out = dict(step)
        out["timeoutMs"] = max(0, int(round(float(out.pop("timeout_ms")))))
        return out
    if "timeout_s" in step or "timeoutSeconds" in step:
        out = dict(step)
        raw_s = out.pop("timeout_s", None)
        if raw_s is None:
            raw_s = out.pop("timeoutSeconds", None)
        if raw_s is not None:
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


_JS_NON_EXPR_STMT_RE = re.compile(
    r"^(?:const|let|var|if|for|while|do|switch|try|throw|return|break|continue|function|class|debugger)\b"
)


def _format_eval_output_with_flag(val: Any, max_chars_override: int | None = None) -> tuple[str, bool]:
    s = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
    if max_chars_override is not None:
        max_chars = int(max_chars_override)
    else:
        try:
            max_chars = int(os.environ.get("FMU_MAX_EVAL_CHARS", str(DEFAULT_MAX_EVAL_CHARS)))
        except ValueError:
            max_chars = DEFAULT_MAX_EVAL_CHARS
    if max_chars > 0 and len(s) > max_chars:
        return (
            f"{s[:max_chars]}... "
            f"[truncated: showing {max_chars} of {len(s)} chars; set FMU_MAX_EVAL_CHARS to increase]",
            True,
        )
    return s, False


def _format_eval_output(val: Any, max_chars_override: int | None = None) -> str:
    return _format_eval_output_with_flag(val, max_chars_override=max_chars_override)[0]


def _is_navigation_error(exc_or_msg: Any) -> bool:
    msg = str(exc_or_msg or "")
    low = msg.lower()
    if any(
        tok in low
        for tok in (
            "inspected target navigated or closed",
            "inspected target navigated",
            "execution context was destroyed",
            "most likely because of a navigation",
            "cannot find context with specified id",
            "frame with the given id was not found",
            "frame was detached",
            "navigating frame was detached",
        )
    ):
        return True
    return "-32000" in low and "navigat" in low


def _scan_js_top_level_py(code: str) -> tuple[str, bool, int, bool]:
    """Scan JS code for top-level `return`, trailing semicolons, last `;` split, and top-level assignment."""
    src = code.strip()
    n = len(src)
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    escape = False
    depth = 0
    has_top_return = False
    semi_positions: list[int] = []
    i = 0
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
        if ch in ("(", "[", "{"):
            depth += 1
            i += 1
            continue
        if ch in (")", "]", "}"):
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0:
            if ch == ";":
                semi_positions.append(i)
            elif (
                ch == "r"
                and src.startswith("return", i)
                and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] in ("_", "$", ".")))
                and (i + 6 >= n or not (src[i + 6].isalnum() or src[i + 6] in ("_", "$")))
            ):
                has_top_return = True
        i += 1

    trimmed = src
    while trimmed.endswith(";"):
        trimmed = trimmed[:-1].rstrip()

    # Recompute non-trailing top-level semicolon split on trimmed
    last_semi = -1
    for pos in semi_positions:
        if pos < len(trimmed) and trimmed[pos + 1 :].strip():
            last_semi = pos

    tail_has_assign = False
    tail_stmt = trimmed[last_semi + 1 :].strip() if last_semi >= 0 else trimmed
    if tail_stmt:
        t_in_str: str | None = None
        t_esc = False
        t_depth = 0
        for idx, ch in enumerate(tail_stmt):
            if t_esc:
                t_esc = False
                continue
            if t_in_str is not None:
                if ch == "\\":
                    t_esc = True
                elif ch == t_in_str:
                    t_in_str = None
                continue
            if ch in ("'", '"', "`"):
                t_in_str = ch
                continue
            if ch in ("(", "[", "{"):
                t_depth += 1
            elif ch in (")", "]", "}"):
                t_depth = max(0, t_depth - 1)
            elif ch == "=" and t_depth == 0:
                prev_c = tail_stmt[idx - 1] if idx > 0 else ""
                next_c = tail_stmt[idx + 1] if idx + 1 < len(tail_stmt) else ""
                if prev_c not in ("=", "!", "<", ">") and next_c not in ("=", ">"):
                    tail_has_assign = True
                    break
    return trimmed, has_top_return, last_semi, tail_has_assign


def _build_js_eval_candidates(raw_code: str) -> list[str]:
    code = str(raw_code or "")
    trimmed, has_top_return, last_semi, tail_has_assign = _scan_js_top_level_py(code)
    if not trimmed:
        return [code]
    if has_top_return:
        return [code]
    candidates: list[str] = [f"return (\n{trimmed}\n)"]
    if last_semi >= 0:
        prefix = trimmed[: last_semi + 1]
        last_stmt = trimmed[last_semi + 1 :].strip()
        if last_stmt and not _JS_NON_EXPR_STMT_RE.match(last_stmt) and not tail_has_assign:
            candidates.append(f"{prefix}\nreturn (\n{last_stmt}\n);")
    candidates.append(code)
    return candidates


_GROUP_COLORS = ["blue", "purple", "cyan", "green", "orange", "pink", "yellow", "red"]
_OCR_LINE_RE = re.compile(
    r'^(@ocr\d+)\s+canvas-text\s+"([^"]+)"\s+\((-?\d+),(-?\d+)\)(?:\s+\[(\d+)x(\d+)\])?'
)


def eval_step_via_cdp(sess: BrowserTabSession, raw_code: str) -> tuple[bool, Any]:
    candidates = _build_js_eval_candidates(raw_code)

    def _send(expr_body: str) -> tuple[bool, Any]:
        wrapped = (
            "(async () => {\n"
            "  const __fmuRun = async () => {\n"
            f"{expr_body}\n"
            "  };\n"
            "  const __rawVal = await __fmuRun();\n"
            "  const __val = typeof __rawVal === 'function' ? await __rawVal() : __rawVal;\n"
            "  if (__val === undefined) return { __fmuEvalBox: true, hasValue: false, raw: null };\n"
            "  if (__val === null || typeof __val === 'string' || typeof __val === 'number' || typeof __val === 'boolean') {\n"
            "    return { __fmuEvalBox: true, hasValue: true, raw: __val };\n"
            "  }\n"
            "  if (typeof __val === 'bigint') {\n"
            "    return { __fmuEvalBox: true, hasValue: true, raw: String(__val) };\n"
            "  }\n"
            "  try {\n"
            "    const __seen = new WeakSet();\n"
            "    const __s = JSON.stringify(__val, (_k, v) => {\n"
            "      if (typeof v === 'bigint') return String(v);\n"
            "      if (v && typeof v === 'object') { if (__seen.has(v)) return '[Circular]'; __seen.add(v); }\n"
            "      return v;\n"
            "    });\n"
            "    if (__s !== undefined) return { __fmuEvalBox: true, hasValue: true, raw: JSON.parse(__s) };\n"
            "  } catch (_) {}\n"
            "  return { __fmuEvalBox: true, hasValue: true, raw: String(__val) };\n"
            "})()"
        )
        cdp_res = sess._raw_cdp.send(
            "Runtime.evaluate",
            {
                "expression": wrapped,
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
        if isinstance(cdp_res, dict) and cdp_res.get("exceptionDetails"):
            exc_det = cdp_res["exceptionDetails"]
            res_obj = cdp_res.get("result") or {}
            desc = res_obj.get("description") or exc_det.get("text") or "Runtime.evaluate error"
            raise RuntimeError(str(desc))
        if isinstance(cdp_res, dict) and isinstance(cdp_res.get("result"), dict):
            val = cdp_res["result"].get("value")
            if isinstance(val, dict) and val.get("__fmuEvalBox") is True:
                return bool(val.get("hasValue")), val.get("raw")
            if "value" in cdp_res["result"]:
                return True, val
        return False, None

    last_err: Exception | None = None
    for idx, cand in enumerate(candidates):
        try:
            return _send(cand)
        except Exception as exc:
            last_err = exc
            if idx + 1 < len(candidates) and "SyntaxError" in str(exc):
                continue
            raise
    if last_err is not None:
        raise last_err
    return False, None


def _bezier_point(t: float, p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float]) -> tuple[float, float]:
    u = 1.0 - t
    return (
        u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
        u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1],
    )


def _ease_in_out(t: float) -> float:
    # smoothstep-ish acceleration: slow start, fast middle, slow end
    return t * t * (3.0 - 2.0 * t) if t < 1.0 else 1.0


def humanized_mouse_path(
    x0: float, y0: float, x1: float, y1: float, rng: random.Random
) -> list[tuple[float, float, float]]:
    """Human-like cursor approach: cubic Bezier with perpendicular bow,
    ease-in-out velocity (fast when far, slow near the target), ~85Hz sampling,
    and sub-pixel jitter. Returns (x, y, delay_before_this_move_ms) points."""
    import math

    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 2.0:
        return [(x1, y1, 0.0)]
    # Fitts's law-ish movement time: a + b * log2(D/W + 1), target width ~28px
    total_ms = 120.0 + 190.0 * math.log2(dist / 28.0 + 1.0) + rng.uniform(-30.0, 60.0)
    total_ms = max(180.0, min(900.0, total_ms))
    steps = max(6, min(48, int(total_ms / rng.uniform(9.0, 13.0))))
    # control points bow the path off the straight line like a real wrist arc
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    nx, ny = (-dy / dist, dx / dist) if dist else (0.0, 0.0)
    bow = rng.uniform(-0.28, 0.28) * dist
    along1 = rng.uniform(0.2, 0.4)
    along2 = rng.uniform(0.55, 0.85)
    c1 = (x0 + dx * along1 + nx * bow, y0 + dy * along1 + ny * bow)
    c2 = (x0 + dx * along2 - nx * bow * rng.uniform(0.1, 0.5), y0 + dy * along2 - ny * bow * rng.uniform(0.1, 0.5))
    pts: list[tuple[float, float, float]] = []
    prev_t = 0.0
    for i in range(1, steps + 1):
        t = i / steps
        te = _ease_in_out(t)
        bx, by = _bezier_point(te, (x0, y0), c1, c2, (x1, y1))
        # humans don't land pixel-perfect: small noise, shrinking near target
        noise = (1.0 - te) * 1.6 + 0.25
        bx += rng.uniform(-noise, noise)
        by += rng.uniform(-noise, noise)
        delay = (te - prev_t) * total_ms
        prev_t = te
        pts.append((bx, by, max(4.0, delay)))
    pts[-1] = (x1, y1, pts[-1][2])
    return pts


def dispatch_cdp_humanized_click(sess: BrowserTabSession, x: float, y: float) -> float:
    """Trusted human-like click for behavioral-analysis-sensitive targets
    (CAPTCHA checkboxes): random click point in a small region, curved Bezier
    approach from the last cursor position, hover dwell, natural press hold.
    Returns the total elapsed ms so callers can budget grace windows."""
    rng = random.SystemRandom()
    t_start = time.monotonic()
    tx = x + rng.uniform(-3.5, 3.5)
    ty = y + rng.uniform(-2.5, 2.5)
    last = getattr(sess, "_last_mouse_pos", None)
    if isinstance(last, (tuple, list)) and len(last) == 2:
        x0, y0 = float(last[0]), float(last[1])
        # if the cursor is already on the checkbox, back off to a plausible prior spot
        if abs(x0 - tx) < 20 and abs(y0 - ty) < 15:
            x0 = tx - rng.uniform(90, 260)
            y0 = ty - rng.uniform(60, 180)
    else:
        x0 = tx - rng.uniform(110, 320)
        y0 = ty - rng.uniform(70, 200)
    x0 = max(2.0, x0)
    y0 = max(2.0, y0)
    path = humanized_mouse_path(x0, y0, tx, ty, rng)
    for px, py, delay_ms in path:
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        sess._raw_cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": px, "y": py, "button": "none"})
    sess._last_mouse_pos = (tx, ty)
    # hover dwell over the checkbox like a real hand settling (300-700ms)
    time.sleep(rng.uniform(0.28, 0.7))
    if rng.random() < 0.6:
        jx = tx + rng.uniform(-0.8, 0.8)
        jy = ty + rng.uniform(-0.8, 0.8)
        sess._raw_cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": jx, "y": jy, "button": "none"})
        time.sleep(rng.uniform(0.03, 0.11))
    sess._raw_cdp.send(
        "Input.dispatchMouseEvent",
        {"type": "mousePressed", "x": tx, "y": ty, "button": "left", "buttons": 1, "clickCount": 1},
    )
    time.sleep(rng.uniform(0.055, 0.13))
    # real hands drift a pixel or two between press and release
    sess._raw_cdp.send(
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": tx + rng.uniform(-1.2, 1.2), "y": ty + rng.uniform(-1.0, 1.0), "button": "left", "buttons": 0, "clickCount": 1},
    )
    return (time.monotonic() - t_start) * 1000.0


def dispatch_cdp_mouse_click(sess: BrowserTabSession, x: float, y: float) -> None:
    sess._raw_cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none"})
    sess._raw_cdp.send(
        "Input.dispatchMouseEvent",
        {"type": "mousePressed", "x": x, "y": y, "button": "left", "buttons": 1, "clickCount": 1},
    )
    sess._raw_cdp.send(
        "Input.dispatchMouseEvent",
        {"type": "mouseReleased", "x": x, "y": y, "button": "left", "buttons": 0, "clickCount": 1},
    )

def dispatch_cdp_key(sess: BrowserTabSession, raw_key: str) -> None:
    ks = _parse_cdp_key_spec(raw_key)
    down_params: dict[str, Any] = {
        "type": "keyDown",
        "key": ks["key"],
        "code": ks["code"],
        "windowsVirtualKeyCode": ks["vk"],
        "nativeVirtualKeyCode": ks["vk"],
        "modifiers": ks["modifiers"],
    }
    if ks.get("text") is not None:
        down_params["text"] = ks["text"]
        down_params["unmodifiedText"] = ks["unmodifiedText"]
    if ks.get("commands"):
        down_params["commands"] = ks["commands"]
    up_params: dict[str, Any] = {
        "type": "keyUp",
        "key": ks["key"],
        "code": ks["code"],
        "windowsVirtualKeyCode": ks["vk"],
        "nativeVirtualKeyCode": ks["vk"],
        "modifiers": ks["modifiers"],
    }
    sess._raw_cdp.send("Input.dispatchKeyEvent", down_params)
    sess._raw_cdp.send("Input.dispatchKeyEvent", up_params)

def dispatch_cdp_text_keys(sess: BrowserTabSession, text: str) -> None:
    for ch in text.replace("\r\n", "\n"):
        if ch in ("\n", "\r"):
            dispatch_cdp_key(sess, "Enter")
        elif 32 <= ord(ch) <= 126:
            ks = _parse_cdp_key_spec(ch)
            down_params: dict[str, Any] = {
                "type": "keyDown",
                "key": ch,
                "code": ks["code"],
                "windowsVirtualKeyCode": ks["vk"],
                "nativeVirtualKeyCode": ks["vk"],
                "modifiers": ks["modifiers"],
                "text": ch,
                "unmodifiedText": ch.lower() if "A" <= ch <= "Z" else ch,
            }
            up_params: dict[str, Any] = {
                "type": "keyUp",
                "key": ch,
                "code": ks["code"],
                "windowsVirtualKeyCode": ks["vk"],
                "nativeVirtualKeyCode": ks["vk"],
                "modifiers": ks["modifiers"],
            }
            sess._raw_cdp.send("Input.dispatchKeyEvent", down_params)
            sess._raw_cdp.send("Input.dispatchKeyEvent", up_params)
        else:
            sess._raw_cdp.send("Input.insertText", {"text": ch})
        time.sleep(0.005)

def prep_cdp_iframe_target(sess: BrowserTabSession, spec: dict[str, Any]) -> dict[str, Any]:
    uid = str(spec.get("uid") or spec.get("label") or "iframe")
    try:
        prep = sess._raw_page.evaluate(
            "s => (window.__fmu && typeof window.__fmu.prepIframeTarget === 'function' ? window.__fmu.prepIframeTarget(s) : null)",
            {
                "uid": spec.get("uid"),
                "frameSrc": spec.get("frameSrc"),
                "frameName": spec.get("frameName"),
                "frameTitle": spec.get("frameTitle"),
                "frameIndex": spec.get("frameIndex"),
            },
        )
    except _BROWSER_OPS_ERRORS:
        prep = None
    if isinstance(prep, dict):
        if prep.get("inViewport") is False:
            raise RuntimeError(f"cross-origin iframe {uid} is outside visible viewport")
        out = dict(spec)
        if prep.get("x") is not None and prep.get("y") is not None:
            out["x"] = float(prep["x"])
            out["y"] = float(prep["y"])
        if isinstance(prep.get("frameIndex"), int) and prep["frameIndex"] >= 0:
            out["frameIndex"] = prep["frameIndex"]
        return out
    return spec

def probe_playwright_iframe(
    sess: BrowserTabSession,
    spec: dict[str, Any],
    action: str,
    value: str = "",
    *,
    target_frame: Any = None,
) -> tuple[dict[str, Any], Any]:
    frame_src = str(spec.get("frameSrc") or "").strip()
    if frame_src and not _HAS_SCHEME_RE.match(frame_src):
        try:
            page_url = str(sess._raw_page.url or "").strip()
            if page_url and _HAS_SCHEME_RE.match(page_url):
                frame_src = urljoin(page_url, frame_src)
        except _BROWSER_OPS_ERRORS:
            pass
    frame_name = str(spec.get("frameName") or "").strip()
    want_frame_idx = spec.get("frameIndex")
    has_valid_idx = isinstance(want_frame_idx, int) and not isinstance(want_frame_idx, bool) and want_frame_idx >= 0
    exp_norm = _normalize_field_value(value)
    arg = {
        "action": action,
        "expectedHash": _fnv1a32(value),
        "expectedLen": _utf16_length(value),
        "expectedNormHash": _fnv1a32(exp_norm),
        "expectedNormLen": _utf16_length(exp_norm),
    }
    if target_frame is not None:
        try:
            out = target_frame.evaluate(_IFRAME_PROBE_JS, arg)
            if isinstance(out, dict):
                return out, target_frame
        except _BROWSER_OPS_ERRORS:
            pass
        return {"matched": False}, target_frame
    if not frame_src and not frame_name and not has_valid_idx:
        return {"matched": False}, None
    try:
        frames = [f for f in sess._raw_page.frames if f != sess._raw_page.main_frame]
    except _BROWSER_OPS_ERRORS:
        return {"matched": False}, None
    ranked: list[tuple[int, Any]] = []
    for f in frames:
        try:
            f_url = str(f.url or "")
            f_name = str(f.name or "")
        except _BROWSER_OPS_ERRORS:
            continue
        if frame_name and f_name != frame_name:
            continue
        score = 0
        if frame_src:
            if f_url == frame_src:
                score = 100 + (10 if (frame_name and f_name == frame_name) else 0)
            elif _same_origin_and_path(f_url, frame_src):
                score = 80 + (10 if (frame_name and f_name == frame_name) else 0)
            else:
                continue
        elif frame_name:
            score = 60
        else:
            score = 40
        ranked.append((score, f))
    ranked.sort(key=lambda item: item[0], reverse=True)
    best_res: dict[str, Any] = {"matched": False}
    best_rank: tuple[int, int, int, int] = (-1, -1, -1, -1)
    best_frame: Any = None
    for score, f in ranked:
        try:
            out = f.evaluate(_IFRAME_PROBE_JS, arg)
        except _BROWSER_OPS_ERRORS:
            continue
        if not isinstance(out, dict) or not out.get("matched"):
            continue
        if not frame_src and not frame_name and has_valid_idx and out.get("frameIndex") != want_frame_idx:
            continue
        exact_idx = (
            1
            if (
                isinstance(want_frame_idx, int)
                and not isinstance(want_frame_idx, bool)
                and out.get("frameIndex") == want_frame_idx
            )
            else 0
        )
        focused_edit = 1 if (out.get("hasFocus") and out.get("activeIsEditable")) else 0
        focused = 1 if out.get("hasFocus") else 0
        cand_rank = (exact_idx, score, focused_edit, focused)
        if not best_res.get("matched") or cand_rank > best_rank:
            best_res = out
            best_rank = cand_rank
            best_frame = f
    return best_res, best_frame

def focus_cdp_iframe_field(
    sess: BrowserTabSession, spec: dict[str, Any], action: str, target_frame: Any
) -> None:
    result, _ = probe_playwright_iframe(sess, spec, action, target_frame=target_frame)
    if result.get("matched") and not result["activeIsEditable"]:
        raise RuntimeError("cross-origin iframe field did not receive focus")

def clear_cdp_focused_input(
    sess: BrowserTabSession,
    spec: dict[str, Any],
    *,
    target_frame: Any = None,
) -> None:
    select_all_key = get_platform_backend().browser_paths.select_all_chord()
    dispatch_cdp_key(sess, select_all_key)
    dispatch_cdp_key(sess, "Backspace")
    dispatch_cdp_key(sess, "Delete")
    time.sleep(0.02)
    st, _ = probe_playwright_iframe(sess, spec, "verify", "", target_frame=target_frame)
    if st.get("matched") and int(st.get("curLen") or 0) > 0:
        focus_cdp_iframe_field(sess, spec, "focus_and_select", target_frame)
        dispatch_cdp_key(sess, "Backspace")
        time.sleep(0.015)
        st2, _ = probe_playwright_iframe(sess, spec, "verify", "", target_frame=target_frame)
        if st2.get("matched") and int(st2.get("curLen") or 0) > 0:
            focus_cdp_iframe_field(sess, spec, "force_clear", target_frame)

def dispatch_cdp_input(sess: BrowserTabSession, spec: dict[str, Any]) -> None:
    kind = str(spec.get("kind") or "fill")
    if kind == "key":
        dispatch_cdp_key(sess, str(spec.get("key") or "Enter"))
        return
    if kind == "type":
        dispatch_cdp_text_keys(sess, str(spec.get("value") or ""))
        return

    spec = prep_cdp_iframe_target(sess, spec)
    x = float(spec["x"])
    y = float(spec["y"])
    value = str(spec.get("value") or "")
    clear = bool(spec.get("clear", True))
    uid = str(spec.get("uid") or spec.get("label") or "iframe")
    dispatch_cdp_mouse_click(sess, x, y)
    time.sleep(0.03)
    _probe_res, pinned_frame = probe_playwright_iframe(sess, spec, "probe")
    focus_cdp_iframe_field(sess, spec, "focus_and_select", pinned_frame)
    if clear:
        clear_cdp_focused_input(sess, spec, target_frame=pinned_frame)
    if value:
        sess._raw_cdp.send("Input.insertText", {"text": value})
        time.sleep(0.025)
    verify_res, _ = probe_playwright_iframe(sess, spec, "verify", value, target_frame=pinned_frame)
    if verify_res.get("matched") and not verify_res.get("verified") and not verify_res.get("masked_unverifiable"):
        focus_cdp_iframe_field(sess, spec, "focus_and_select", pinned_frame)
        clear_cdp_focused_input(sess, spec, target_frame=pinned_frame)
        if value:
            dispatch_cdp_text_keys(sess, value)
            time.sleep(0.025)
        verify_res, _ = probe_playwright_iframe(sess, spec, "verify", value, target_frame=pinned_frame)
    if verify_res.get("masked_unverifiable"):
        raise RuntimeError(f"cross-origin iframe verification failed for {uid} (masked_unverifiable)")
    if verify_res.get("matched") and not verify_res.get("verified"):
        exp_len = _utf16_length(_normalize_field_value(value))
        act_len = int(verify_res.get("actualNormLen") or 0)
        raise RuntimeError(
            f"cross-origin iframe verification failed for {uid} (expected_len={exp_len}, actual_len={act_len})"
        )
