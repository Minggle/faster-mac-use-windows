# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Non-intrusive `--dry-run` preflight self-checks for Site2CLI capture and call flows.

Validates target URL, existing matching site adapters/captures, bridge/Chrome readiness,
and adapter/argument syntax BEFORE launching any browser tab or hitting a live site.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
from typing import Any, Callable
from urllib.parse import urlparse

from fmu import headlessify as hf
from fmu import site_compiler
from fmu import site_har
from fmu import site_registry
from fmu import site_url_match
from fmu import site_vet

SHARED_RUNTIME_SOCK = "/tmp/fmu-runtime.sock"


def _default_runtime_sock() -> str:
    return os.environ.get("FMU_RUNTIME_SOCK", SHARED_RUNTIME_SOCK)


def check_bridge_readiness(
    *,
    socket_path: str | None = None,
    timeout_s: float = 0.8,
) -> dict[str, Any]:
    """Inspect live daemon + Chrome MV3 bridge status without spawning the daemon or opening Chrome."""
    sock = socket_path if socket_path is not None else _default_runtime_sock()
    if not Path(sock).exists():
        return {
            "daemon_running": False,
            "bridge_connected": False,
            "chrome_ready": False,
            "runtime_version": "",
        }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout_s)
        try:
            conn.connect(sock)
            conn.sendall(b'{"runtimeHandshake":true,"bridgeStatus":true,"format":"json"}\n')
            with conn.makefile("r", encoding="utf-8") as resp:
                line = resp.readline()
        except OSError:
            return {
                "daemon_running": False,
                "bridge_connected": False,
                "chrome_ready": False,
                "runtime_version": "",
            }
    if not line.strip():
        return {
            "daemon_running": True,
            "bridge_connected": False,
            "chrome_ready": False,
            "runtime_version": "",
        }
    try:
        info = json.loads(line)
    except ValueError:
        connected = "connected=true" in line.lower()
        return {
            "daemon_running": True,
            "bridge_connected": connected,
            "chrome_ready": connected,
            "runtime_version": "",
        }
    connected = bool(info.get("connected"))
    return {
        "daemon_running": True,
        "bridge_connected": connected,
        "chrome_ready": connected,
        "runtime_version": str(info.get("runtimeVersion") or ""),
    }


