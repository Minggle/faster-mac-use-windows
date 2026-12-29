# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Small stdio MCP surface for Site2CLI adapters."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any, Callable

from fmu.mcp_schema import SITE_CALL_TOOL_SCHEMA, SITE_LIST_TOOL_SCHEMA

TOOLS: list[dict[str, Any]] = [SITE_LIST_TOOL_SCHEMA, SITE_CALL_TOOL_SCHEMA]


def site_list(sites: list[str] | None = None) -> list[dict[str, Any]]:
    from fmu.headlessify import list_adapters
    rows = list_adapters()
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
    sites_dir: Path | str | None = None,
) -> dict[str, Any]:
    from fmu.headlessify import load_adapter, run_site_action

    custom_env = bool(sites_dir is not None or os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"))
    if not custom_env:
        from fmu.cli import can_connect_runtime_daemon, execute_via_daemon

        adapter = load_adapter(site)
        act_spec = ((adapter or {}).get("actions") or {}).get(action) if action else None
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
            return json.loads(out)
    return run_site_action(
        site,
        action,
        args or {},
        pages=pages,
        max_chars=max_chars,
        confirm_write=confirm_write,
        auto_heal=auto_heal,
        raw=raw,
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


def call_tool(name: str, arguments: dict[str, Any], sites: list[str] | None = None) -> Any:
    """Run one site tool. Shared by `fmu site mcp` and the unified `fmu mcp`."""
    if name == "site_list":
        rows = site_list(sites)
        req_sites = arguments.get("sites")
        if req_sites:
            wanted = {str(item) for item in req_sites}
            rows = [row for row in rows if str(row.get("site")) in wanted or str(row.get("domain")) in wanted]
        return rows
    if name == "site_call":
        site_name = str(arguments.get("site") or "")
        if not _site_is_allowed(site_name, sites):
            raise ValueError(f"Site '{site_name}' is not enabled on this MCP server")
        return site_call(site_name, str(arguments.get("action") or ""), arguments.get("args"), pages=int(arguments.get("pages") or 1), max_chars=int(arguments.get("max_chars") or 16000))
    raise ValueError(f"Unknown site MCP tool: {name}")


def _result(request_id: Any, value: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": value}


def serve(read_line: Callable[[], str] = sys.stdin.readline, write_line: Callable[[str], Any] = sys.stdout.write, sites: list[str] | None = None) -> None:
    """Serve MCP JSON-RPC over stdin/stdout until EOF."""
    for raw in iter(read_line, ""):
        line = raw.strip()
        if not line:
            continue
        request = json.loads(line)
        method = str(request.get("method") or "")
        request_id = request.get("id")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        if method == "initialize":
            value = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "fmu-site", "version": "1", "description": "Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)"}}
        elif method in ("notifications/initialized", "initialized"):
            continue
        elif method == "tools/list":
            value = {"tools": TOOLS}
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            payload = call_tool(name, arguments, sites)
            value = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "structuredContent": payload}
        else:
            response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            write_line(json.dumps(response, ensure_ascii=False) + "\n")
            continue
        write_line(json.dumps(_result(request_id, value), ensure_ascii=False) + "\n")
        if hasattr(sys.stdout, "flush"):
            sys.stdout.flush()
