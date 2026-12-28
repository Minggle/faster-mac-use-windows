# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Value-free CUA session-to-recipe drafter and typed Python/TypeScript SDK codegen ([1.9])."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from fmu import headlessify as hf

_IDENT_CLEAN_RE = re.compile(r"[^A-Za-z0-9_]+")
_SENSITIVE_FIELD_KEYS = frozenset({"value", "text", "input", "password", "passcode", "secret", "token", "keys", "typed", "fill"})


# --- Value-Free CUA Session Action Log & Recipe Drafter ------------------------------------------

def record_value_free_action(action: dict[str, Any]) -> dict[str, Any]:
    """Strip all typed input values from a CUA session step, retaining ONLY kind/role/name/context."""
    kind = str(action.get("kind") or action.get("op") or "action").strip().lower()
    url = str(action.get("url") or "")
    parsed = urlparse(url) if url else None
    url_template = ""
    if parsed and parsed.scheme:
        path_tpl, _ = hf._normalize_path_template(parsed.path or "/")
        url_template = f"{parsed.scheme}://{parsed.netloc}{path_tpl}"

    entry: dict[str, Any] = {
        "ts": action.get("ts") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": kind,
    }
    if url_template:
        entry["url_template"] = url_template
    for meta_key in ("role", "name", "label", "selector_hint", "site", "site_action", "tag"):
        val = action.get(meta_key)
        if isinstance(val, str) and val.strip() and not hf._looks_like_secret_value(val):
            entry[meta_key] = val.strip()[:120]

    has_input = any(action.get(k) not in (None, "") for k in _SENSITIVE_FIELD_KEYS)
    if has_input or kind in ("fill", "type", "input", "select", "upload"):
        raw_param = str(action.get("param") or action.get("name") or action.get("label") or action.get("role") or "input")
        param_name = _to_snake(raw_param) or "input"
        entry["param"] = param_name
        entry["has_value"] = True
    return entry


def draft_recipe_from_session(
    session_events: list[dict[str, Any]],
    *,
    name: str = "draft-recipe",
    description: str = "",
) -> dict[str, Any]:
    """Convert a recorded CUA session (with zero stored input values) into a parameterized DOM+API hybrid recipe draft."""
    steps: list[dict[str, Any]] = []
    params: dict[str, dict[str, Any]] = {}
    used_params: set[str] = set()
    domains: set[str] = set()

    for raw in session_events:
        if not isinstance(raw, dict):
            continue
        clean = record_value_free_action(raw)
        if clean.get("url_template"):
            dom = hf.normalize_domain(clean["url_template"])
            if dom:
                domains.add(dom)
        step: dict[str, Any] = {"kind": clean["kind"]}
        if clean.get("site") and clean.get("site_action"):
            step["mode"] = "site_api"
            step["site"] = clean["site"]
            step["action"] = clean["site_action"]
        else:
            step["mode"] = "dom"
            for k in ("url_template", "role", "name", "label", "selector_hint"):
                if k in clean:
                    step[k] = clean[k]

        if clean.get("param"):
            base = clean["param"]
            pname = base
            idx = 2
            while pname in used_params:
                pname = f"{base}_{idx}"
                idx += 1
            used_params.add(pname)
            step["value"] = "{{" + pname + "}}"
            params[pname] = {
                "type": "string",
                "required": True,
                "description": f"Input for {clean.get('role') or clean['kind']} '{clean.get('name') or clean.get('label') or pname}'",
            }
        steps.append(step)

    recipe = {
        "schema_version": 1,
        "name": hf.site_slug(name),
        "description": description or f"Parameterized value-free recipe draft ({len(steps)} step(s))",
        "domains": sorted(domains),
        "value_free": True,
        "review_required": True,
        "params": params,
        "steps": steps,
    }
    findings = hf.scan_for_secrets(json.dumps(recipe, ensure_ascii=False))
    if findings:
        raise ValueError(f"Recipe draft failed secret scan: {findings[0]['kind']}")
    return recipe


def draft_recipe_from_file(path: Path | str, *, name: str | None = None) -> dict[str, Any]:
    p = Path(path).expanduser()
    text = p.read_text(encoding="utf-8")
    stripped = text.strip()
    if stripped.startswith("["):
        events = json.loads(stripped)
    elif stripped.startswith("{"):
        obj = json.loads(stripped)
        events = obj.get("events") or obj.get("actions") or obj.get("steps") or [obj]
    else:
        events = [json.loads(line) for line in text.splitlines() if line.strip()]
    return draft_recipe_from_session(events, name=name or p.stem)


