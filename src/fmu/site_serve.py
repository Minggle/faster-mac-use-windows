# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""OpenAPI 3.1 spec generator and local HTTP + Streamable-MCP server (`fmu site serve`) ([1.9])."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from fmu import headlessify as hf
from fmu import site_mcp

_JSON_SCHEMA_TYPES = {
    "string": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "array": "array",
    "object": "object",
}


def build_openapi_spec(
    adapters: list[dict[str, Any]],
    *,
    server_url: str = "http://127.0.0.1:8788",
) -> dict[str, Any]:
    """Generate a valid OpenAPI 3.1.0 specification covering all installed Site2CLI adapters."""
    paths: dict[str, Any] = {
        "/v1/sites": {
            "get": {
                "operationId": "listSites",
                "summary": "List installed Site2CLI adapters",
                "responses": {"200": {"description": "Installed site adapters"}},
            }
        }
    }

    for adapter in adapters:
        site = str(adapter.get("site") or hf.site_slug(adapter.get("domain") or "site"))
        domain = str(adapter.get("domain") or site)
        for action_name, spec in sorted((adapter.get("actions") or {}).items()):
            if not isinstance(spec, dict):
                continue
            properties: dict[str, Any] = {}
            required: list[str] = []
            for arg_name, arg_spec in (spec.get("args") or {}).items():
                kind = arg_spec.get("type", "string") if isinstance(arg_spec, dict) else "string"
                prop: dict[str, Any] = {"type": _JSON_SCHEMA_TYPES.get(str(kind).lower(), "string")}
                if isinstance(arg_spec, dict) and "default" in arg_spec and arg_spec["default"] is not None:
                    prop["default"] = arg_spec["default"]
                properties[str(arg_name)] = prop
                if isinstance(arg_spec, dict) and arg_spec.get("required") and "default" not in arg_spec:
                    required.append(str(arg_name))

            args_schema: dict[str, Any] = {"type": "object", "properties": properties}
            if required:
                args_schema["required"] = required

            side_effect = str(spec.get("side_effect") or "read").lower()
            route = f"/v1/call/{site}/{action_name}"
            paths[route] = {
                "post": {
                    "operationId": f"{site}_{action_name}".replace("-", "_"),
                    "summary": str(spec.get("description") or f"{site}.{action_name} ({domain})"),
                    "x-fmu-side-effect": side_effect,
                    "x-fmu-tier": str(spec.get("tier") or "http"),
                    "requestBody": {
                        "required": False,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "args": args_schema,
                                        "pages": {"type": "integer", "minimum": 1, "default": 1},
                                        "confirmWrite": {"type": "boolean", "default": False},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {
                        "200": {"description": "Structured Site2CLI action result"},
                        "400": {"description": "Invalid request or missing arguments"},
                        "403": {"description": "Write action requires confirmWrite=true"},
                    },
                }
            }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Faster Mac Use Site2CLI Gateway",
            "version": "1.1.0",
            "description": "Based on Faster Mac Use by lifan-builds (https://github.com/lifan-builds/faster-mac-use)",
        },
        "servers": [{"url": server_url}],
        "paths": paths,
    }


def _handle_mcp_jsonrpc(
    request: dict[str, Any],
    *,
    sites: list[str] | None,
    call_tool_fn: Callable[[str, dict[str, Any], list[str] | None], Any],
) -> dict[str, Any] | None:
    method = str(request.get("method") or "")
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
    elif method in ("notifications/initialized", "initialized"):
        return None
    elif method == "tools/list":
        value = {"tools": site_mcp.TOOLS}
    elif method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        payload = call_tool_fn(name, arguments, sites)
        value = {
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "structuredContent": payload,
        }
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": value}


