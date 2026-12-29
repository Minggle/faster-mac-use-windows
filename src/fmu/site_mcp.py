# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Small stdio MCP surface for Site2CLI adapters."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any, Callable

from fmu.mcp_schema import (
    SITE_BATCH_TOOL_SCHEMA,
    SITE_CALL_TOOL_SCHEMA,
    SITE_LIST_TOOL_SCHEMA,
    SITE_PROGRAM_TOOL_SCHEMA,
    SITE_RESULT_TOOL_SCHEMA,
)

TOOLS: list[dict[str, Any]] = [
    SITE_LIST_TOOL_SCHEMA,
    SITE_CALL_TOOL_SCHEMA,
    SITE_RESULT_TOOL_SCHEMA,
    SITE_PROGRAM_TOOL_SCHEMA,
    SITE_BATCH_TOOL_SCHEMA,
]


def site_list(sites: list[str] | None = None) -> list[dict[str, Any]]:
    from fmu.headlessify import list_adapters

    rows = [
        {k: v for k, v in row.items() if not str(k).startswith("_")}
        for row in list_adapters()
    ]
    wanted = {str(item) for item in (sites or [])}
    if not wanted:
        return rows
    return [row for row in rows if str(row.get("site")) in wanted or str(row.get("domain")) in wanted]


def site_call(
    site: str,
    action: str = "",
    args: dict[str, Any] | None = None,
    *,
    pages: int = 1,
    max_chars: int = 16000,
    confirm_write: bool = False,
    auto_heal: bool = False,
    raw: bool = False,
    max_age_ms: int = 0,
    changes_only: bool = False,
    watch_id: str = "",
    sites_dir: Path | str | None = None,
) -> dict[str, Any]:
    from fmu.headlessify import load_adapter, run_site_action, select_default_read_action

    custom_env = bool(sites_dir is not None or os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"))
    if not custom_env and not max_age_ms and not changes_only and not watch_id:
        from fmu.cli import can_connect_runtime_daemon, execute_via_daemon

        adapter = load_adapter(site)
        resolved_action = action
        if adapter and (not resolved_action or resolved_action == "auto"):
            resolved_action = select_default_read_action(adapter) or ""
        act_spec = ((adapter or {}).get("actions") or {}).get(resolved_action) if resolved_action else None
        tier = str((act_spec or {}).get("tier") or "").lower()
        if can_connect_runtime_daemon() or tier in ("mv3_fetch", "page_fetch", "dom_macro"):
            payload: dict[str, Any] = {
                "site": site,
                "action": action,
                "args": args or {},
                "pages": pages,
                "maxChars": max_chars,
            }
            if confirm_write:
                payload["confirmWrite"] = True
            if auto_heal:
                payload["autoHeal"] = True
            if raw:
                payload["raw"] = True
            out = execute_via_daemon({"runSite": payload}, Path(__file__).resolve())
            try:
                parsed = json.loads(out)
            except ValueError:
                return {"ok": False, "error": out}
            return parsed if isinstance(parsed, dict) else {"ok": True, "data": parsed}
    return run_site_action(
        site,
        action,
        args or {},
        pages=pages,
        max_chars=max_chars,
        confirm_write=confirm_write,
        auto_heal=auto_heal,
        raw=raw,
        max_age_ms=max_age_ms,
        changes_only=changes_only,
        watch_id=watch_id,
        sites_dir=sites_dir,
    )


def _site_is_allowed(site: str, allowed_sites: list[str] | None) -> bool:
    if not allowed_sites:
        return True
    wanted = {str(item) for item in allowed_sites}
    if site in wanted:
        return True
    from fmu.headlessify import load_adapter

    adapter = load_adapter(site)
    return bool(adapter and (str(adapter.get("site")) in wanted or str(adapter.get("domain")) in wanted))


def _parse_int_arg(raw: Any, default: int, name: str) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"Invalid integer parameter for '{name}'")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid integer parameter for '{name}'") from exc