# --- Typed Python & TypeScript SDK Codegen -------------------------------------------------------

def _to_snake(name: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or ""))
    s = _IDENT_CLEAN_RE.sub("_", s).strip("_").lower()
    if s and s[0].isdigit():
        s = "_" + s
    return s or "action"


def _to_pascal(name: str) -> str:
    parts = [p for p in _IDENT_CLEAN_RE.split(str(name or "")) if p]
    out = "".join(p[0].upper() + p[1:] for p in parts)
    if out and out[0].isdigit():
        out = "Site" + out
    return out or "SiteClient"


def _to_camel(name: str) -> str:
    pascal = _to_pascal(name)
    return pascal[0].lower() + pascal[1:] if pascal else "call"


def _py_type(kind: str) -> str:
    return {
        "int": "int",
        "float": "float",
        "bool": "bool",
        "array": "list[Any]",
        "object": "dict[str, Any]",
    }.get(str(kind or "string").lower(), "str")


def _ts_type(kind: str) -> str:
    return {
        "int": "number",
        "float": "number",
        "bool": "boolean",
        "array": "unknown[]",
        "object": "Record<string, unknown>",
    }.get(str(kind or "string").lower(), "string")


def generate_python_client(adapter: dict[str, Any]) -> str:
    """Generate a typed Python SDK client backed by FMU's Site2CLI tier ladder."""
    clean = {k: v for k, v in adapter.items() if not str(k).startswith("_")}
    if hf.audit_adapter_for_secrets(clean):
        raise ValueError("Refusing to generate Python SDK from adapter failing secret audit")

    site = str(clean.get("site") or hf.site_slug(clean.get("domain") or "site"))
    domain = str(clean.get("domain") or site)
    class_name = f"{_to_pascal(site)}Client"
    lines = [
        f'"""Typed Faster Mac Use Site2CLI Python client for {site} ({domain})."""',
        "from __future__ import annotations",
        "",
        "from typing import Any",
        "from fmu.headlessify import run_site_action",
        "",
        "",
        f"class {class_name}:",
        f'    site: str = {json.dumps(site)}',
        f'    domain: str = {json.dumps(domain)}',
        "",
        "    def __init__(self, *, sites_dir: str | None = None, auto_heal: bool = False) -> None:",
        "        self.sites_dir = sites_dir",
        "        self.auto_heal = auto_heal",
        "",
    ]

    for action_name, spec in sorted((clean.get("actions") or {}).items()):
        if not isinstance(spec, dict):
            continue
        method_name = _to_snake(action_name)
        args_spec = spec.get("args") or {}
        is_write = str(spec.get("side_effect") or "read").lower() != "read"
        sig_parts = ["self"]
        required_params: list[str] = []
        optional_params: list[str] = []
        arg_pairs: list[tuple[str, str]] = []

        for orig_k, aspec in args_spec.items():
            py_k = _to_snake(orig_k)
            t = _py_type(aspec.get("type", "string") if isinstance(aspec, dict) else "string")
            arg_pairs.append((orig_k, py_k))
            if isinstance(aspec, dict) and aspec.get("required") and "default" not in aspec:
                required_params.append(f"{py_k}: {t}")
            else:
                default = aspec.get("default") if isinstance(aspec, dict) else None
                optional_params.append(f"{py_k}: {t} | None = {repr(default)}")

        if required_params or optional_params:
            sig_parts.append("*")
            sig_parts.extend(required_params)
            sig_parts.extend(optional_params)
        else:
            sig_parts.append("*")
        sig_parts.append("pages: int = 1")
        if is_write:
            sig_parts.append("confirm_write: bool = False")

        lines.append(f"    def {method_name}({', '.join(sig_parts)}) -> dict[str, Any]:")
        desc = str(spec.get("description") or f"{action_name} ({spec.get('side_effect', 'read')})").replace('"""', "'''")
        lines.append(f'        """{desc}"""')
        lines.append("        params: dict[str, Any] = {}")
        for orig_k, py_k in arg_pairs:
            lines.append(f"        if {py_k} is not None:")
            lines.append(f"            params[{json.dumps(orig_k)}] = {py_k}")
        call_kw = [
            "self.site",
            json.dumps(action_name),
            "params",
            "pages=pages",
            "auto_heal=self.auto_heal",
            "sites_dir=self.sites_dir",
        ]
        if is_write:
            call_kw.append("confirm_write=confirm_write")
        lines.append(f"        return run_site_action({', '.join(call_kw)})")
        lines.append("")

    code = "\n".join(lines).rstrip() + "\n"
    findings = hf.scan_for_secrets(code)
    if findings:
        raise ValueError(f"Generated Python SDK failed secret scan: {findings[0]['kind']}")
    return code


