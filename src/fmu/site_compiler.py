# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Compile request structure, never recorded argument values or response rows."""
from __future__ import annotations

import base64
from collections import defaultdict
import hashlib
import inspect
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote, urlparse

from fmu import headlessify as hf
from fmu import site_classify
from fmu import site_codec

# Only protocol constants have defaults. Even an invariant search term is private.
_COUNTS = {"offset", "page", "pn", "page_num", "first", "limit", "size", "ps", "pagesize", "page_size", "per_page", "skip"}
_SEARCH_KEYS = {"q", "query", "search", "keyword", "search_query", "searchterm"}
_CURSORS = {"cursor", "after", "next_cursor", "end_cursor"}
_CURSOR_KEY_RE = re.compile(r"(?:next|cursor|after|token|continu|endcursor|nextcursor|pagetoken|scroll)", re.I)
_TOTAL_KEY_RE = re.compile(r"^(?:total|total_?count|total_?results|count|nbhits|total_?items)$", re.I)
_COMMON_SILENT_CAPS = frozenset({20, 25, 50, 100, 200, 500, 1000})
_UUID_VAL_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_NONCE_RE = re.compile(r"^[0-9a-fA-F]{12,}$")
_EPOCH_MS_RE = re.compile(r"^\d{13}$")
_EPOCH_S_RE = re.compile(r"^\d{10}$")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
_PRIVATE = re.compile(r"email|phone|address|otp|verification|passcode|password|secret|token|session|cookie|csrf|auth(?!or(?:s|_|\b))", re.I)
_ROUTE = re.compile(r"[a-z][a-z_-]{0,29}[0-9]{0,2}(?:\.json)?")


def compile_har(path, *, name=None, url=None, observations=None):
    har = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if not isinstance(har, dict) or not isinstance(har.get("log"), dict) or not isinstance(har["log"].get("entries"), list):
        raise ValueError("HAR requires log.entries")
    events = []
    for entry in har["log"]["entries"]:
        request, response = entry["request"], entry["response"]
        content = response.get("content", {})
        text = content.get("text")
        if text and content.get("encoding") == "base64":
            text = base64.b64decode(text, validate=True).decode("utf-8", errors="replace")
        events.append({
            "url": request["url"], "method": request["method"], "status": response["status"], "ms": entry.get("time"),
            "request_headers": {h["name"]: h["value"] for h in request.get("headers", [])},
            "request_body": request.get("postData", {}).get("text"), "response_body": text,
            "mime_type": content.get("mimeType", ""), "resource_type": "fetch",
        })
    return compile_samples(events, name=name, url=url, observations=observations)


def _field(key):
    if not _IDENTIFIER.fullmatch(key) or hf._is_opaque_blob_value(key):
        raise ValueError("Unsafe field name in capture")
    return key


def _route(path, hints):
    parts, args = [], {}
    previous = ""
    for segment in path.split("/"):
        core = unquote(segment.removesuffix(".json"))
        suffix = ".json" if segment.endswith(".json") else ""
        if segment and (not _ROUTE.fullmatch(segment) or core in hints or
                        previous in {"user", "users", "profile", "members", "u", "people", "account", "search"}):
            key = "id" if not args else f"id_{len(args)+1}"
            args[key] = int(core) if core.isdecimal() and len(core) < 16 else core
            segment = "{{" + key + "}}" + suffix
        parts.append(segment)
        previous = segment
    return "/".join(parts), args


def _kind(values):
    kinds = {type(v) for v in values if v is not None}
    if len(kinds) == 1:
        return {int: "int", float: "float", bool: "bool", list: "array", dict: "object"}.get(kinds.pop(), "string")
    return "float" if kinds and kinds <= {float, int} else "string"


def _cursor_path(value, prefix=""):
    if isinstance(value, dict):
        for key in ("endCursor", "nextCursor", "next_cursor", "after", "next"):
            if key in value and not isinstance(value[key], (dict, list)):
                return prefix + key
        for key, child in value.items():
            if isinstance(child, dict):
                found = _cursor_path(child, prefix + _field(key) + ".")
                if found:
                    return found
    return None