def create_site_http_server(
    host: str = "127.0.0.1",
    port: int = 8788,
    *,
    sites: list[str] | None = None,
    sites_dir: Path | str | None = None,
    run_action_fn: Callable[..., dict[str, Any]] | None = None,
) -> ThreadingHTTPServer:
    """Create a local HTTP + OpenAPI 3.1 + Streamable-MCP server backed by FMU's Site2CLI adapters."""
    selected = list(sites) if sites else None
    runner = run_action_fn or (
        lambda site, action, args, **kw: site_mcp.site_call(site, action, args, sites_dir=sites_dir, **kw)
    )

    def _filtered_adapters() -> list[dict[str, Any]]:
        rows = hf.list_adapters(sites_dir=sites_dir)
        if not selected:
            return rows
        wanted = set(selected)
        return [r for r in rows if r.get("site") in wanted or r.get("domain") in wanted]

    def _is_site_allowed(site_name: str, extra_sites: list[str] | None = None) -> bool:
        wanted = set(selected or [])
        if extra_sites:
            wanted = (wanted & set(extra_sites)) if wanted else set(extra_sites)
        if not wanted:
            return True
        if site_name in wanted:
            return True
        adapter = hf.load_adapter(site_name, sites_dir=sites_dir)
        return bool(adapter and (adapter.get("site") in wanted or adapter.get("domain") in wanted))

    def _call_mcp_tool(name: str, arguments: dict[str, Any], tool_sites: list[str] | None) -> Any:
        if name == "site_list":
            rows = _filtered_adapters()
            wanted = {str(x) for x in (arguments.get("sites") or tool_sites or [])}
            return [r for r in rows if not wanted or r.get("site") in wanted or r.get("domain") in wanted]
        if name == "site_call":
            site_name = str(arguments.get("site") or "")
            if not _is_site_allowed(site_name, tool_sites):
                raise ValueError(f"Site '{site_name}' is not enabled on this server")
            try:
                pages = int(arguments.get("pages") or 1)
                max_chars = int(arguments.get("max_chars") or 16000)
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid integer parameter for 'pages' or 'max_chars'") from exc
            return runner(
                site_name,
                str(arguments.get("action") or ""),
                arguments.get("args") or {},
                pages=pages,
                max_chars=max_chars,
            )
        raise ValueError(f"Unknown site MCP tool: {name}")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, body: Any) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 4 * 1024 * 1024:
                raise ValueError("Request body exceeds 4 MiB limit")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/openapi.json":
                bound_port = self.server.server_address[1]
                spec = build_openapi_spec(_filtered_adapters(), server_url=f"http://{host}:{bound_port}")
                self._send_json(200, spec)
                return
            if path == "/v1/sites":
                adapters = _filtered_adapters()
                self._send_json(200, {
                    "ok": True,
                    "sites": [
                        {
                            "site": a.get("site"),
                            "domain": a.get("domain"),
                            "actions": sorted((a.get("actions") or {}).keys()),
                        }
                        for a in adapters
                    ],
                })
                return
            if path == "/health":
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"ok": False, "error": f"Not found: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if path == "/mcp":
                try:
                    reply = _handle_mcp_jsonrpc(body, sites=selected, call_tool_fn=_call_mcp_tool)
                except ValueError as exc:
                    self._send_json(400, {"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32602, "message": str(exc)}})
                    return
                if reply is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(200, reply)
                return

            if path.startswith("/v1/call/"):
                parts = [unquote(p) for p in path[len("/v1/call/"):].split("/") if p]
                if len(parts) != 2:
                    self._send_json(400, {"ok": False, "error": "Expected /v1/call/<site>/<action>"})
                    return
                site_name, action_name = parts
                if not _is_site_allowed(site_name):
                    self._send_json(403, {"ok": False, "error": f"Site '{site_name}' is not enabled on this server"})
                    return
                args = body.get("args") if isinstance(body.get("args"), dict) else {}
                confirm_write = bool(body.get("confirmWrite") or body.get("confirm_write"))
                try:
                    pages = int(body.get("pages") or 1)
                    result = runner(site_name, action_name, args, pages=pages, confirm_write=confirm_write)
                except (TypeError, ValueError) as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                status = 403 if result.get("requires_confirmation") else (200 if result.get("ok") else 400)
                self._send_json(status, result)
                return

            self._send_json(404, {"ok": False, "error": f"Not found: {path}"})

    return ThreadingHTTPServer((host, port), _Handler)