def _validate_target_url(url: str, *, allow_sensitive: bool = False) -> tuple[dict[str, Any], list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    raw = str(url or "").strip()
    if not raw:
        errors.append("Target URL is required")
        return {"url": raw, "valid": False, "scheme": "", "domain": "", "sensitive": False}, errors, warnings
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = hf.normalize_domain(parsed.hostname)
    if scheme not in ("http", "https"):
        errors.append(f"Target URL must use http:// or https:// scheme (got {scheme or 'none'!r})")
    if not host:
        errors.append("Target URL is missing a valid hostname")
    if parsed.username is not None or parsed.password is not None:
        errors.append("Target URL must not contain embedded userinfo credentials")
    sensitive = bool(host and hf.is_sensitive_host(host, parsed.path))
    if sensitive and not allow_sensitive:
        warnings.append(f"Host '{host}' is classified as sensitive; capture/probe excludes it unless --allow-sensitive is set")
    tier0 = hf.TIER0_HINTS.get(host)
    if tier0:
        warnings.append(f"Official Tier-0 tool available for {host}: {tier0['tool']} ({tier0['note']})")
    info: dict[str, Any] = {
        "url": raw,
        "valid": len(errors) == 0,
        "scheme": scheme,
        "domain": host,
        "path": parsed.path or "/",
        "sensitive": sensitive,
    }
    if tier0:
        info["tier0_hint"] = tier0
    return info, errors, warnings


def preflight_capture(
    url: str | None = None,
    *,
    name: str | None = None,
    from_har: str | Path | None = None,
    save_har: str | Path | None = None,
    allow_sensitive: bool = False,
    extra_spec: dict[str, Any] | None = None,
    sites_dir: Path | str | None = None,
    captures_dir: Path | str | None = None,
    bridge_check_fn: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Preflight self-check for Site2CLI capture flows (`learn`, `headlessify watch/probe`)."""
    errors: list[str] = []
    warnings: list[str] = []

    url_info: dict[str, Any] = {"url": url or "", "valid": True, "scheme": "", "domain": "", "sensitive": False}
    if url:
        url_info, u_err, u_warn = _validate_target_url(url, allow_sensitive=allow_sensitive)
        errors.extend(u_err)
        warnings.extend(u_warn)
    elif not from_har:
        errors.append("Capture requires a target URL or --from-har file")

    if name is not None:
        if hf.site_slug(name) != name:
            errors.append(f"Invalid --name {name!r}: use lowercase letters, digits, and hyphens")

    har_info: dict[str, Any] | None = None
    if from_har:
        hp = Path(from_har).expanduser()
        if not hp.is_file():
            errors.append(f"HAR file not found: {hp}")
            har_info = {"path": str(hp), "valid": False}
        else:
            try:
                parsed_har = json.loads(hp.read_text(encoding="utf-8"))
                entries = (parsed_har.get("log") or {}).get("entries")
                if not isinstance(entries, list):
                    raise ValueError("HAR requires log.entries list")
                har_info = {
                    "path": str(hp),
                    "valid": True,
                    "entry_count": len(entries),
                    "scrubbed": bool(((parsed_har.get("log") or {}).get("_fmu") or {}).get("scrubbed")),
                }
            except (OSError, ValueError, TypeError) as exc:
                errors.append(f"Invalid HAR file '{hp}': {exc}")
                har_info = {"path": str(hp), "valid": False}

    save_har_info: dict[str, Any] | None = None
    if save_har is not None:
        raw_sh = str(save_har).strip()
        if raw_sh and raw_sh.lower() != "auto":
            sp = Path(raw_sh).expanduser()
            parent = sp.parent
            save_har_info = {"destination": str(sp), "parent_exists": parent.exists()}
        else:
            cdir = site_har.get_captures_dir(captures_dir)
            save_har_info = {"destination": str(cdir), "mode": "captures_store"}

    if extra_spec:
        leaks = hf.audit_adapter_for_secrets(extra_spec)
        if leaks:
            errors.append(f"Probe spec failed secret audit: {leaks[0]}")

    domain = str(url_info.get("domain") or "")
    matching_adapters: list[dict[str, Any]] = []
    url_matches: list[dict[str, Any]] = []
    reusable_captures: list[dict[str, Any]] = []
    bundled_slug: str | None = None

    if domain:
        reg_site = hf.registrable_site(domain)
        for ad in hf.list_adapters(sites_dir=sites_dir):
            ad_dom = hf.normalize_domain(ad.get("domain"))
            if ad_dom == domain or (reg_site and hf.registrable_site(ad_dom) == reg_site):
                matching_adapters.append(
                    {
                        "site": ad.get("site"),
                        "domain": ad_dom,
                        "actions": sorted((ad.get("actions") or {}).keys()),
                    }
                )
        if url_info.get("valid") and url:
            url_matches = [
                {"site": m.site, "domain": m.domain, "action": m.action, "args": m.args, "score": m.score}
                for m in site_url_match.match_url(url, sites_dir=sites_dir)
            ]
        bundled_slug = site_registry.bundled_install_slug(domain)
        for cap in site_har.list_captures(domain=domain, captures_dir=captures_dir):
            reusable_captures.append(
                {
                    "run_id": cap["run_id"],
                    "captured_at": cap.get("captured_at"),
                    "entry_count": cap.get("entry_count", 0),
                    "reengineer_command": f"fmu site re-engineer {cap['run_id']}",
                }
            )
        if reusable_captures:
            warnings.append(
                f"Found {len(reusable_captures)} cached HAR capture(s) for {domain}; "
                f"reuse offline via: {reusable_captures[0]['reengineer_command']}"
            )

    if bridge_check_fn is not None:
        bridge = bridge_check_fn()
    elif os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"):
        bridge = {"daemon_running": False, "bridge_connected": False, "chrome_ready": False, "runtime_version": ""}
    else:
        bridge = check_bridge_readiness()

    needs_browser = not bool(from_har)
    if needs_browser and not bridge.get("chrome_ready"):
        warnings.append(
            "Chrome bridge is not connected; interactive browser capture requires Chrome bridge "
            "(public JSON endpoints and --from-har work offline)"
        )

    return {
        "ok": len(errors) == 0,
        "dry_run": True,
        "mode": "capture",
        "tabs_opened": 0,
        "network_hits": 0,
        "target": url_info,
        "from_har": har_info,
        "save_har": save_har_info,
        "existing_adapters": matching_adapters,
        "url_matches": url_matches,
        "bundled_registry_slug": bundled_slug,
        "reusable_captures": reusable_captures,
        "readiness": {
            **bridge,
            "needs_bridge": needs_browser,
            "ready": (not needs_browser) or bool(bridge.get("chrome_ready")),
        },
        "errors": errors,
        "warnings": warnings,
    }


def preflight_call(
    site_name: str,
    action_name: str = "auto",
    action_args: dict[str, Any] | None = None,
    *,
    adapter_path: str | Path | None = None,
    confirm_write: bool = False,
    sites_dir: Path | str | None = None,
    bridge_check_fn: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Preflight self-check for Site2CLI call flows (`fmu site [run] <site> <action> --dry-run`)."""
    errors: list[str] = []
    warnings: list[str] = []

    adapter: dict[str, Any] | None = None
    spec_valid = True
    if adapter_path:
        ap = Path(adapter_path).expanduser()
        if not ap.is_file():
            errors.append(f"Adapter file not found: {ap}")
            spec_valid = False
        else:
            try:
                adapter = hf._parse_adapter_text(ap.read_text(encoding="utf-8"), suffix=ap.suffix.lower())
            except (OSError, ValueError) as exc:
                errors.append(f"Invalid adapter syntax in '{ap}': {exc}")
                spec_valid = False
    else:
        adapter = hf.load_adapter(site_name, sites_dir=sites_dir)
        if adapter is None:
            hint = site_registry.install_hint(site_name)
            errors.append(f"No site adapter found for '{site_name}' (try: {hint})")
            spec_valid = False

    if adapter is None:
        return {
            "ok": False,
            "dry_run": True,
            "mode": "call",
            "tabs_opened": 0,
            "network_hits": 0,
            "site": site_name,
            "action": action_name,
            "spec_valid": False,
            "errors": errors,
            "warnings": warnings,
        }

    # Validate adapter security & schema syntax
    secret_violations = hf.audit_adapter_for_secrets(adapter)
    ad_domain = hf.normalize_domain(adapter.get("domain"))
    is_loopback = ad_domain in ("localhost", "127.0.0.1", "::1")
    vet_res = site_vet.vet_adapter(adapter, strict_pure_data=True, allow_sensitive_host=is_loopback)
    if secret_violations:
        errors.append(f"Adapter failed secret audit: {secret_violations[0]}")
        spec_valid = False
    if not vet_res.ok:
        errors.append(f"Adapter failed security vetting: {'; '.join(vet_res.violations[:3])}")
        spec_valid = False

    actions = adapter.get("actions")
    if not isinstance(actions, dict) or not actions:
        errors.append("Adapter has no actions defined")
        spec_valid = False
        actions = {}

    resolved_action = action_name
    if resolved_action == "auto":
        resolved_action = hf.select_default_read_action(adapter) or ""
        if not resolved_action:
            errors.append(f"No default read action found for '{site_name}'")

    action_spec = actions.get(resolved_action) if resolved_action else None
    if not isinstance(action_spec, dict):
        avail = sorted(actions.keys())
        errors.append(f"Unknown action '{action_name}' for '{site_name}' (available: {', '.join(avail) or 'none'})")
        action_spec = {}

    side_effect = str(action_spec.get("side_effect") or "read").lower()
    tier = str(action_spec.get("tier") or "http").lower()
    if side_effect != "read" and not confirm_write:
        warnings.append(f"Action '{resolved_action}' has side_effect='{side_effect}' and requires --confirm-write to execute")

    coerced_args: dict[str, Any] = dict(action_args or {})
    if action_spec and action_spec.get("args") and action_args:
        try:
            coerced_args = site_compiler.coerce_args(action_spec, action_args)
        except ValueError as exc:
            errors.append(str(exc))

    planned_request: dict[str, Any] | None = None
    if action_spec and not errors:
        try:
            method, resolved_url, headers, body, merged = hf._build_request_url_and_payload(action_spec, coerced_args)
            u_info, u_err, u_warn = _validate_target_url(resolved_url, allow_sensitive=True)
            errors.extend(u_err)
            warnings.extend(u_warn)
            if "{{" in resolved_url or "}}" in resolved_url:
                errors.append(f"Resolved URL still contains unresolved template placeholder: {resolved_url}")
            planned_request = {
                "method": method,
                "url": resolved_url,
                "domain": u_info.get("domain") or adapter.get("domain"),
                "headers": headers,
                "has_body": body is not None,
                "auth_kind": str(((action_spec.get("request") or {}).get("auth") or {}).get("kind") or "public"),
                "resolved_args": merged,
            }
        except ValueError as exc:
            errors.append(str(exc))

    needs_bridge = tier in ("mv3_fetch", "page_fetch", "dom_macro")
    if bridge_check_fn is not None:
        bridge = bridge_check_fn()
    elif os.environ.get("FMU_HOME") or os.environ.get("FMU_SITES_DIR"):
        bridge = {"daemon_running": False, "bridge_connected": False, "chrome_ready": False, "runtime_version": ""}
    else:
        bridge = check_bridge_readiness()

    if needs_bridge and not bridge.get("chrome_ready"):
        warnings.append(f"Action tier '{tier}' requires a connected Chrome MV3 bridge")

    return {
        "ok": len(errors) == 0,
        "dry_run": True,
        "mode": "call",
        "tabs_opened": 0,
        "network_hits": 0,
        "site": str(adapter.get("site") or site_name),
        "domain": str(adapter.get("domain") or ""),
        "action": resolved_action or action_name,
        "tier": tier,
        "side_effect": side_effect,
        "requires_confirm_write": side_effect != "read" and not confirm_write,
        "spec_valid": spec_valid,
        "secret_audit": {"ok": len(secret_violations) == 0, "violations": secret_violations},
        "vet": vet_res.to_dict(),
        "request": planned_request,
        "readiness": {
            **bridge,
            "needs_bridge": needs_bridge,
            "ready": (not needs_bridge) or bool(bridge.get("chrome_ready")),
        },
        "errors": errors,
        "warnings": warnings,
    }