def _endpoint_fingerprint(method: str, path: str, operation: str | None = None) -> str:
    raw = f"{method.upper()}:{path}:{operation or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _action(group, path, hints, sample_args):
    first = group[0]
    parsed = urlparse(first["url"])
    method = first["method"]
    args = {}
    streams = {}
    pagination = {}
    bodies = [s["request_body"] for s in group]
    body = bodies[0]
    query = body.get("query") if isinstance(body, dict) else None
    operation = body.get("operationName") if isinstance(body, dict) else None
    # Opaque persisted operations and batches can be mutations. Only an explicit
    # GraphQL query document can be automatically replayed as a POST.
    graphql = isinstance(query, str) and re.match(r"^\s*query\b", query)
    if graphql and ('"' in query or '#' in query or re.search(r'\b\d{5,}\b', query)):
        raise ValueError("Use GraphQL variables instead of inline literals")
    if operation:
        _field(operation)
    op_read = bool(operation and not re.search(r"(?:mutation|create|update|delete|write)", str(operation), re.I))
    read = method in {"GET", "HEAD"} or (
        method == "POST" and (graphql or op_read) and not re.search(r"\b(mutation|subscription)\b", str(query or ""))
    )
    if method == "POST" and isinstance(body, dict) and any(key in body for key in ("requests", "indexName", "params", "search", "searchQuery")):
        read = True
    auth = first["auth"]
    kind = auth["kind"]
    descriptor = {"kind": kind}
    if kind in {"cookie_to_header", "page_signer"}:
        descriptor["bindings"] = [{"header": _field(b["header"]), "cookie": _field(b["cookie"])}
                                  for b in auth.get("bindings", auth.get("csrf_bindings", []))]
    request = {"method": method, "url": f"{parsed.scheme}://{parsed.netloc}{path}", "auth": descriptor}
    if "json" in first["safe_headers"].get("content-type", ""):
        request["headers"] = {"Content-Type": "application/json"}
    for header_name in ("accept", "accept-language"):
        value = first["safe_headers"].get(header_name)
        if value:
            request.setdefault("headers", {})[header_name.title() if header_name != "accept-language" else "Accept-Language"] = value
    if first["safe_headers"].get("x-requested-with"):
        request.setdefault("headers", {})["X-Requested-With"] = first["safe_headers"]["x-requested-with"]

    def variable(key, values, parent=""):
        _field(key)
        key_lower = key.lower()
        if key in streams:
            if values == streams[key]:
                return "{{" + key + "}}"
            key = parent + "_" + key
        streams[key] = values
        spec = args[key] = {"type": _kind(values), "required": True}
        value = values[0]
        if sample_args is not None:
            sample_args[key] = value
        if (
            len(values) == 1
            and (key_lower == "id" or key_lower.startswith("id_"))
            and str(value) not in hints
            and not _PRIVATE.search(key)
        ):
            spec.update(default=value, required=False)
        if key_lower in _CURSORS:
            spec.update(type="string", default=None, required=False)
            pagination.update(mode="cursor", arg=key, parameter=key_lower)
            cursor = _cursor_path(first["response_json"])
            if cursor:
                pagination["next"] = cursor
        elif key_lower in _COUNTS and isinstance(value, int) and 0 <= value <= 10000 and str(value) not in hints:
            spec.update(default=value, required=False)
            if key_lower in {"offset", "page", "pn", "page_num"} and not pagination:
                mode = "offset" if key_lower == "offset" else "page"
                pagination.update(mode=mode, parameter=key_lower, arg=key)
                if key_lower == "offset" and len(values) > 1 and isinstance(values[1], int) and values[1] > value:
                    pagination["step"] = values[1] - value
        elif isinstance(value, bool) and all(v == value for v in values) and not _PRIVATE.search(key):
            spec.update(default=value, required=False)
        elif key_lower in _SEARCH_KEYS and isinstance(value, str) and value and not _PRIVATE.search(key):
            spec.update(default=value, required=False)
        return "{{" + key + "}}"

    for key in first["path_args"]:
        variable(key, [s["path_args"][key] for s in group])
    queries = [s["query"] for s in group]
    if any(queries):
        request["query"] = {}
        for key in sorted(set().union(*queries)):
            vals = [q.get(key) for q in queries]
            if all(v is None or re.fullmatch(r"-?\d{1,15}", v) for v in vals):
                vals = [int(v) if v is not None else None for v in vals]
            elif all(v in ("true", "false") for v in vals):
                vals = [v == "true" for v in vals]
            request["query"][key] = variable(key, vals, "query")

    def template(rows, parent):
        out = {}
        for key in sorted(set().union(*rows)):
            vals = [row.get(key) for row in rows]
            if all(isinstance(v, dict) for v in vals):
                out[_field(key)] = template(vals, key)
            elif parent == "body" and (key == "operationName" or (key == "query" and graphql)):
                out[key] = vals[0]
            else:
                out[key] = variable(key, vals, parent)
        return out

    if body is not None:
        if not all(isinstance(b, dict) for b in bodies):
            raise ValueError("Only JSON object bodies can be learned")
        request["body"] = template(bodies, "body")
    payload = first["response_json"]
    extract, contract = hf._infer_extract_and_contract(payload, status=first["status"])
    contract["content_type"] = "json"
    contract["fingerprint"] = _endpoint_fingerprint(method, path, operation)
    if operation:
        contract["operation_name"] = operation
    contract.pop("min_items", None)
    for field in contract.get("required_keys", []):
        for part in field.split("."):
            _field(part)
    safe_fields = []
    for field in extract.get("fields", []):
        parts = str(field).split(".")
        if all(_IDENTIFIER.fullmatch(part) and not hf._is_opaque_blob_value(part) for part in parts) and not _PRIVATE.search(parts[-1]):
            safe_fields.append(str(field))
    extract["fields"] = safe_fields
    action = {"side_effect": "read" if read else "write", "tier": {
        "public": "http", "chrome_session": "mv3_fetch"
    }.get(kind, "page_fetch"), "request": request, "args": args, "extract": extract,
              "contract": contract, "samples": len(group), "compiled": True}
    if pagination:
        action["pagination"] = pagination
    elif len(group) >= 2:
        inferred_pg = infer_pagination(group)
        if inferred_pg:
            action["pagination"] = inferred_pg
    return action


