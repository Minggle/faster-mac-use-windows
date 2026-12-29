# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[4.2] Short-lived encrypted result cache (`resultId`) + pure-compute view queries
(`where`, `sort`, `fields`, `limit`, `offset`) + zero-dep `--jq` + multi-format export.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any

from fmu import headlessify as hf

DEFAULT_RESULT_TTL_S = 900  # 15 minutes
_RESULT_ID_RE = re.compile(r"^res_[0-9a-f]{12,32}$")
_WHERE_CLAUSE_RE = re.compile(
    r"^\s*([A-Za-z0-9_.\-]+)\s*(==|!=|>=|<=|>|<|=|~|\bin\b)\s*(.+?)\s*$"
)


def _results_dir(base_dir: Path | str | None = None) -> Path:
    root = Path(base_dir).expanduser() if base_dir is not None else (hf.get_headlessify_dir().parent / "results")
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def _load_or_create_key(rdir: Path) -> bytes:
    key_path = rdir / ".seal.key"
    if key_path.is_file():
        raw = key_path.read_bytes()
        if len(raw) == 32:
            return raw
    key = secrets.token_bytes(32)
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    return key


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """Deterministic SHA-256 counter-mode keystream (stdlib only, zero external crypto deps)."""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def seal_bytes(plaintext: bytes, key: bytes) -> bytes:
    nonce = secrets.token_bytes(16)
    stream = _keystream(key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(key, nonce + ciphertext, hashlib.sha256).digest()
    return nonce + tag + ciphertext


def unseal_bytes(blob: bytes, key: bytes) -> bytes:
    if len(blob) < 48:
        raise ValueError("Corrupted sealed result envelope")
    nonce, tag, ciphertext = blob[:16], blob[16:48], blob[48:]
    expected = hmac.new(key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Sealed result integrity verification failed")
    stream = _keystream(key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


def prune_expired_results(*, results_dir: Path | str | None = None, now: float | None = None) -> int:
    rdir = _results_dir(results_dir)
    ts = time.time() if now is None else now
    removed = 0
    for p in rdir.glob("res_*.seal"):
        try:
            meta = json.loads(p.with_suffix(".meta.json").read_text(encoding="utf-8"))
            if float(meta.get("expires_at", 0)) < ts:
                p.unlink(missing_ok=True)
                p.with_suffix(".meta.json").unlink(missing_ok=True)
                removed += 1
        except (OSError, ValueError):
            p.unlink(missing_ok=True)
            p.with_suffix(".meta.json").unlink(missing_ok=True)
            removed += 1
    return removed


def store_result(
    data: Any,
    *,
    site: str = "",
    action: str = "",
    ttl_s: int = DEFAULT_RESULT_TTL_S,
    results_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Seal and persist a full response payload under a short-lived `resultId`."""
    rdir = _results_dir(results_dir)
    key = _load_or_create_key(rdir)
    result_id = f"res_{secrets.token_hex(8)}"
    now = time.time()
    expires_at = now + max(10, int(ttl_s))
    envelope = json.dumps({"site": site, "action": action, "stored_at": now, "data": data}, ensure_ascii=False).encode("utf-8")
    sealed = seal_bytes(envelope, key)

    seal_path = rdir / f"{result_id}.seal"
    meta_path = rdir / f"{result_id}.meta.json"
    fd = os.open(str(seal_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(sealed)
    meta = {
        "result_id": result_id,
        "site": site,
        "action": action,
        "stored_at": now,
        "expires_at": expires_at,
        "bytes": len(envelope),
        "count": len(data) if isinstance(data, list) else (len(data) if isinstance(data, dict) else 1),
    }
    hf._write_private_text(meta_path, json.dumps(meta))
    return meta


def load_result(result_id: str, *, results_dir: Path | str | None = None) -> dict[str, Any]:
    """Unseal and return a cached result, failing fast if missing, tampered, or expired."""
    rid = result_id.strip()
    if not _RESULT_ID_RE.fullmatch(rid):
        raise ValueError(f"Invalid resultId format: {result_id!r}")
    rdir = _results_dir(results_dir)
    seal_path = rdir / f"{rid}.seal"
    meta_path = rdir / f"{rid}.meta.json"
    if not seal_path.is_file() or not meta_path.is_file():
        raise FileNotFoundError(f"Result not found or expired: {rid}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if time.time() > float(meta.get("expires_at", 0)):
        seal_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        raise FileNotFoundError(f"Result expired: {rid}")
    key = _load_or_create_key(rdir)
    raw = unseal_bytes(seal_path.read_bytes(), key)
    return json.loads(raw.decode("utf-8"))


# --- Pure-compute filter / sort / fields / offset / limit (zero untrusted regex) ----------------

def _parse_scalar(raw: str) -> Any:
    s = raw.strip()
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    try:
        return int(s) if re.fullmatch(r"-?\d+", s) else float(s)
    except ValueError:
        return s


def _compare_clause(row: Any, field: str, op: str, raw_rhs: str) -> bool:
    lhs = hf._resolve_dotted(row, field) if isinstance(row, (dict, list)) else row
    if op == "in":
        items = [_parse_scalar(part) for part in raw_rhs.strip("[]() ").split(",") if part.strip()]
        return lhs in items
    rhs = _parse_scalar(raw_rhs)
    if op == "~":
        return lhs is not None and str(rhs).lower() in str(lhs).lower()
    if op in ("=", "=="):
        if isinstance(lhs, (int, float)) and isinstance(rhs, (int, float)):
            return float(lhs) == float(rhs)
        return str(lhs) == str(rhs) if (lhs is not None and rhs is not None) else lhs == rhs
    if op == "!=":
        return not _compare_clause(row, field, "==", raw_rhs)
    if lhs is None or rhs is None:
        return False
    try:
        lf, rf = float(lhs), float(rhs)
    except (TypeError, ValueError):
        lf, rf = str(lhs), str(rhs)
    if op == ">":
        return lf > rf
    if op == ">=":
        return lf >= rf
    if op == "<":
        return lf < rf
    if op == "<=":
        return lf <= rf
    raise ValueError(f"Unsupported where operator: {op!r}")


def _parse_where(where: str | list[str] | None) -> list[tuple[str, str, str]]:
    if not where:
        return []
    parts = where if isinstance(where, list) else re.split(r"\s+and\s+|;", where, flags=re.I)
    clauses: list[tuple[str, str, str]] = []
    for part in parts:
        text = part.strip()
        if not text:
            continue
        m = _WHERE_CLAUSE_RE.match(text)
        if not m:
            raise ValueError(f"Invalid where clause: {text!r}")
        clauses.append((m.group(1), m.group(2).lower(), m.group(3)))
    return clauses


def apply_view(
    data: Any,
    *,
    where: str | list[str] | None = None,
    sort: str | None = None,
    fields: list[str] | str | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> Any:
    """Apply zero-regex `where`, `sort`, `fields`, `offset`, `limit` view to cached data."""
    clauses = _parse_where(where)
    field_list = (
        [f.strip() for f in fields.split(",") if f.strip()]
        if isinstance(fields, str)
        else [str(f).strip() for f in (fields or []) if str(f).strip()]
    )

    rows = data
    if isinstance(rows, list):
        if clauses:
            rows = [r for r in rows if all(_compare_clause(r, f, op, rhs) for f, op, rhs in clauses)]
        if sort:
            desc = sort.startswith("-")
            key_field = sort[1:] if desc else sort
            def _sort_key(row: Any) -> tuple[int, Any]:
                val = hf._resolve_dotted(row, key_field) if isinstance(row, (dict, list)) else row
                if val is None:
                    return (1, "")
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    return (0, float(val))
                return (0, str(val).lower())
            rows = sorted(rows, key=_sort_key, reverse=desc)
        if offset > 0:
            rows = rows[offset:]
        if limit is not None and limit >= 0:
            rows = rows[:limit]
        if field_list:
            rows = [
                {f: hf._resolve_dotted(r, f) for f in field_list if hf._resolve_dotted(r, f) is not None}
                if isinstance(r, dict) else r
                for r in rows
            ]
        return rows

    if isinstance(rows, dict) and field_list:
        return {f: hf._resolve_dotted(rows, f) for f in field_list if hf._resolve_dotted(rows, f) is not None}
    return rows


# --- Zero-dep `--jq` mini-engine ----------------------------------------------------------------

def _split_top_level(expr: str, sep: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in expr:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == sep and depth == 0:
            parts.append("".join(buf).strip())
            buf.clear()
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _eval_jq_stage(values: list[Any], stage: str) -> list[Any]:
    s = stage.strip()
    if not s or s == ".":
        return values
    if s == "length":
        return [len(v) if isinstance(v, (list, dict, str)) else 0 for v in values]
    if s == "keys":
        return [sorted(v.keys()) if isinstance(v, dict) else list(range(len(v))) if isinstance(v, list) else [] for v in values]
    if s.startswith("select(") and s.endswith(")"):
        cond = s[7:-1].strip()
        m = _WHERE_CLAUSE_RE.match(cond.lstrip("."))
        if not m:
            raise ValueError(f"Unsupported select() expression: {cond!r}")
        f, op, rhs = m.group(1), m.group(2).lower(), m.group(3)
        return [v for v in values if _compare_clause(v, f, op, rhs)]
    if s.startswith("map(") and s.endswith(")"):
        inner = s[4:-1].strip()
        out = []
        for v in values:
            if isinstance(v, list):
                out.append([item for el in v for item in eval_jq(el, inner)])
            else:
                out.append(eval_jq(v, inner))
        return out
    if s.startswith("{") and s.endswith("}"):
        pairs = _split_top_level(s[1:-1], ",")
        out = []
        for v in values:
            obj: dict[str, Any] = {}
            for pair in pairs:
                if ":" in pair:
                    k, sub_expr = pair.split(":", 1)
                    key = k.strip().strip('"\'')
                    res = eval_jq(v, sub_expr.strip())
                    obj[key] = res[0] if len(res) == 1 else res
                else:
                    key = pair.strip().lstrip(".")
                    obj[key] = hf._resolve_dotted(v, key) if isinstance(v, (dict, list)) else None
            out.append(obj)
        return out
    if s.startswith("[") and s.endswith("]") and s != "[]":
        inner = s[1:-1].strip()
        return [[item for v in values for item in eval_jq(v, inner)]]

    # Path traversal with optional `[]`, `[0]`, `[0:5]`
    out: list[Any] = []
    tokens = re.findall(r"\.[A-Za-z0-9_\-]+|\[\d*:\d*\]|\[\d+\]|\[\]", s)
    if not tokens:
        raise ValueError(f"Unsupported jq expression: {s!r}")
    for v in values:
        cur_list = [v]
        for tok in tokens:
            nxt: list[Any] = []
            if tok == "[]":
                for item in cur_list:
                    if isinstance(item, list):
                        nxt.extend(item)
                    elif isinstance(item, dict):
                        nxt.extend(item.values())
            elif tok.startswith("[") and ":" in tok:
                lo_s, hi_s = tok[1:-1].split(":", 1)
                lo = int(lo_s) if lo_s else None
                hi = int(hi_s) if hi_s else None
                for item in cur_list:
                    if isinstance(item, (list, str)):
                        nxt.append(item[lo:hi])
            elif tok.startswith("["):
                idx = int(tok[1:-1])
                for item in cur_list:
                    if isinstance(item, list) and -len(item) <= idx < len(item):
                        nxt.append(item[idx])
            else:
                key = tok[1:]
                for item in cur_list:
                    if isinstance(item, dict) and key in item:
                        nxt.append(item[key])
                    else:
                        nxt.append(None)
            cur_list = nxt
        out.extend(cur_list)
    return out


def eval_jq(data: Any, expr: str) -> list[Any]:
    """Evaluate a zero-dep jq pipeline expression against `data`."""
    stages = _split_top_level(expr, "|")
    values = [data]
    for stage in stages:
        values = _eval_jq_stage(values, stage)
    return values


def format_output(data: Any, fmt: str = "json") -> str:
    """Serialize view output to `json`, `jsonl`, `csv`, or `tsv`."""
    kind = fmt.lower().strip()
    if kind == "json":
        return json.dumps(data, ensure_ascii=False, indent=2)
    if kind == "jsonl":
        rows = data if isinstance(data, list) else [data]
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    if kind in ("csv", "tsv"):
        delim = "\t" if kind == "tsv" else ","
        rows = data if isinstance(data, list) else [data]
        buf = io.StringIO()
        dict_rows = [r for r in rows if isinstance(r, dict)]
        if dict_rows:
            cols: list[str] = []
            for r in dict_rows:
                for k in r:
                    if k not in cols:
                        cols.append(k)
            writer = csv.DictWriter(buf, fieldnames=cols, delimiter=delim, extrasaction="ignore")
            writer.writeheader()
            for r in dict_rows:
                writer.writerow({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in r.items()})
        else:
            writer2 = csv.writer(buf, delimiter=delim)
            for r in rows:
                writer2.writerow([r])
        return buf.getvalue().rstrip("\r\n")
    raise ValueError(f"Unsupported output format: {fmt!r} (use json, jsonl, csv, or tsv)")


def query_result(
    result_id: str,
    *,
    where: str | list[str] | None = None,
    sort: str | None = None,
    fields: list[str] | str | None = None,
    offset: int = 0,
    limit: int | None = None,
    jq: str | None = None,
    fmt: str = "json",
    out_path: str | Path | None = None,
    results_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Run a pure-compute query against a sealed `resultId` with zero network traffic."""
    envelope = load_result(result_id, results_dir=results_dir)
    data = envelope["data"]
    if jq:
        evaluated = eval_jq(data, jq)
        data = evaluated[0] if len(evaluated) == 1 else evaluated
    data = apply_view(data, where=where, sort=sort, fields=fields, offset=offset, limit=limit)
    rendered = format_output(data, fmt=fmt)
    written_to = ""
    if out_path is not None:
        dest = Path(out_path).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered + "\n", encoding="utf-8")
        written_to = str(dest)
    return {
        "ok": True,
        "result_id": result_id,
        "site": envelope.get("site", ""),
        "action": envelope.get("action", ""),
        "format": fmt,
        "count": len(data) if isinstance(data, list) else (len(data) if isinstance(data, dict) else 1),
        "data": data,
        "rendered": rendered,
        "out_path": written_to,
    }
