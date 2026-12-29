# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[3.6] Pure-data adapter security vetting engine & `bareCall` credential isolation.

Treats community/registry/agent-installed adapters as untrusted input:
- Strict schema validation (rejects unknown fields and executable code keys).
- Registrable-domain (PSL-aware) pinning so an adapter for `github.com` can
  never send user Chrome cookies to an unrelated domain.
- Regex safety & size caps (rejects nested-quantifier ReDoS patterns).
- Secret/PII & unsafe sign-in field screening.
- `requires_bare_call()` isolates unreviewed or agent-pulled non-GET / credentialed
  operations from Chrome session cookies until explicitly reviewed.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urlparse

from fmu import headlessify as hf

_MULTI_LABEL_TLDS = frozenset({
    "co.uk", "org.uk", "gov.uk", "ac.uk", "com.au", "net.au", "org.au",
    "co.jp", "ne.jp", "or.jp", "ac.jp", "com.cn", "net.cn", "org.cn",
    "gov.cn", "edu.cn", "co.kr", "or.kr", "co.nz", "com.sg", "com.hk",
    "com.tw", "org.tw", "com.br", "com.mx", "co.in", "co.za", "com.tr",
})

_ALLOWED_ADAPTER_KEYS = frozenset({
    "schema_version", "site", "slug", "name", "description", "domain",
    "allowed_domains", "shareable", "rate_limit_ms", "auto_learned",
    "updated_at", "created_at", "version", "source", "reviewed",
    "untrusted", "tags", "actions", "helper", "notes",
})

_ALLOWED_ACTION_KEYS = frozenset({
    "description", "side_effect", "tier", "args", "request", "extract",
    "contract", "pagination", "fallback", "verified", "verified_at",
    "confirmed_by_use", "auto_learned", "compiled", "samples", "bench",
    "steps", "trigger", "response", "macro", "tap", "webmcp", "helper",
    "reviewed", "untrusted", "rate_limit_ms",
})

_ALLOWED_REQUEST_KEYS = frozenset({
    "method", "url", "headers", "query", "body", "auth", "signer",
    "credentials", "timeout_ms", "format",
})

_FORBIDDEN_CODE_KEYS = frozenset({
    "eval", "exec", "js", "script", "code", "function", "cmd", "command",
    "shell", "subprocess", "import", "module_code",
})

_UNSAFE_LOGIN_PATTERNS = re.compile(
    r"(?:/(?:login|signin|sign-in|oauth|authorize|sso|2fa|mfa|otp|password|reset-password|checkout|payment)\b)",
    re.I,
)

# Detect nested quantifiers such as `(a+)+`, `(.*)*`, `([a-z]+){2,}` that trigger exponential backtracking.
_REDOS_NESTED_QUANTIFIER = re.compile(r"\([^()]*[+*][^()]*\)\s*(?:[+*]|\{\d+,)")
_MAX_REGEX_LEN = 256
_MAX_REGEX_COUNT = 32
_MAX_ACTIONS = 100


@dataclass(frozen=True)
class VetResult:
    ok: bool
    violations: tuple[str, ...]
    bare_call_required: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "violations": list(self.violations),
            "bare_call_required": self.bare_call_required,
        }


def registrable_domain(host: str) -> str:
    """Return the eTLD+1 registrable site for `host` (PSL multi-label TLD aware)."""
    clean = hf.normalize_domain(host)
    if not clean:
        return ""
    parts = [p for p in clean.split(".") if p]
    if len(parts) <= 2:
        return clean
    tail2 = ".".join(parts[-2:])
    if tail2 in _MULTI_LABEL_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return tail2


def _url_template_host(raw_url: str) -> str:
    """Extract hostname from a URL template, normalizing template holes safely."""
    sanitized = re.sub(r"\{\{?[^}]+\}\}?", "placeholder", raw_url.strip())
    parsed = urlparse(sanitized)
    if parsed.scheme not in ("http", "https"):
        return ""
    return hf.normalize_domain(parsed.hostname)


def _check_regex_safety(value: str, path: str, violations: list[str], counter: list[int]) -> None:
    counter[0] += 1
    if counter[0] > _MAX_REGEX_COUNT:
        violations.append(f"{path}: exceeds max regex count ({_MAX_REGEX_COUNT})")
        return
    if len(value) > _MAX_REGEX_LEN:
        violations.append(f"{path}: regex exceeds max length ({_MAX_REGEX_LEN})")
        return
    if _REDOS_NESTED_QUANTIFIER.search(value):
        violations.append(f"{path}: nested quantifier ReDoS pattern rejected")
        return
    try:
        re.compile(value)
    except re.error as exc:
        violations.append(f"{path}: invalid regex ({exc})")