def compile_samples(events, *, name=None, url=None, ui_actions=(), sample_args=None, allow_sensitive=False, observations=None):
    if name and hf.site_slug(name) != name:
        raise ValueError("Use a lowercase site name with letters, digits and hyphens")
    hints = {str(v) for a in ui_actions for v in (a.get("input_values") or [])}
    groups = defaultdict(list)
    for event in hf.filter_network_events(events, allow_sensitive=allow_sensitive):
        parsed = urlparse(event["url"])
        if parsed.username is not None or (url and not hf.is_same_site(event["url"], url)):
            continue
        if sample_args is None and (event["response_json"] is None or not event["status"]):
            continue
        path, event["path_args"] = _route(event["path"], hints)
        body = event["request_body"]
        op = (body.get("operationName") or body.get("query")) if isinstance(body, dict) else ""
        groups[(event["host"], event["method"], path, str(op or ""))].append(event)
    sites = {}
    for (host, method, path, _), rows in sorted(groups.items()):
        action = _action(rows, path, hints, sample_args)
        site = sites.setdefault(host, dict(schema_version=1, site=hf.site_slug(host), domain=host,
                                           shareable=True, auto_learned=False, actions={}))
        stem = hf._derive_action_name(method, path, action["request"].get("body"))
        key = stem
        index = 1
        while key in site["actions"]:
            index += 1
            key = f"{stem}_{index}"
        site["actions"][key] = action
        if observations is not None:
            data = project(rows[0]["response_json"], action["extract"], {})
            observations[host, key] = {
                "ms": rows[0]["ms"],
                "est_tokens": max(1, (len(json.dumps(data, ensure_ascii=False)) + 3) // 4),
            }
    if name and len(sites) > 1:
        raise ValueError("Name one API host at a time")
    for site in sites.values():
        if name:
            site["site"] = name
        if hf.audit_adapter_for_secrets(site):
            raise ValueError("Compiled adapter failed secret audit")
    return sites


def project(payload, extract, args):
    """Project a response payload using the compiled adapter's extract spec."""
    return hf.extract_projection(payload, extract, args)


def coerce_args(action, args):
    out = {}
    for key, value in args.items():
        if key not in action["args"]:
            raise ValueError("Unknown site argument")
        kind = action["args"][key]["type"]
        try:
            if kind == "string":
                value = str(value)
            elif kind == "int":
                value = int(str(value))
            elif kind == "float":
                value = float(value)
            elif isinstance(value, str):
                value = json.loads(value)
            if kind in ("bool", "array", "object") and not isinstance(value, {"bool": bool, "array": list, "object": dict}[kind]):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError(f"Expected {kind} for {key}") from None
        out[key] = value
    return out


def probe_site(spec, bg_fetch, tab_fetch):
    from urllib.parse import urlencode

    supplied = spec.get("actionSpec", {})
    if isinstance(spec.get("action"), dict):
        supplied = spec["action"]
    req = supplied.get("request", supplied) or spec
    url = req["url"]
    domain = hf.normalize_domain(url)
    if not domain or (spec.get("domain") and hf.normalize_domain(spec["domain"]) != domain):
        raise ValueError("Expected a matching endpoint domain")
    if req.get("query"):
        url += ("&" if "?" in url else "?") + urlencode(req["query"], doseq=True)
    event = dict(url=url, method=req.get("method", "GET"), request_body=req.get("body"),
                 request_headers=req.get("headers"), status=200, resource_type="fetch")
    values = {}
    sites = compile_samples([event], sample_args=values, allow_sensitive=bool(spec.get("allowSensitive")))
    if domain not in sites:
        raise ValueError("Endpoint excluded from probe")
    site = sites[domain]
    name, action = next(iter(site["actions"].items()))
    if isinstance(spec.get("action"), str):
        name = _field(spec["action"])
    if supplied.get("side_effect") == "write":
        action["side_effect"] = "write"
    elif spec.get("readSearch") and action["request"]["method"] == "POST" and urlparse(url).path.rstrip("/").endswith("/search"):
        action["side_effect"] = "read"
    auth = req.get("auth")
    if auth:
        if auth.get("kind") not in ("public", "chrome_session", "cookie_to_header", "page_signer"):
            raise ValueError("Unknown auth descriptor")
        action["request"]["auth"] = {"kind": auth["kind"], "bindings": [
            {"header": _field(b["header"]), "cookie": _field(b["cookie"])} for b in auth.get("bindings", [])
        ]}
    if supplied.get("request"):
        action.update(args=supplied.get("args", {}), contract=supplied.get("contract", action["contract"]))
        for field in ("url", "body", "query", "headers", "method"):
            if field in req:
                action["request"][field] = req[field]
        values = spec.get("sampleArgs", {})
    if hf.audit_adapter_for_secrets(action):
        raise ValueError("Probe failed secret audit")
    result = hf.probe_and_verify_action(domain, action, sample_args=values, bg_fetch_fn=bg_fetch, tab_fetch_fn=tab_fetch)
    result.pop("sample", None)
    for attempt in result.get("attempts", []):
        attempt.pop("reason", None)
    if not result["ok"] and not result.get("skipped"):
        result["reason"] = "No tier met the response contract"
    if result["ok"]:
        result["action_name"] = name
        site["actions"] = {name: result["action"]}
        if spec.get("save", True):
            result["saved_path"] = str(hf.save_adapter(site))
    return result


def heal_site(
    site,
    action=None,
    *,
    sites_dir=None,
    args=None,
    probe=None,
    relogin=None,
    rerecord=None,
    rescan_fetch_fn=None,
    enforce_cooldown: bool = False,
    force: bool = False,
    **transport,
):
    from fmu import site_heal

    adapter = hf.load_adapter(site, sites_dir=sites_dir)
    if not adapter:
        return {"ok": False, "error": "Site not found"}
    domain = adapter["domain"]
    if enforce_cooldown and not force:
        cd = site_heal.check_heal_cooldown(domain, action, sites_dir=sites_dir)
        if cd["cooling_down"]:
            return {
                "ok": False,
                "domain": domain,
                "cooling_down": True,
                "remaining_s": cd["remaining_s"],
                "error": f"Heal cooldown active for {domain} ({cd['remaining_s']}s remaining)",
            }
    healed, failed, diagnostics = {}, {}, {}
    updated_actions = dict(adapter["actions"])
    changed = False
    commit_reasons: list[str] = []

    def invoke_rerecord(callback, domain_name: str, action_name: str):
        """Call legacy two-argument and current zero-argument rerecord hooks."""
        params = inspect.signature(callback).parameters
        positional = [p for p in params.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        has_varargs = any(p.kind == p.VAR_POSITIONAL for p in params.values())
        return callback(domain_name, action_name) if has_varargs or len(positional) >= 2 else callback()
    for key, spec in adapter["actions"].items():
        if (action and key != action) or spec.get("side_effect") != "read":
            continue
        req_url = str((spec.get("request") or {}).get("url") or f"https://{domain}/")
        if callable(probe):
            result = probe(key, spec)
            level = "L2"
            if int(result.get("status") or 0) in (401, 403) and callable(relogin):
                login = relogin(req_url)
                if login is True or (isinstance(login, dict) and login.get("ok")):
                    result = probe(key, spec)
                    level = "L1"
            if result.get("ok"):
                healed[key] = {"tier": result.get("tier", spec.get("tier", "http")), "level": level, "steps": [level]}
                continue
            if result.get("drift_detected") and result.get("should_heal", True) and callable(rescan_fetch_fn):
                rescanned = site_heal.rescan_site_action(
                    adapter,
                    key,
                    example_args=args,
                    fetch_fn=rescan_fetch_fn,
                    verify_fn=lambda cand, a: probe(key, cand),
                )
                if rescanned.get("ok"):
                    updated_actions[key] = rescanned["action"]
                    changed = True
                    commit_reasons.append(f"rescan:{key}")
                    healed[key] = {
                        "tier": rescanned["action"].get("tier", "http"),
                        "level": "L1_rescan",
                        "steps": ["L1_rescan"],
                        "patches": rescanned.get("patches") or [],
                    }
                    continue
            if result.get("drift_detected") and result.get("should_heal", True) and callable(rerecord):
                replacement = invoke_rerecord(rerecord, domain, key)
                if isinstance(replacement, dict) and replacement.get("became_write"):
                    failed[key] = replacement.get("reason") or "Endpoint became a mutating write"
                    diagnostics[key] = {"became_write": True, "prior_preserved": True}
                    continue
                if isinstance(replacement, dict) and replacement.get("side_effect", "read") == "read":
                    candidate = {**adapter, "actions": {**updated_actions, key: replacement}}
                    if hf.audit_adapter_for_secrets(candidate):
                        raise ValueError("Re-recorded adapter failed secret audit")
                    updated_actions[key] = replacement
                    changed = True
                    commit_reasons.append(f"rerecord:{key}")
                    healed[key] = {"tier": replacement.get("tier", "http"), "level": "L3", "steps": ["L3"]}
                    continue
                failed[key] = "Replacement failed verification"
                diagnostics[key] = {
                    "contract_diff": result.get("contract_diff") or hf.diff_contract(int(result.get("status") or 0), None, spec.get("contract"), reason=str(result.get("reason") or "Replacement failed verification")),
                    "reprobe_command": f"fmu learn {req_url}",
                    "prior_preserved": True,
                }
                continue
            failed[key] = result.get("reason", "Read failed")
            if result.get("drift_detected") or result.get("contract_diff"):
                diagnostics[key] = {
                    "contract_diff": result.get("contract_diff") or hf.diff_contract(int(result.get("status") or 0), None, spec.get("contract"), reason=str(result.get("reason") or "Read failed")),
                    "reprobe_command": f"fmu learn {req_url}",
                    "prior_preserved": True,
                }
            continue
        try:
            result = hf.run_site_action(site, key, args, sites_dir=sites_dir, auto_heal=True, relogin=relogin, **transport)
        except (OSError, ValueError) as exc:
            failed[key] = str(exc)
            continue
        if result["ok"]:
            steps = list(result.get("healing") or [])
            new_tier = result["tier"]
            if new_tier != spec.get("tier"):
                updated_actions[key] = {**spec, "tier": new_tier}
                changed = True
                commit_reasons.append(f"tier:{key}")
            healed[key] = {"tier": new_tier, "level": steps[-1] if steps else "L2", "steps": steps or ["L2"]}
        elif result.get("drift_detected"):
            diag = {
                "status": result.get("status"),
                "content_type": result.get("content_type", ""),
                "failure_class": result.get("failure_class"),
                "recovery": result.get("recovery"),
                "contract_diff": result.get("contract_diff") or {},
                "reprobe_command": result.get("reprobe_command") or f"fmu learn {req_url}",
                "prior_preserved": True,
            }
            if result.get("should_heal", True) and callable(rescan_fetch_fn):
                def _verify_rescan(cand, a):
                    checked_r = hf.probe_and_verify_action(
                        domain, cand, sample_args=a,
                        bg_fetch_fn=transport.get("bg_fetch_fn"), tab_fetch_fn=transport.get("tab_fetch_fn"),
                    )
                    return {"status": 200 if checked_r["ok"] else 500, "json": checked_r.get("sample") if checked_r["ok"] else None}

                rescanned = site_heal.rescan_site_action(
                    adapter, key, example_args=args, fetch_fn=rescan_fetch_fn, verify_fn=_verify_rescan
                )
                if rescanned.get("ok"):
                    updated_actions[key] = rescanned["action"]
                    changed = True
                    commit_reasons.append(f"rescan:{key}")
                    healed[key] = {
                        "tier": rescanned["action"].get("tier", "http"),
                        "level": "L1_rescan",
                        "steps": ["L1_rescan"],
                        "patches": rescanned.get("patches") or [],
                    }
                    continue
            if result.get("should_heal", True) and callable(rerecord):
                rec = invoke_rerecord(rerecord, domain, key)
                if isinstance(rec, dict) and rec.get("became_write"):
                    failed[key] = rec.get("reason") or "Endpoint became a mutating write"
                    diagnostics[key] = {**diag, "became_write": True}
                    continue
                replacement = rec.get(domain, {}).get("actions", {}).get(key) if isinstance(rec, dict) else None
                if replacement and replacement.get("side_effect") == "read":
                    checked = hf.probe_and_verify_action(
                        domain, replacement, sample_args=args,
                        bg_fetch_fn=transport.get("bg_fetch_fn"), tab_fetch_fn=transport.get("tab_fetch_fn"),
                    )
                    if checked["ok"]:
                        candidate = {**adapter, "actions": {**updated_actions, key: checked["action"]}}
                        if not hf.audit_adapter_for_secrets(candidate):
                            updated_actions[key] = checked["action"]
                            changed = True
                            commit_reasons.append(f"rerecord:{key}")
                            healed[key] = {"tier": checked["tier"], "level": "L3", "steps": ["L3"]}
                            continue
                failed[key] = "Replacement failed verification"
                diagnostics[key] = diag
                continue
            failed[key] = result.get("reason", "Read failed")
            diagnostics[key] = diag
        else:
            failed[key] = result.get("reason", "Read failed")
    if changed:
        sdir = hf.get_sites_dir(sites_dir)
        raw_path = adapter.get("_path")
        active_path = Path(raw_path) if raw_path and Path(raw_path).is_file() else (sdir / f"{domain}.yaml")
        snapshot_path = None
        if active_path.is_file():
            hdir = site_heal.history_dir(domain, sites_dir=sdir)
            from datetime import datetime, timezone
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
            snapshot_path = hdir / f"{stamp}_heal.yaml"
            if active_path.suffix.lower() == ".json":
                snap_text = hf._dump_adapter_text({k: v for k, v in adapter.items() if not str(k).startswith("_")})
            else:
                snap_text = active_path.read_text(encoding="utf-8")
            hf._write_private_text(snapshot_path, snap_text)
        saved = hf.save_adapter({**adapter, "actions": updated_actions}, sites_dir=sites_dir, merge=False, backup=True)
        site_heal.append_heal_log(
            domain,
            {
                "event": "heal",
                "reasons": commit_reasons,
                "healed": list(healed),
                "previous_snapshot": str(snapshot_path) if snapshot_path else None,
                "adapter_path": str(saved),
            },
            sites_dir=sdir,
        )
    ok_overall = bool(healed) and not failed
    if enforce_cooldown:
        site_heal.record_heal_outcome(domain, action, succeeded=ok_overall, sites_dir=sites_dir)
    out = {"ok": ok_overall, "domain": domain, "healed": healed, "failed": failed}
    if diagnostics:
        out["diagnostics"] = diagnostics
    return out


# --- [1.1] 2-Run Differential Slot Inference + 3rd-Value Holdout Verification --------------------

def _classify_generated_value(v1: Any, v2: Any) -> str | None:
    s1, s2 = str(v1), str(v2)
    if _UUID_VAL_RE.fullmatch(s1) and _UUID_VAL_RE.fullmatch(s2):
        return "uuid"
    if _EPOCH_MS_RE.fullmatch(s1) and _EPOCH_MS_RE.fullmatch(s2):
        return "timestamp_ms"
    if _EPOCH_S_RE.fullmatch(s1) and _EPOCH_S_RE.fullmatch(s2):
        return "timestamp_s"
    if _HEX_NONCE_RE.fullmatch(s1) and _HEX_NONCE_RE.fullmatch(s2):
        return "nonce_hex"
    return None


def _request_view_from_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "url": str(event.get("url") or ""),
        "headers": dict(event.get("safe_headers") or event.get("request_headers") or event.get("headers") or {}),
        "body": event.get("request_body") if "request_body" in event else event.get("body"),
    }


def _infer_scalar_type(v1: Any, v2: Any) -> str:
    if isinstance(v1, bool) and isinstance(v2, bool):
        return "bool"
    if isinstance(v1, int) and isinstance(v2, int):
        return "int"
    if isinstance(v1, (int, float)) and isinstance(v2, (int, float)):
        return "float"
    if isinstance(v1, list) and isinstance(v2, list):
        return "array"
    if isinstance(v1, dict) and isinstance(v2, dict):
        return "object"
    return "string"


def infer_differential_slots(
    event1: dict[str, Any],
    event2: dict[str, Any],
    args1: dict[str, Any],
    args2: dict[str, Any],
) -> dict[str, Any]:
    """Diff two recorded runs on the same endpoint.

    - Matching constant fields stay verbatim (never parameterized).
    - Fields that differ AND match `(args1[k], args2[k])` become typed parameter slots.
    - Fields that differ without matching any example input become `gen` (uuid/timestamp/nonce) or `omit: true`.
    """
    req1 = _request_view_from_event(event1)
    req2 = _request_view_from_event(event2)
    slots1 = site_codec.walk_slots(req1)
    slots2 = site_codec.walk_slots(req2)
    map1 = {tuple(p): v for p, v in slots1}
    map2 = {tuple(p): v for p, v in slots2}

    param_slots: list[dict[str, Any]] = []
    static_constants: list[dict[str, Any]] = []
    arg_defs: dict[str, dict[str, Any]] = {}

    for path_tuple in map1:
        v1 = map1[path_tuple]
        steps = list(path_tuple)
        if path_tuple not in map2:
            param_slots.append({"path": steps, "omit": True})
            continue
        v2 = map2[path_tuple]
        if v1 == v2:
            static_constants.append({"path": steps, "value": v1})
            continue

        matched_arg: str | None = None
        for k in args1:
            if k not in args2:
                continue
            a1, a2 = args1[k], args2[k]
            if (v1 == a1 and v2 == a2) or (str(v1) == str(a1) and str(v2) == str(a2)):
                matched_arg = k
                break
        if matched_arg is not None:
            arg_type = _infer_scalar_type(args1[matched_arg], args2[matched_arg])
            param_slots.append({"arg": matched_arg, "path": steps, "type": arg_type})
            arg_defs[matched_arg] = {"type": arg_type, "required": True}
            continue

        gen_kind = _classify_generated_value(v1, v2)
        if gen_kind is not None:
            param_slots.append({"path": steps, "gen": gen_kind})
        else:
            param_slots.append({"path": steps, "omit": True})

    for path_tuple in map2:
        if path_tuple not in map1:
            param_slots.append({"path": list(path_tuple), "omit": True})

    return {
        "slots": param_slots,
        "args": arg_defs,
        "static_constants": static_constants,
    }


def verify_holdout(
    action: dict[str, Any],
    holdout_args: dict[str, Any],
    execute_fn,
    *,
    prior_payloads: tuple[Any, ...] = (),
) -> dict[str, Any]:
    """Replay a compiled action with a third unseen holdout value (`args3`) to prove generalization."""
    method, url, headers, body, _merged = hf._build_request_url_and_payload(action, holdout_args)
    res = execute_fn(method, url, headers, body)
    status = int(res.get("status") or 0)
    payload = res.get("json")
    body_text = str(res.get("body") or "")
    if payload is None and body_text.lstrip().startswith(("{", "[")):
        try:
            payload = json.loads(body_text)
        except ValueError:
            payload = None
    clf = site_classify.classify_response(
        status,
        payload,
        headers=res.get("headers") or {},
        body_text=body_text,
        content_type=str(res.get("contentType") or res.get("content_type") or ""),
        contract=action.get("contract"),
    )
    if clf.category != "ok":
        return {"ok": False, "classification": clf.to_dict(), "status": status, "reason": clf.reason}

    # Check that output isn't frozen to an identical constant payload if holdout args differ
    changed_from_prior = not prior_payloads or all(payload != p for p in prior_payloads)
    return {
        "ok": True,
        "status": status,
        "generalized": changed_from_prior,
        "shape": site_classify.shape_of(payload) if payload is not None else None,
        "payload": payload,
    }


def compile_differential(
    run1: tuple[dict[str, Any], dict[str, Any]],
    run2: tuple[dict[str, Any], dict[str, Any]],
    *,
    holdout_args: dict[str, Any] | None = None,
    execute_fn=None,
    name: str | None = None,
    allow_sensitive: bool = False,
) -> dict[str, Any]:
    """Compile a verified single-action adapter from two differential runs and an optional 3rd holdout run."""
    ev1_raw, args1 = run1
    ev2_raw, args2 = run2
    ev1 = hf.scrub_network_event(ev1_raw)
    ev2 = hf.scrub_network_event(ev2_raw)
    if not allow_sensitive and (hf.is_sensitive_host(ev1["host"], ev1["path"]) or hf.is_sensitive_host(ev2["host"], ev2["path"])):
        raise ValueError("Sensitive host excluded from differential compilation")

    diff = infer_differential_slots(ev1, ev2, args1, args2)
    parsed = urlparse(ev1["url"])
    method = ev1["method"]
    body = ev1.get("request_body")
    action_name = hf._derive_action_name(method, parsed.path, body)
    read = hf._classify_side_effect(method, body) == "read"
    auth = ev1["auth"]
    tier = "page_fetch" if ev1.get("requires_page_signer") else (
        "http" if auth["kind"] == "public" else "mv3_fetch"
    )
    extract, contract = hf._infer_extract_and_contract(ev1.get("response_json"), status=ev1.get("status") or 200)
    contract["fingerprint"] = _endpoint_fingerprint(method, parsed.path, body.get("operationName") if isinstance(body, dict) else None)
    if ev1.get("response_json") is not None:
        contract["shape_baseline"] = site_classify.shape_of(ev1["response_json"], items_path=extract.get("items"))

    req_spec: dict[str, Any] = {
        "method": method,
        "url": ev1["url"],
        "auth": auth,
        "slots": diff["slots"],
    }
    if ev1.get("safe_headers"):
        req_spec["headers"] = dict(ev1["safe_headers"])
    if body is not None:
        req_spec["body"] = body

    action: dict[str, Any] = {
        "side_effect": "read" if read else "write",
        "tier": tier,
        "request": req_spec,
        "args": diff["args"],
        "extract": extract,
        "contract": contract,
        "samples": 2,
        "differential": True,
        "static_constants_count": len(diff["static_constants"]),
        "verified": False,
    }
    pg = infer_pagination([ev1, ev2])
    if pg:
        action["pagination"] = pg

    if holdout_args is not None:
        if execute_fn is None:
            raise ValueError("holdout_args requires execute_fn")
        hv = verify_holdout(
            action,
            holdout_args,
            execute_fn,
            prior_payloads=(ev1.get("response_json"), ev2.get("response_json")),
        )
        if not hv["ok"]:
            raise ValueError(f"Holdout verification failed: {hv['reason']}")
        action["verified"] = True
        action["holdout_verified"] = True
        action["holdout_generalized"] = bool(hv["generalized"])

    domain = ev1["host"]
    adapter = {
        "schema_version": hf.ADAPTER_SCHEMA_VERSION,
        "site": name or hf.site_slug(domain),
        "domain": domain,
        "shareable": True,
        "auto_learned": False,
        "actions": {action_name: action},
    }
    if hf.audit_adapter_for_secrets(adapter):
        raise ValueError("Differentially compiled adapter failed secret audit")
    return adapter


# --- [1.4] Multi-Step Data-Flow Dependency Graph + Provenance Classification ---------------------

def _search_value_in_payload(payload: Any, needle: str, prefix: str = "", depth: int = 0) -> str | None:
    if depth > 6 or not needle or len(needle) < 3:
        return None
    if isinstance(payload, dict):
        for k, v in payload.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v) == needle:
                return sub
            found = _search_value_in_payload(v, needle, sub, depth + 1)
            if found:
                return found
    elif isinstance(payload, list):
        for idx, item in enumerate(payload[:40]):
            sub = f"{prefix}.{idx}" if prefix else str(idx)
            if isinstance(item, (str, int, float)) and not isinstance(item, bool) and str(item) == needle:
                return sub
            found = _search_value_in_payload(item, needle, sub, depth + 1)
            if found:
                return found
    return None


