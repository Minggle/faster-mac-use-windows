# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Anti-bot signature JS backward slicing and isolated offline signing bridge ([1.7]).

Two signing rungs before falling back to T3 live-tab page_fetch:
- Rung 1 (closed_form): pure-Python md5 / sha256 / hmac-sha256 over canonical payload + extracted short salt literal.
- Rung 2 (sandbox_slice): confined offline Node `vm.Script` sandbox with zero filesystem/network/process globals.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

LITERAL_MAX = 64

_FUNC_DEF_RE = re.compile(
    r"(?:(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\s*)?\([^)]*\)\s*(?:=>)?\s*\{)"
)
_CONST_LIT_RE = re.compile(
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(['\"])([^'\"\n\\]{1,64})\2\s*;?"
)
_IDENT_RE = re.compile(r"\b([A-Za-z_$][\w$]{1,63})\b")
_JS_KEYWORDS = frozenset({
    "function", "const", "let", "var", "return", "if", "else", "for", "while", "new",
    "typeof", "true", "false", "null", "undefined", "this", "async", "await", "try",
    "catch", "throw", "switch", "case", "break", "continue", "in", "of", "export", "import",
    "Math", "Date", "JSON", "Object", "Array", "String", "Number", "encodeURIComponent",
    "headers", "url", "method", "body", "params", "query", "ts", "timestamp",
})


def _extract_balanced_block(src: str, open_brace_idx: int) -> int:
    depth = 0
    i = open_brace_idx
    n = len(src)
    in_str: str | None = None
    while i < n:
        ch = src[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i + 1
        i += 1
    return n


def _index_js_definitions(js_source: str) -> tuple[dict[str, tuple[int, int, str]], dict[str, str]]:
    """Index top-level/named JS function spans and short constant string literals (<= LITERAL_MAX)."""
    funcs: dict[str, tuple[int, int, str]] = {}
    for m in _FUNC_DEF_RE.finditer(js_source):
        name = m.group(1) or m.group(2)
        if not name or name in funcs:
            continue
        brace_idx = js_source.find("{", m.start())
        if brace_idx == -1:
            continue
        end_idx = _extract_balanced_block(js_source, brace_idx)
        funcs[name] = (m.start(), end_idx, js_source[m.start():end_idx])

    literals: dict[str, str] = {}
    for m in _CONST_LIT_RE.finditer(js_source):
        name, val = m.group(1), m.group(3)
        if len(val) <= LITERAL_MAX and name not in literals:
            literals[name] = val
    return funcs, literals


def slice_signature_js(
    js_source: str,
    target_headers: list[str],
    *,
    max_literal_len: int = LITERAL_MAX,
) -> dict[str, Any]:
    """Backward-slice JS source from header write-sites to isolate enclosing function, transitive callees, and salts."""
    if not js_source or not target_headers:
        return {"ok": False, "reason": "Empty JS source or target headers"}

    funcs, literals = _index_js_definitions(js_source)
    write_sites: list[tuple[str, int]] = []
    for hdr in target_headers:
        esc = re.escape(hdr)
        pat = re.compile(
            rf"(?:\[\s*['\"]{esc}['\"]\s*\]\s*=|\.set\(\s*['\"]{esc}['\"]\s*,|['\"]{esc}['\"]\s*:|\b{esc}\s*=)",
            re.I,
        )
        m = pat.search(js_source)
        if m:
            write_sites.append((hdr, m.start()))

    if not write_sites:
        return {"ok": False, "reason": f"No write-site found for headers: {target_headers}"}

    seed_funcs: list[str] = []
    for _, pos in write_sites:
        enclosing = [
            (end - start, name)
            for name, (start, end, _) in funcs.items()
            if start <= pos < end
        ]
        if enclosing:
            enclosing.sort()
            seed_funcs.append(enclosing[0][1])

    # Transitive backward closure over callees and referenced short constant literals
    needed_funcs: list[str] = []
    seen_funcs: set[str] = set()
    needed_literals: dict[str, str] = {}
    queue = list(seed_funcs)

    while queue:
        fname = queue.pop(0)
        if fname in seen_funcs or fname not in funcs:
            continue
        seen_funcs.add(fname)
        needed_funcs.append(fname)
        code = funcs[fname][2]
        for ident in _IDENT_RE.findall(code):
            if ident in _JS_KEYWORDS or ident == fname:
                continue
            if ident in funcs and ident not in seen_funcs:
                queue.append(ident)
            if ident in literals and len(literals[ident]) <= max_literal_len:
                needed_literals[ident] = literals[ident]

    # Collect inline short string literals inside sliced functions as salt candidates
    inline_salts: list[str] = []
    for fname in needed_funcs:
        for _, lit in re.findall(r"(['\"])([^'\"\n\\]{4,64})\1", funcs[fname][2]):
            if lit not in target_headers and len(lit) <= max_literal_len and lit not in inline_salts:
                inline_salts.append(lit)

    # Order dependencies before entrypoints
    ordered_funcs = list(reversed(needed_funcs))
    slice_parts = [f"const {k} = {json.dumps(v)};" for k, v in sorted(needed_literals.items())]
    slice_parts.extend(funcs[f][2] for f in ordered_funcs)
    sliced_code = "\n".join(slice_parts)

    closed_form = _detect_closed_form(sliced_code, target_headers, needed_literals, inline_salts)
    return {
        "ok": True,
        "entry_function": seed_funcs[0] if seed_funcs else None,
        "functions": ordered_funcs,
        "literals": needed_literals,
        "inline_salts": inline_salts[:12],
        "sliced_code": sliced_code,
        "bytes_original": len(js_source.encode("utf-8")),
        "bytes_sliced": len(sliced_code.encode("utf-8")),
        "closed_form": closed_form,
    }


def _detect_closed_form(
    sliced_code: str,
    target_headers: list[str],
    literals: dict[str, str],
    inline_salts: list[str],
) -> dict[str, Any] | None:
    """Detect simple closed-form digest expressions (Rung 1: md5/sha256/hmac_sha256 + salt)."""
    low = sliced_code.lower()
    alg: str | None = None
    if "hmacsha256" in low or "hmac_sha256" in low or ("createhmac" in low and "sha256" in low):
        alg = "hmac_sha256"
    elif "sha256" in low:
        alg = "sha256"
    elif "md5" in low:
        alg = "md5"
    if not alg:
        return None
    salt = next(iter(literals.values()), None) or (inline_salts[0] if inline_salts else None)
    if not salt:
        return None
    uses_ts = any(tok in low for tok in ("date.now()", "timestamp", "x-t", "wts"))
    uses_sorted_query = "sort(" in low and ("query" in low or "searchparams" in low or "params" in low)
    return {
        "kind": "closed_form",
        "alg": alg,
        "header": target_headers[0],
        "salt": salt,
        "timestamp_header": target_headers[1] if len(target_headers) > 1 and uses_ts else ("x-t" if uses_ts and "x-t" in low else None),
        "input_mode": "sorted_query_plus_salt" if uses_sorted_query else "path_ts_salt",
    }


def sign_closed_form(
    spec: dict[str, Any],
    *,
    method: str,
    url: str,
    body: Any = None,
    timestamp_ms: int | None = None,
) -> dict[str, str]:
    """Rung 1: Pure-Python zero-subprocess closed-form request signer."""
    alg = str(spec.get("alg") or "sha256").lower()
    salt = str(spec.get("salt") or "")
    header = str(spec.get("header") or "x-sig")
    ts_val = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
    parsed = urlparse(url)
    input_mode = str(spec.get("input_mode") or "path_ts_salt")

    if input_mode == "sorted_query_plus_salt":
        pairs = sorted(parse_qsl(parsed.query, keep_blank_values=True))
        message = urlencode(pairs) + salt
    elif input_mode == "method_path_body_ts":
        body_s = json.dumps(body, separators=(",", ":"), sort_keys=True) if isinstance(body, (dict, list)) else str(body or "")
        message = f"{method.upper()}:{parsed.path}:{body_s}:{ts_val}:{salt}"
    else:
        message = f"{parsed.path}:{ts_val}:{salt}"

    raw = message.encode("utf-8")
    if alg == "md5":
        sig = hashlib.md5(raw).hexdigest()
    elif alg == "sha256":
        sig = hashlib.sha256(raw).hexdigest()
    elif alg == "hmac_sha256":
        sig = hmac.new(salt.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
    else:
        raise ValueError(f"Unsupported closed-form signing algorithm: {alg}")

    out = {header: sig}
    if spec.get("timestamp_header"):
        out[str(spec["timestamp_header"])] = str(ts_val)
    return out


_NODE_SANDBOX_DRIVER = r"""
const vm = require("vm");
const crypto = require("crypto");
let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (c) => { raw += c; });
process.stdin.on("end", () => {
  const payload = JSON.parse(raw);
  const sandbox = Object.create(null);
  sandbox.Math = Math;
  sandbox.Date = Date;
  sandbox.JSON = JSON;
  sandbox.Array = Array;
  sandbox.Object = Object;
  sandbox.String = String;
  sandbox.Number = Number;
  sandbox.Boolean = Boolean;
  sandbox.RegExp = RegExp;
  sandbox.Map = Map;
  sandbox.Set = Set;
  sandbox.Uint8Array = Uint8Array;
  sandbox.encodeURIComponent = encodeURIComponent;
  sandbox.decodeURIComponent = decodeURIComponent;
  sandbox.btoa = (s) => Buffer.from(String(s), "binary").toString("base64");
  sandbox.atob = (s) => Buffer.from(String(s), "base64").toString("binary");
  sandbox.__hash = (alg, msg) => crypto.createHash(alg).update(String(msg)).digest("hex");
  sandbox.__hmac = (alg, key, msg) => crypto.createHmac(alg, String(key)).update(String(msg)).digest("hex");
  sandbox.__req = payload.request;
  const ctx = vm.createContext(sandbox);
  const code = payload.code + "\n;(" + payload.entry + ")(__req);";
  const script = new vm.Script(code, { filename: "fmu-signer-slice.js" });
  const result = script.runInContext(ctx, { timeout: payload.timeout_ms || 500 });
  process.stdout.write(JSON.stringify({ ok: true, headers: result || {} }));
});
"""


def sign_in_sandbox(
    sliced_code: str,
    entry_function: str,
    *,
    request: dict[str, Any],
    timeout_ms: int = 500,
) -> dict[str, str]:
    """Rung 2: Execute a minimal sliced JS producer inside a confined offline Node vm.Script sandbox."""
    node_bin = shutil.which("node")
    if not node_bin:
        raise RuntimeError("Node.js not available for Rung 2 sandbox signing")
    if not re.fullmatch(r"[A-Za-z_$][\w$]{0,63}", entry_function):
        raise ValueError(f"Invalid JS signer entry function: {entry_function!r}")
    payload = json.dumps({
        "code": sliced_code,
        "entry": entry_function,
        "request": request,
        "timeout_ms": int(timeout_ms),
    })
    proc = subprocess.run(
        [node_bin, "-e", _NODE_SANDBOX_DRIVER],
        input=payload,
        capture_output=True,
        text=True,
        timeout=max(1.0, timeout_ms / 1000.0 + 1.5),
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Sandbox signer failed: {proc.stderr.strip()[:240]}")
    reply = json.loads(proc.stdout)
    headers = reply.get("headers")
    if not isinstance(headers, dict):
        raise RuntimeError("Sandbox signer did not return a header mapping")
    return {str(k): str(v) for k, v in headers.items() if v is not None}


def apply_signer(
    signer_spec: dict[str, Any],
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    body: Any = None,
    timestamp_ms: int | None = None,
) -> dict[str, str]:
    """Compute signed headers using Rung 1 (closed_form) or Rung 2 (sandbox_slice)."""
    kind = str(signer_spec.get("kind") or "")
    if kind == "closed_form":
        return sign_closed_form(signer_spec, method=method, url=url, body=body, timestamp_ms=timestamp_ms)
    if kind == "sandbox_slice":
        return sign_in_sandbox(
            str(signer_spec["code"]),
            str(signer_spec["entry_function"]),
            request={
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timestamp": int(timestamp_ms if timestamp_ms is not None else time.time() * 1000),
            },
            timeout_ms=int(signer_spec.get("timeout_ms") or 500),
        )
    raise ValueError(f"Unsupported signer kind: {kind!r}")
