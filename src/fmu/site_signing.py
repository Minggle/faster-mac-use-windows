# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Isolated offline signing bridge ([1.7]).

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
