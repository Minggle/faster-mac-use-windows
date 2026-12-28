# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Multi-layer decoded step-path byte-preserving codec for nested request parameters.

Supports step paths like:
  ["form:f.req", "json:/1", "json:/0/1/0/0"]
  ["query:state", "b64", "json:/filters/0"]
  ["body", "wire:protobuf", "json:/0/text"]
  ["path:2"]
  ["header:x-custom"]

Splicing (`set_at`) re-encodes ONLY the mutated span and preserves exact key order,
whitespace, big-integer precision, RestLi parentheses, and site-specific percent-encoding.
"""
from __future__ import annotations

import base64
import copy
import json
import re
from typing import Any
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlparse, urlunparse

from fmu.site_wire import LosslessWireError, decode_wire, detect_wire_format, encode_wire


class StepPathError(ValueError):
    """Raised when a step path cannot be resolved or spliced."""


_INDEXED_STEP_RE = re.compile(r"^(query|form)(?:\[(\d+)\])?:(.*)$")


# --- Exact JSON span locator (RFC 6901) -----------------------------------------------------------

def _decode_json_pointer(pointer: str) -> list[str]:
    if pointer == "" or pointer == "/":
        return [] if pointer == "" else [""]
    if not pointer.startswith("/"):
        raise StepPathError(f"JSON pointer must start with '/': {pointer!r}")
    return [tok.replace("~1", "/").replace("~0", "~") for tok in pointer[1:].split("/")]


def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _scan_json_string_end(text: str, pos: int) -> int:
    if pos >= len(text) or text[pos] != '"':
        raise StepPathError(f"Expected JSON string at offset {pos}")
    pos += 1
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch == "\\":
            pos += 2
            continue
        if ch == '"':
            return pos + 1
        pos += 1
    raise StepPathError("Unterminated JSON string")


def json_value_end(text: str, start: int) -> int:
    """Return the exact exclusive end index of the JSON value starting at `start`."""
    pos = _skip_ws(text, start)
    n = len(text)
    if pos >= n:
        raise StepPathError("Unexpected end of JSON")
    ch = text[pos]
    if ch == '"':
        return _scan_json_string_end(text, pos)
    if ch == "{":
        pos = _skip_ws(text, pos + 1)
        if pos < n and text[pos] == "}":
            return pos + 1
        while True:
            key_end = _scan_json_string_end(text, pos)
            pos = _skip_ws(text, key_end)
            if pos >= n or text[pos] != ":":
                raise StepPathError(f"Expected ':' at offset {pos}")
            val_end = json_value_end(text, pos + 1)
            pos = _skip_ws(text, val_end)
            if pos >= n:
                raise StepPathError("Unterminated JSON object")
            if text[pos] == "}":
                return pos + 1
            if text[pos] != ",":
                raise StepPathError(f"Expected ',' or '}}' at offset {pos}")
            pos = _skip_ws(text, pos + 1)
    if ch == "[":
        pos = _skip_ws(text, pos + 1)
        if pos < n and text[pos] == "]":
            return pos + 1
        while True:
            val_end = json_value_end(text, pos)
            pos = _skip_ws(text, val_end)
            if pos >= n:
                raise StepPathError("Unterminated JSON array")
            if text[pos] == "]":
                return pos + 1
            if text[pos] != ",":
                raise StepPathError(f"Expected ',' or ']' at offset {pos}")
            pos = _skip_ws(text, pos + 1)
    # Primitive: number, true, false, null
    end = pos
    while end < n and text[end] not in " \t\r\n,]}":
        end += 1
    if end == pos:
        raise StepPathError(f"Invalid JSON value at offset {pos}")
    return end


def json_value_span(text: str, pointer: str) -> tuple[int, int]:
    """Locate the exact (start, end) character span of an RFC 6901 JSON Pointer inside raw JSON text."""
    tokens = _decode_json_pointer(pointer)
    pos = _skip_ws(text, 0)
    end = json_value_end(text, pos)
    for tok in tokens:
        pos = _skip_ws(text, pos)
        if pos >= len(text):
            raise StepPathError(f"Pointer {pointer!r} out of bounds")
        ch = text[pos]
        if ch == "{":
            cur = _skip_ws(text, pos + 1)
            if cur < len(text) and text[cur] == "}":
                raise StepPathError(f"Key {tok!r} not found for pointer {pointer!r}")
            found = False
            while True:
                k_end = _scan_json_string_end(text, cur)
                key = json.loads(text[cur:k_end])
                colon = _skip_ws(text, k_end)
                if colon >= len(text) or text[colon] != ":":
                    raise StepPathError("Malformed JSON object")
                v_start = _skip_ws(text, colon + 1)
                v_end = json_value_end(text, v_start)
                if key == tok:
                    pos, end = v_start, v_end
                    found = True
                    break
                nxt = _skip_ws(text, v_end)
                if nxt >= len(text) or text[nxt] == "}":
                    break
                if text[nxt] != ",":
                    raise StepPathError("Malformed JSON object separator")
                cur = _skip_ws(text, nxt + 1)
            if not found:
                raise StepPathError(f"Key {tok!r} not found for pointer {pointer!r}")
        elif ch == "[":
            if not tok.isdigit():
                raise StepPathError(f"Array index must be non-negative int, got {tok!r}")
            wanted = int(tok)
            cur = _skip_ws(text, pos + 1)
            if cur < len(text) and text[cur] == "]":
                raise StepPathError(f"Array index {wanted} out of bounds")
            idx = 0
            found = False
            while True:
                v_start = _skip_ws(text, cur)
                v_end = json_value_end(text, v_start)
                if idx == wanted:
                    pos, end = v_start, v_end
                    found = True
                    break
                nxt = _skip_ws(text, v_end)
                if nxt >= len(text) or text[nxt] == "]":
                    break
                if text[nxt] != ",":
                    raise StepPathError("Malformed JSON array separator")
                cur = _skip_ws(text, nxt + 1)
                idx += 1
            if not found:
                raise StepPathError(f"Array index {wanted} out of bounds")
        else:
            raise StepPathError(f"Cannot descend into primitive for pointer {pointer!r}")
    return pos, end


def splice_json_pointer(text: str, pointer: str, new_val: Any) -> str:
    start, end = json_value_span(text, pointer)
    encoded = json.dumps(new_val, ensure_ascii=False, separators=(",", ":"))
    return text[:start] + encoded + text[end:]


def get_json_pointer_obj(obj: Any, pointer: str) -> Any:
    cur = obj
    for tok in _decode_json_pointer(pointer):
        if isinstance(cur, dict):
            if tok not in cur:
                raise StepPathError(f"Missing key {tok!r}")
            cur = cur[tok]
        elif isinstance(cur, list):
            if not tok.isdigit():
                raise StepPathError(f"Expected int index, got {tok!r}")
            idx = int(tok)
            if idx < 0 or idx >= len(cur):
                raise StepPathError(f"Index {idx} out of bounds")
            cur = cur[idx]
        else:
            raise StepPathError(f"Cannot descend into {type(cur).__name__}")
    return cur


def set_json_pointer_obj(obj: Any, pointer: str, new_val: Any) -> Any:
    tokens = _decode_json_pointer(pointer)
    if not tokens:
        return new_val
    cloned = copy.deepcopy(obj)
    cur = cloned
    for tok in tokens[:-1]:
        if isinstance(cur, dict):
            cur = cur[tok]
        elif isinstance(cur, list):
            cur = cur[int(tok)]
        else:
            raise StepPathError(f"Cannot descend into {type(cur).__name__}")
    last = tokens[-1]
    if isinstance(cur, dict):
        cur[last] = new_val
    elif isinstance(cur, list):
        cur[int(last)] = new_val
    else:
        raise StepPathError(f"Cannot assign into {type(cur).__name__}")
    return cloned


# --- Exact span splicing for query / form-urlencoded / path --------------------------------------

def _find_kv_spans(raw: str, *, plus_space: bool) -> list[tuple[str, int, int, int, int]]:
    """Return list of (decoded_key, pair_start, pair_end, val_start, val_end) without re-encoding siblings."""
    if not raw:
        return []
    dec = unquote_plus if plus_space else unquote
    spans: list[tuple[str, int, int, int, int]] = []
    pos = 0
    n = len(raw)
    while pos <= n:
        amp = raw.find("&", pos)
        end = n if amp == -1 else amp
        segment = raw[pos:end]
        eq = segment.find("=")
        if eq == -1:
            k_dec = dec(segment)
            spans.append((k_dec, pos, end, end, end))
        else:
            k_dec = dec(segment[:eq])
            spans.append((k_dec, pos, end, pos + eq + 1, end))
        if amp == -1:
            break
        pos = amp + 1
    return spans


def _encode_kv_value(val: str, raw_sample: str, *, plus_space: bool) -> str:
    # Preserve RestLi parentheses if the original sample left them unescaped.
    safe = "()" if ("(" in raw_sample or ")" in raw_sample) else ""
    if plus_space:
        return quote_plus(val, safe=safe)
    return quote(val, safe=safe)


def _get_kv_at(raw: str, key: str, occ: int, *, plus_space: bool) -> str:
    dec = unquote_plus if plus_space else unquote
    seen = 0
    for k_dec, _, _, v_start, v_end in _find_kv_spans(raw, plus_space=plus_space):
        if k_dec == key:
            if seen == occ:
                return dec(raw[v_start:v_end])
            seen += 1
    raise StepPathError(f"Parameter {key!r}[{occ}] not found")


def _splice_kv_at(raw: str, key: str, occ: int, new_val: str | None, *, plus_space: bool) -> str:
    seen = 0
    for k_dec, p_start, p_end, v_start, v_end in _find_kv_spans(raw, plus_space=plus_space):
        if k_dec == key:
            if seen == occ:
                if new_val is None:
                    # Omit this parameter cleanly
                    if p_start > 0 and raw[p_start - 1] == "&":
                        return raw[:p_start - 1] + raw[p_end:]
                    if p_end < len(raw) and raw[p_end] == "&":
                        return raw[:p_start] + raw[p_end + 1:]
                    return raw[:p_start] + raw[p_end:]
                encoded = _encode_kv_value(new_val, raw[v_start:v_end], plus_space=plus_space)
                if v_start == p_end and "=" not in raw[p_start:p_end]:
                    return raw[:p_end] + "=" + encoded + raw[p_end:]
                return raw[:v_start] + encoded + raw[v_end:]
            seen += 1
    raise StepPathError(f"Parameter {key!r}[{occ}] not found for splice")


# --- Nested layer get_at / set_at ----------------------------------------------------------------

def _apply_nested_get(value: Any, steps: list[str]) -> Any:
    cur = value
    for step in steps:
        if step.startswith("json:"):
            ptr = step[5:]
            if isinstance(cur, str):
                s, e = json_value_span(cur, ptr)
                cur = json.loads(cur[s:e])
            elif isinstance(cur, (dict, list)):
                cur = get_json_pointer_obj(cur, ptr)
            else:
                raise StepPathError(f"Expected JSON string or object for {step!r}")
        elif step in ("b64", "b64url"):
            s = cur.decode("ascii") if isinstance(cur, (bytes, bytearray)) else str(cur)
            pad = "=" * ((4 - len(s) % 4) % 4)
            raw = base64.urlsafe_b64decode(s + pad) if step == "b64url" else base64.b64decode(s + pad)
            try:
                cur = raw.decode("utf-8")
            except UnicodeDecodeError:
                cur = raw
        elif step.startswith("wire:"):
            fmt = step[5:]
            cur = decode_wire(fmt, cur)
        else:
            raise StepPathError(f"Unsupported nested step: {step!r}")
    return cur


def _apply_nested_set(current: Any, steps: list[str], new_val: Any) -> Any:
    if not steps:
        return new_val
    step, rest = steps[0], steps[1:]
    if step.startswith("json:"):
        ptr = step[5:]
        if isinstance(current, str):
            if rest:
                s, e = json_value_span(current, ptr)
                inner_val = json.loads(current[s:e])
                updated_inner = _apply_nested_set(inner_val, rest, new_val)
                return current[:s] + json.dumps(updated_inner, ensure_ascii=False, separators=(",", ":")) + current[e:]
            return splice_json_pointer(current, ptr, new_val)
        if isinstance(current, (dict, list)):
            inner = get_json_pointer_obj(current, ptr) if rest else None
            updated = _apply_nested_set(inner, rest, new_val) if rest else new_val
            return set_json_pointer_obj(current, ptr, updated)
        raise StepPathError(f"Cannot apply {step!r} to {type(current).__name__}")
    if step in ("b64", "b64url"):
        orig_str = current.decode("ascii") if isinstance(current, (bytes, bytearray)) else str(current)
        had_padding = orig_str.endswith("=")
        pad = "=" * ((4 - len(orig_str) % 4) % 4)
        raw = base64.urlsafe_b64decode(orig_str + pad) if step == "b64url" else base64.b64decode(orig_str + pad)
        try:
            decoded: Any = raw.decode("utf-8")
        except UnicodeDecodeError:
            decoded = raw
        updated_inner = _apply_nested_set(decoded, rest, new_val)
        out_bytes = updated_inner if isinstance(updated_inner, (bytes, bytearray)) else str(updated_inner).encode("utf-8")
        encoded = (base64.urlsafe_b64encode(out_bytes) if step == "b64url" else base64.b64encode(out_bytes)).decode("ascii")
        if not had_padding:
            encoded = encoded.rstrip("=")
        return encoded
    if step.startswith("wire:"):
        fmt = step[5:]
        ast = decode_wire(fmt, current)
        updated_ast = _apply_nested_set(ast, rest, new_val)
        return encode_wire(fmt, updated_ast)
    raise StepPathError(f"Unsupported nested step: {step!r}")


def get_at(request: dict[str, Any], steps: list[str]) -> Any:
    """Read a value from a request dict (`url`, `headers`, `body`) via multi-layer decoded step path."""
    if not steps:
        raise StepPathError("Step path cannot be empty")
    head, rest = steps[0], steps[1:]
    url = str(request.get("url") or "")
    headers = request.get("headers") or {}
    body = request.get("body")

    if head.startswith("path:"):
        idx = int(head[5:])
        parsed = urlparse(url)
        segs = [s for s in parsed.path.split("/") if s]
        if idx < 0 or idx >= len(segs):
            raise StepPathError(f"Path index {idx} out of bounds")
        return _apply_nested_get(unquote(segs[idx]), rest)

    m = _INDEXED_STEP_RE.match(head)
    if m:
        kind, occ_s, key = m.group(1), m.group(2), m.group(3)
        occ = int(occ_s) if occ_s is not None else 0
        if kind == "query":
            parsed = urlparse(url)
            val = _get_kv_at(parsed.query, key, occ, plus_space=True)
            return _apply_nested_get(val, rest)
        if not isinstance(body, str):
            raise StepPathError("Form step requires string body")
        val = _get_kv_at(body, key, occ, plus_space=True)
        return _apply_nested_get(val, rest)

    if head.startswith("header:"):
        target = head[7:].lower()
        for hk, hv in headers.items():
            if str(hk).lower() == target:
                return _apply_nested_get(str(hv), rest)
        raise StepPathError(f"Header {target!r} not found")

    if head == "body":
        return _apply_nested_get(body, rest)

    raise StepPathError(f"Unsupported root step: {head!r}")


def set_at(request: dict[str, Any], steps: list[str], new_val: Any, *, omit: bool = False) -> dict[str, Any]:
    """Splice a new value (or omit a parameter) at a decoded step path, preserving untouched bytes."""
    if not steps:
        raise StepPathError("Step path cannot be empty")
    out = {
        "url": str(request.get("url") or ""),
        "headers": dict(request.get("headers") or {}),
        "body": copy.deepcopy(request.get("body")),
    }
    head, rest = steps[0], steps[1:]

    if head.startswith("path:"):
        idx = int(head[5:])
        parsed = urlparse(out["url"])
        parts = parsed.path.split("/")
        non_empty = [i for i, p in enumerate(parts) if p]
        if idx < 0 or idx >= len(non_empty):
            raise StepPathError(f"Path index {idx} out of bounds")
        pos_i = non_empty[idx]
        cur_seg = unquote(parts[pos_i])
        updated = _apply_nested_set(cur_seg, rest, new_val)
        parts[pos_i] = quote(str(updated), safe="")
        out["url"] = urlunparse((parsed.scheme, parsed.netloc, "/".join(parts), parsed.params, parsed.query, parsed.fragment))
        return out

    m = _INDEXED_STEP_RE.match(head)
    if m:
        kind, occ_s, key = m.group(1), m.group(2), m.group(3)
        occ = int(occ_s) if occ_s is not None else 0
        if kind == "query":
            parsed = urlparse(out["url"])
            if omit and not rest:
                new_query = _splice_kv_at(parsed.query, key, occ, None, plus_space=True)
            else:
                cur_val = _get_kv_at(parsed.query, key, occ, plus_space=True)
                updated = _apply_nested_set(cur_val, rest, new_val)
                new_query = _splice_kv_at(parsed.query, key, occ, str(updated), plus_space=True)
            out["url"] = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
            return out
        if not isinstance(out["body"], str):
            raise StepPathError("Form step requires string body")
        if omit and not rest:
            out["body"] = _splice_kv_at(out["body"], key, occ, None, plus_space=True)
        else:
            cur_val = _get_kv_at(out["body"], key, occ, plus_space=True)
            updated = _apply_nested_set(cur_val, rest, new_val)
            out["body"] = _splice_kv_at(out["body"], key, occ, str(updated), plus_space=True)
        return out

    if head.startswith("header:"):
        target = head[7:].lower()
        existing_key = next((hk for hk in out["headers"] if str(hk).lower() == target), head[7:])
        if omit and not rest:
            out["headers"].pop(existing_key, None)
            return out
        cur_val = str(out["headers"].get(existing_key, ""))
        updated = _apply_nested_set(cur_val, rest, new_val)
        out["headers"][existing_key] = str(updated)
        return out

    if head == "body":
        if omit and not rest:
            out["body"] = None
            return out
        out["body"] = _apply_nested_set(out["body"], rest, new_val)
        return out

    raise StepPathError(f"Unsupported root step: {head!r}")


# --- Slot walker for differential inference ------------------------------------------------------

def _escape_pointer_tok(tok: str) -> str:
    return tok.replace("~", "~0").replace("/", "~1")


def _try_base64_decode(val: str) -> tuple[str, str] | None:
    s = val.strip()
    if len(s) < 8 or len(s) > 32768 or " " in s or "\n" in s:
        return None
    if not re.fullmatch(r"[A-Za-z0-9+/_-]+=*", s):
        return None
    step = "b64url" if ("-" in s or "_" in s) else "b64"
    pad = "=" * ((4 - len(s) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(s + pad) if step == "b64url" else base64.b64decode(s + pad, validate=True)
        text = raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if text and text.lstrip().startswith(("{", "[")):
        return step, text
    return None


def _walk_value(val: Any, prefix: list[str], out: list[tuple[list[str], Any]], depth: int) -> None:
    if depth <= 0:
        out.append((prefix, val))
        return
    if isinstance(val, dict):
        for k, v in val.items():
            tok = _escape_pointer_tok(str(k))
            if prefix and prefix[-1].startswith("json:"):
                nxt = [*prefix[:-1], f"{prefix[-1]}/{tok}"]
            else:
                nxt = [*prefix, f"json:/{tok}"]
            _walk_value(v, nxt, out, depth - 1)
        return
    if isinstance(val, list):
        for idx, v in enumerate(val):
            if prefix and prefix[-1].startswith("json:"):
                nxt = [*prefix[:-1], f"{prefix[-1]}/{idx}"]
            else:
                nxt = [*prefix, f"json:/{idx}"]
            _walk_value(v, nxt, out, depth - 1)
        return
    if isinstance(val, str):
        stripped = val.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, (dict, list)) and parsed:
                    _walk_value(parsed, [*prefix, "json:"], out, depth - 1)
                    return
            except ValueError:
                pass
        b64_hit = _try_base64_decode(val)
        if b64_hit is not None:
            bstep, btext = b64_hit
            try:
                parsed = json.loads(btext)
                if isinstance(parsed, (dict, list)) and parsed:
                    _walk_value(parsed, [*prefix, bstep, "json:"], out, depth - 1)
                    return
            except ValueError:
                pass
    out.append((prefix, val))


def walk_slots(request: dict[str, Any], *, max_depth: int = 6) -> list[tuple[list[str], Any]]:
    """Enumerate all leaf (step_path, value) slots across path, query, headers, form, JSON, base64, and wire bodies."""
    out: list[tuple[list[str], Any]] = []
    url = str(request.get("url") or "")
    parsed = urlparse(url)

    for idx, seg in enumerate(s for s in parsed.path.split("/") if s):
        _walk_value(unquote(seg), [f"path:{idx}"], out, max_depth)

    q_counts: dict[str, int] = {}
    for k_dec, _, _, v_start, v_end in _find_kv_spans(parsed.query, plus_space=True):
        occ = q_counts.get(k_dec, 0)
        q_counts[k_dec] = occ + 1
        step = f"query:{k_dec}" if occ == 0 else f"query[{occ}]:{k_dec}"
        _walk_value(unquote_plus(parsed.query[v_start:v_end]), [step], out, max_depth)

    headers = request.get("headers") or {}
    content_type = ""
    for hk, hv in headers.items():
        if str(hk).lower() == "content-type":
            content_type = str(hv)
            break

    body = request.get("body")
    if body is not None:
        wire_fmt = detect_wire_format(content_type)
        if wire_fmt is not None:
            try:
                ast = decode_wire(wire_fmt, body)
                _walk_value(ast, ["body", f"wire:{wire_fmt}"], out, max_depth)
                return out
            except LosslessWireError:
                out.append((["body"], body))
                return out
        if isinstance(body, str) and "application/x-www-form-urlencoded" in content_type.lower():
            f_counts: dict[str, int] = {}
            for k_dec, _, _, v_start, v_end in _find_kv_spans(body, plus_space=True):
                occ = f_counts.get(k_dec, 0)
                f_counts[k_dec] = occ + 1
                step = f"form:{k_dec}" if occ == 0 else f"form[{occ}]:{k_dec}"
                _walk_value(unquote_plus(body[v_start:v_end]), [step], out, max_depth)
        else:
            _walk_value(body, ["body"], out, max_depth)
    return out