def call_tool(name: str, arguments: dict[str, Any], sites: list[str] | None = None) -> Any:
    """Run one site tool. Shared by `fmu site mcp` and the unified `fmu mcp`."""
    if name == "site_list":
        rows = site_list(sites)
        req_sites = arguments.get("sites")
        if req_sites is not None:
            if not isinstance(req_sites, list):
                raise ValueError("'sites' must be a list of site slugs or domains")
            if req_sites:
                wanted = {str(item) for item in req_sites}
                rows = [row for row in rows if str(row.get("site")) in wanted or str(row.get("domain")) in wanted]
        if arguments.get("signatures"):
            from fmu.site_program import format_signatures
            return {"signatures": format_signatures(rows)}
        return rows
    if name == "site_call":
        site_name = str(arguments.get("site") or "").strip()
        if not site_name:
            raise ValueError("'site' is required")
        if not _site_is_allowed(site_name, sites):
            raise ValueError(f"Site '{site_name}' is not enabled on this MCP server")
        call_args = arguments.get("args")
        if call_args is not None and not isinstance(call_args, dict):
            raise ValueError("'args' must be a JSON object")
        pages = _parse_int_arg(arguments.get("pages"), 1, "pages")
        max_chars = _parse_int_arg(arguments.get("max_chars"), 16000, "max_chars")
        max_age_ms = _parse_int_arg(arguments.get("max_age_ms"), 0, "max_age_ms")
        return site_call(
            site_name,
            str(arguments.get("action") or ""),
            call_args,
            pages=pages,
            max_chars=max_chars,
            max_age_ms=max_age_ms,
            changes_only=bool(arguments.get("changes_only")),
            watch_id=str(arguments.get("watch_id") or ""),
        )
    if name == "site_result":
        from fmu.site_results import query_result

        rid = str(arguments.get("result_id") or "").strip()
        if not rid:
            raise ValueError("'result_id' is required")
        return query_result(
            rid,
            where=arguments.get("where"),
            sort=arguments.get("sort"),
            fields=arguments.get("fields"),
            jq=arguments.get("jq"),
            offset=_parse_int_arg(arguments.get("offset"), 0, "offset"),
            limit=_parse_int_arg(arguments.get("limit"), 0, "limit") or None,
            fmt=str(arguments.get("format") or "json"),
        )
    if name == "site_program":
        from fmu.site_program import load_kept_program, run_program, save_kept_program

        code = str(arguments.get("code") or "")
        prog_name = str(arguments.get("name") or "").strip()
        if not code and prog_name:
            code = str(load_kept_program(prog_name)["code"])
        if not code:
            raise ValueError("Provide 'code' or a saved 'name'")
        keep_name = str(arguments.get("keep") or "").strip()
        if keep_name:
            save_kept_program(keep_name, code)
        max_calls = _parse_int_arg(arguments.get("max_calls"), 200, "max_calls")

        def _mcp_call(s: str, a: str, ca: dict[str, Any] | None) -> dict[str, Any]:
            if not _site_is_allowed(s, sites):
                raise ValueError(f"Site '{s}' is not enabled on this MCP server")
            return site_call(s, a, ca or {})

        res = run_program(code, call_fn=_mcp_call, max_calls=max_calls)
        if keep_name:
            res["kept"] = keep_name
        return res
    if name == "site_batch":
        from fmu.headlessify import run_site_batch, run_site_each

        conc = _parse_int_arg(arguments.get("concurrency"), 4, "concurrency")
        if arguments.get("each"):
            s = str(arguments.get("site") or "").strip()
            if not s or not _site_is_allowed(s, sites):
                raise ValueError(f"Site '{s}' is required and must be enabled")
            vals = arguments.get("values")
            if not isinstance(vals, list):
                raise ValueError("'values' must be a list")
            return run_site_each(
                s,
                str(arguments.get("action") or ""),
                str(arguments["each"]),
                vals,
                base_args=arguments.get("args") if isinstance(arguments.get("args"), dict) else None,
                concurrency=conc,
            )
        calls = arguments.get("calls")
        if not isinstance(calls, list):
            raise ValueError("'calls' must be a list of {site, action, args} objects")
        for c in calls:
            if isinstance(c, dict) and not _site_is_allowed(str(c.get("site") or ""), sites):
                raise ValueError(f"Site '{c.get('site')}' is not enabled on this MCP server")
        return run_site_batch(calls, concurrency=conc)
    raise ValueError(f"Unknown site MCP tool: {name}")


def _result(request_id: Any, value: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": value}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def serve(read_line: Callable[[], str] = sys.stdin.readline, write_line: Callable[[str], Any] = sys.stdout.write, sites: list[str] | None = None) -> None:
    """Serve MCP JSON-RPC over stdin/stdout until EOF."""
    use_stdout = write_line is sys.stdout.write

    def _emit(payload: dict[str, Any]) -> None:
        write_line(json.dumps(payload, ensure_ascii=False) + "\n")
        if use_stdout:
            sys.stdout.flush()

    for raw in iter(read_line, ""):
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            _emit(_error(None, -32700, f"Parse error: {exc}"))
            continue
        if not isinstance(request, dict):
            _emit(_error(None, -32600, "Invalid Request: expected JSON object"))
            continue
        method = str(request.get("method") or "")
        has_id = "id" in request
        request_id = request.get("id")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        if method == "initialize":
            value: Any = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "fmu-site",
                    "version": "1",
                    "description": "Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)",
                },
            }
        elif method in ("notifications/initialized", "initialized") or (not has_id and method.startswith("notifications/")):
            continue
        elif method == "ping":
            value = {}
        elif method == "tools/list":
            value = {"tools": TOOLS}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            raw_args = params.get("arguments")
            if raw_args is not None and not isinstance(raw_args, dict):
                _emit(_error(request_id, -32602, "Invalid params: tool arguments must be an object"))
                continue
            try:
                payload = call_tool(name, raw_args or {}, sites)
                is_err = isinstance(payload, dict) and payload.get("ok") is False
            except (ValueError, OSError) as exc:
                payload = {"ok": False, "error": str(exc)}
                is_err = True
            value = {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "structuredContent": payload,
                "isError": is_err,
            }
        else:
            if has_id:
                _emit(_error(request_id, -32601, f"Method not found: {method}"))
            continue
        _emit(_result(request_id, value))