def requires_bare_call(adapter: dict[str, Any], action: dict[str, Any]) -> bool:
    """Return True when this action must run cookieless (`bareCall`) with zero user credentials.

    Untrusted / community / agent-pulled adapters that have not been explicitly
    marked `reviewed: true` are never granted Chrome cookies for non-GET/write
    actions or cross-tier credential forwarding.
    """
    is_reviewed = bool(adapter.get("reviewed") or action.get("reviewed"))
    is_untrusted = bool(
        adapter.get("untrusted")
        or action.get("untrusted")
        or adapter.get("source") in ("community", "registry", "agent_pulled")
    )
    if not is_untrusted or is_reviewed:
        return False
    req = action.get("request") if isinstance(action.get("request"), dict) else {}
    method = str(req.get("method") or "GET").upper()
    side_effect = str(action.get("side_effect") or "read").lower()
    if method != "GET" or side_effect != "read":
        return True
    tier = str(action.get("tier") or "http").lower()
    auth_kind = str((req.get("auth") or {}).get("kind") or "public").lower()
    return tier in ("mv3_fetch", "page_fetch") or auth_kind != "public"


def vet_adapter(
    adapter: dict[str, Any],
    *,
    strict_pure_data: bool = True,
    allow_sensitive_host: bool = False,
) -> VetResult:
    """Statically vet an adapter at import, install, publish, or load boundaries."""
    if not isinstance(adapter, dict):
        return VetResult(False, ("adapter must be a mapping",), True)

    violations: list[str] = []
    regex_counter = [0]

    clean_keys = {k for k in adapter if not str(k).startswith("_")}
    unknown_top = sorted(clean_keys - _ALLOWED_ADAPTER_KEYS)
    if strict_pure_data and unknown_top:
        violations.append(f"unknown top-level fields: {', '.join(unknown_top)}")

    domain = hf.normalize_domain(adapter.get("domain"))
    if not domain:
        violations.append("missing or invalid adapter domain")
    reg_domain = registrable_domain(domain)
    allowed_regs = {reg_domain} if reg_domain else set()
    for extra in adapter.get("allowed_domains") or ():
        if isinstance(extra, str):
            r = registrable_domain(extra)
            if r:
                allowed_regs.add(r)

    if domain and not allow_sensitive_host and hf.is_sensitive_host(domain, "/"):
        violations.append(f"sensitive domain rejected: {domain}")

    actions = adapter.get("actions")
    if not isinstance(actions, dict) or not actions:
        violations.append("adapter must define a non-empty actions mapping")
        actions = {}
    elif len(actions) > _MAX_ACTIONS:
        violations.append(f"too many actions ({len(actions)} > {_MAX_ACTIONS})")

    # Walk for forbidden executable keys and unsafe regexes
    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                kl = str(k).lower()
                if strict_pure_data and kl in _FORBIDDEN_CODE_KEYS and path != "root":
                    violations.append(f"{path}.{k}: executable code key forbidden in pure-data adapter")
                if kl in ("regex", "pattern", "match_regex") and isinstance(v, str):
                    _check_regex_safety(v, f"{path}.{k}", violations, regex_counter)
                _walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(adapter, "root")

    any_bare = False
    for act_name, spec in actions.items():
        if not isinstance(spec, dict):
            violations.append(f"actions.{act_name}: must be an object")
            continue
        unknown_act = sorted(set(spec) - _ALLOWED_ACTION_KEYS)
        if strict_pure_data and unknown_act:
            violations.append(f"actions.{act_name}: unknown fields: {', '.join(unknown_act)}")
        if requires_bare_call(adapter, spec):
            any_bare = True

        req = spec.get("request")
        if isinstance(req, dict):
            unknown_req = sorted(set(req) - _ALLOWED_REQUEST_KEYS)
            if strict_pure_data and unknown_req:
                violations.append(f"actions.{act_name}.request: unknown fields: {', '.join(unknown_req)}")
            raw_url = str(req.get("url") or "").strip()
            if raw_url:
                host = _url_template_host(raw_url)
                if not host:
                    violations.append(f"actions.{act_name}.request.url: must be http(s) URL")
                elif allowed_regs and registrable_domain(host) not in allowed_regs:
                    violations.append(
                        f"actions.{act_name}.request.url: cross-domain target '{host}' escapes '{reg_domain}'"
                    )
                if not allow_sensitive_host and _UNSAFE_LOGIN_PATTERNS.search(urlparse(raw_url).path):
                    violations.append(f"actions.{act_name}.request.url: auth/payment endpoint forbidden")

            # Ban hardcoded Cookie / Authorization headers in shared adapters
            hdrs = req.get("headers")
            if isinstance(hdrs, dict):
                for hk in hdrs:
                    if str(hk).lower() in ("cookie", "authorization", "proxy-authorization", "x-api-key"):
                        violations.append(f"actions.{act_name}.request.headers: forbidden credential header '{hk}'")

        # Also validate derived pre-step URLs against the same domain boundary
        for idx, step in enumerate(spec.get("steps") or ()):
            if isinstance(step, dict) and isinstance(step.get("request"), dict):
                s_url = str(step["request"].get("url") or "").strip()
                if s_url:
                    s_host = _url_template_host(s_url)
                    if not s_host or (allowed_regs and registrable_domain(s_host) not in allowed_regs):
                        violations.append(
                            f"actions.{act_name}.steps[{idx}]: cross-domain target '{s_host}' escapes '{reg_domain}'"
                        )

    # Secret / PII audit
    secret_findings = hf.audit_adapter_for_secrets(adapter)
    if secret_findings:
        violations.extend(f"secret audit: {item}" for item in secret_findings[:5])

    return VetResult(ok=not violations, violations=tuple(violations), bare_call_required=any_bare)