def classify_provenance(
    value: Any,
    *,
    cookies: dict[str, str] | None = None,
    storage: dict[str, str] | None = None,
    bundle_literals: dict[str, str] | None = None,
    prior_responses: list[dict[str, Any]] | None = None,
    prior_requests: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Classify the provenance of a non-user-arg request value into Derived / CookieIn / StorageIn / StaticBundle / Generated."""
    if value is None:
        return None
    sval = str(value).strip()
    if len(sval) < 3:
        return None

    # 1. Derived from an earlier response (1-hop lookup: JSON body or response headers)
    for idx, resp in enumerate(prior_responses or []):
        r_headers = resp.get("response_headers") or resp.get("headers") or {}
        for hk, hv in r_headers.items():
            if str(hv).strip() == sval:
                return {"kind": "Derived", "from_step": idx, "from_source": "header", "from_path": str(hk)}
        r_json = resp.get("response_json")
        if r_json is not None:
            path = _search_value_in_payload(r_json, sval)
            if path:
                return {"kind": "Derived", "from_step": idx, "from_source": "json", "from_path": path}

    # 2. CookieIn (cookie-to-header/param echo)
    for ck, cv in (cookies or {}).items():
        if len(str(cv)) >= 4 and str(cv) == sval:
            return {"kind": "CookieIn", "cookie": str(ck)}

    # 3. StorageIn (localStorage / sessionStorage)
    for sk, sv in (storage or {}).items():
        if len(str(sv)) >= 4 and str(sv) == sval:
            return {"kind": "StorageIn", "storage_key": str(sk)}

    # 4. StaticBundle (public API key / literal in JS bundle)
    for bk, bv in (bundle_literals or {}).items():
        if len(str(bv)) >= 4 and str(bv) == sval:
            return {"kind": "StaticBundle", "bundle_key": str(bk)}

    # 5. Generated (client-minted UUID/timestamp/nonce or correlation ID linking steps)
    gen_kind: str | None = None
    if _UUID_VAL_RE.fullmatch(sval):
        gen_kind = "uuid"
    elif _EPOCH_MS_RE.fullmatch(sval):
        gen_kind = "timestamp_ms"
    elif _EPOCH_S_RE.fullmatch(sval):
        gen_kind = "timestamp_s"
    elif _HEX_NONCE_RE.fullmatch(sval):
        gen_kind = "nonce_hex"

    if gen_kind is not None:
        linked_step = None
        for idx, preq in enumerate(prior_requests or []):
            for _, pv in site_codec.walk_slots(_request_view_from_event(preq)):
                if str(pv) == sval:
                    linked_step = idx
                    break
            if linked_step is not None:
                break
        out: dict[str, Any] = {"kind": "Generated", "gen": gen_kind}
        if linked_step is not None:
            out["linked_step"] = linked_step
        return out

    return None


def build_dependency_dag(
    events: list[dict[str, Any]],
    *,
    cookies: dict[str, str] | None = None,
    storage: dict[str, str] | None = None,
    bundle_literals: dict[str, str] | None = None,
    user_args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile a multi-step recorded trace into a declarative ordered DAG with ranked cheapest-rung holes."""
    user_vals = {str(v): k for k, v in (user_args or {}).items() if v is not None}
    steps_out: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    for idx, ev in enumerate(events):
        req_view = _request_view_from_event(ev)
        ev_cookies = dict(cookies or {})
        raw_hdrs = ev.get("request_headers") or ev.get("headers") or {}
        for hk, hv in raw_hdrs.items():
            if str(hk).lower() == "cookie":
                ev_cookies.update(hf._parse_cookie_header(str(hv)))

        holes: list[dict[str, Any]] = []
        # Check non-cookie headers + all walked request slots
        candidates: list[tuple[list[str], Any]] = list(site_codec.walk_slots(req_view))
        for hk, hv in raw_hdrs.items():
            kl = str(hk).lower()
            if kl in ("cookie", "host", "user-agent", "accept", "accept-language", "content-length", "content-type"):
                continue
            candidates.append(([f"header:{hk}"], hv))

        for slot_path, val in candidates:
            sval = str(val)
            if sval in user_vals:
                holes.append({
                    "path": slot_path,
                    "ways": [{"kind": "UserArg", "arg": user_vals[sval]}],
                })
                continue
            prov = classify_provenance(
                val,
                cookies=ev_cookies,
                storage=storage,
                bundle_literals=bundle_literals,
                prior_responses=events[:idx],
                prior_requests=events[:idx],
            )
            if prov is not None:
                holes.append({"path": slot_path, "ways": [prov]})
                if prov["kind"] == "Derived":
                    edges.append({
                        "from_step": prov["from_step"],
                        "to_step": idx,
                        "from_path": prov["from_path"],
                        "to_slot": slot_path,
                    })

        scrubbed = hf.scrub_network_event(ev)
        steps_out.append({
            "step": idx,
            "method": scrubbed["method"],
            "url": scrubbed["url"],
            "auth": scrubbed["auth"],
            "holes": holes,
        })

    return {"steps": steps_out, "edges": edges}


# --- [1.6] Automatic Pagination Protocol Inference + Silent Result-Cap Detection -----------------

def _find_cursor_in_response(payload: Any, target: str, prefix: str = "", depth: int = 0) -> str | None:
    if depth > 5 or not target:
        return None
    if isinstance(payload, dict):
        for k, v in payload.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v) == target and _CURSOR_KEY_RE.search(str(k)):
                return sub
            found = _find_cursor_in_response(v, target, sub, depth + 1)
            if found:
                return found
    return None