def generate_typescript_client(adapter: dict[str, Any]) -> str:
    """Generate a typed TypeScript SDK client calling FMU's local HTTP gateway (`/v1/call/<site>/<action>`)."""
    clean = {k: v for k, v in adapter.items() if not str(k).startswith("_")}
    if hf.audit_adapter_for_secrets(clean):
        raise ValueError("Refusing to generate TypeScript SDK from adapter failing secret audit")

    site = str(clean.get("site") or hf.site_slug(clean.get("domain") or "site"))
    domain = str(clean.get("domain") or site)
    class_name = f"{_to_pascal(site)}Client"
    lines = [
        f"// Typed Faster Mac Use Site2CLI TypeScript client for {site} ({domain}).",
        "export interface FmuCallResult<T = unknown> {",
        "  ok: boolean;",
        "  domain?: string;",
        "  action?: string;",
        "  tier?: string;",
        "  status?: number;",
        "  data?: T;",
        "  error?: string;",
        "}",
        "",
        "export type CallTransport = (site: string, action: string, args: Record<string, unknown>, opts?: { pages?: number; confirmWrite?: boolean }) => Promise<FmuCallResult>;",
        "",
    ]

    method_blocks: list[str] = []
    for action_name, spec in sorted((clean.get("actions") or {}).items()):
        if not isinstance(spec, dict):
            continue
        iface_name = f"{_to_pascal(action_name)}Args"
        method_name = _to_camel(action_name)
        args_spec = spec.get("args") or {}
        is_write = str(spec.get("side_effect") or "read").lower() != "read"

        lines.append(f"export interface {iface_name} {{")
        has_required = False
        for orig_k, aspec in args_spec.items():
            ts_t = _ts_type(aspec.get("type", "string") if isinstance(aspec, dict) else "string")
            req = bool(isinstance(aspec, dict) and aspec.get("required") and "default" not in aspec)
            if req:
                has_required = True
            opt_mark = "" if req else "?"
            lines.append(f"  {json.dumps(orig_k)}{opt_mark}: {ts_t};")
        lines.append("}")
        lines.append("")

        arg_sig = f"args: {iface_name}" if has_required else f"args: {iface_name} = {{}}"
        opts_sig = ", opts?: { pages?: number; confirmWrite?: boolean }" if is_write else ", opts?: { pages?: number }"
        method_blocks.append(
            f"  async {method_name}({arg_sig}{opts_sig}): Promise<FmuCallResult> {{\n"
            f"    return this.call({json.dumps(site)}, {json.dumps(action_name)}, args as unknown as Record<string, unknown>, opts);\n"
            f"  }}"
        )

    lines.extend([
        f"export class {class_name} {{",
        "  private readonly call: CallTransport;",
        "",
        "  constructor(baseUrlOrCall: string | CallTransport = 'http://127.0.0.1:8788') {",
        "    if (typeof baseUrlOrCall === 'function') {",
        "      this.call = baseUrlOrCall;",
        "    } else {",
        "      const base = baseUrlOrCall.replace(/\\/+$/, '');",
        "      this.call = async (site, action, args, opts) => {",
        "        const res = await fetch(`${base}/v1/call/${encodeURIComponent(site)}/${encodeURIComponent(action)}`, {",
        "          method: 'POST',",
        "          headers: { 'Content-Type': 'application/json' },",
        "          body: JSON.stringify({ args, ...(opts || {}) }),",
        "        });",
        "        return (await res.json()) as FmuCallResult;",
        "      };",
        "    }",
        "  }",
        "",
        *method_blocks,
        "}",
        "",
    ])

    code = "\n".join(lines)
    findings = hf.scan_for_secrets(code)
    if findings:
        raise ValueError(f"Generated TypeScript SDK failed secret scan: {findings[0]['kind']}")
    return code