def _slot_arg_name(slot_path: list[str]) -> str:
    last = slot_path[-1]
    if last.startswith("json:"):
        tok = last.rsplit("/", 1)[-1]
        return re.sub(r"[^A-Za-z0-9_]", "_", tok) or "cursor"
    if ":" in last:
        return re.sub(r"[^A-Za-z0-9_]", "_", last.split(":", 1)[1]) or "cursor"
    return "cursor"


def infer_pagination(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Infer cursor / page / offset pagination by pairing two requests differing in exactly one non-header slot."""
    if len(events) < 2:
        return None
    for i in range(len(events) - 1):
        ev1, ev2 = events[i], events[i + 1]
        slots1 = {tuple(p): v for p, v in site_codec.walk_slots(_request_view_from_event(ev1)) if not p[0].startswith("header:")}
        slots2 = {tuple(p): v for p, v in site_codec.walk_slots(_request_view_from_event(ev2)) if not p[0].startswith("header:")}
        all_keys = set(slots1) | set(slots2)
        diffs = [k for k in all_keys if slots1.get(k) != slots2.get(k)]
        if len(diffs) != 1:
            continue
        diff_path = list(diffs[0])
        v1 = slots1.get(diffs[0])
        v2 = slots2.get(diffs[0])
        if v2 is None or v2 == "":
            continue
        arg_name = _slot_arg_name(diff_path)

        # 1. Cursor pagination: v2 appeared in response #1 under a cursor-like key
        resp1 = ev1.get("response_json")
        if resp1 is not None:
            cursor_resp_path = _find_cursor_in_response(resp1, str(v2))
            if cursor_resp_path:
                return {
                    "mode": "cursor",
                    "arg": arg_name,
                    "parameter": arg_name.lower(),
                    "slot_path": diff_path,
                    "next": cursor_resp_path,
                }

        # 2. Numeric page or offset pagination
        try:
            n1 = int(str(v1)) if v1 is not None else 0
            n2 = int(str(v2))
        except ValueError:
            continue
        delta = n2 - n1
        if delta == 1 and n1 in (0, 1):
            return {
                "mode": "page",
                "arg": arg_name,
                "parameter": arg_name.lower(),
                "slot_path": diff_path,
                "step": 1,
            }
        if delta > 1:
            return {
                "mode": "offset",
                "arg": arg_name,
                "parameter": arg_name.lower(),
                "slot_path": diff_path,
                "step": delta,
            }
    return None


def _find_reported_total(payload: Any, depth: int = 0) -> int | None:
    if depth > 3 or not isinstance(payload, dict):
        return None
    for k, v in payload.items():
        if _TOTAL_KEY_RE.match(str(k)) and isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            return v
    for v in payload.values():
        if isinstance(v, dict):
            found = _find_reported_total(v, depth + 1)
            if found is not None:
                return found
    return None


def detect_silent_cap(
    page1_payload: Any,
    *,
    page2_payload: Any = None,
    items_path: str | None = None,
    pagination: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Detect silent result truncation caps by checking reported totals, round caps, and page-2 deduplication."""
    list_path, rows1 = site_classify._find_primary_list(page1_payload, items_path=items_path)
    count1 = len(rows1)
    reported_total = _find_reported_total(page1_payload)
    reasons: list[str] = []
    silent_cap = False
    completeness_unverified = False

    if reported_total is not None and reported_total > count1:
        if not pagination:
            silent_cap = True
            completeness_unverified = True
            reasons.append(f"Response reports total={reported_total} but only {count1} items returned without pagination")

    if page2_payload is not None:
        _, rows2 = site_classify._find_primary_list(page2_payload, items_path=list_path)
        if rows2 and rows2 == rows1:
            silent_cap = True
            completeness_unverified = True
            reasons.append("Page 2 returned identical rows to page 1 (pagination ignored or capped)")
        elif not rows2 and reported_total is not None and count1 < reported_total:
            silent_cap = True
            completeness_unverified = True
            reasons.append(f"Page 2 returned 0 items despite reported total={reported_total} > {count1}")
    elif count1 in _COMMON_SILENT_CAPS and not pagination:
        completeness_unverified = True
        reasons.append(f"Returned exact round cap ({count1} items) without pagination verification")

    return {
        "list_path": list_path,
        "item_count": count1,
        "reported_total": reported_total,
        "silent_cap_suspected": silent_cap,
        "completeness_unverified": completeness_unverified,
        "reasons": reasons,
    }
