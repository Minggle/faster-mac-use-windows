# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Deterministic privacy scrubber for HAR archives and captured network traces.

Scrubs sensitive headers, cookies, query params, and JSON/form/text bodies at the
capture boundary while preserving structural metadata (`auth_scheme`, `cookie_names`,
`csrf_bindings`, endpoint schemas, and response JSON shapes) needed to re-engineer
typed Site2CLI adapters completely offline.
"""

from __future__ import annotations

import base64
import copy
from datetime import datetime, timezone
import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fmu import headlessify as hf

SCRUBBER_VERSION = "fmu.site_privacy/v1"

_SAFE_HEADER_ALLOWLIST = frozenset(
    {
        "accept",
        "accept-charset",
        "accept-encoding",
        "accept-language",
        "access-control-allow-credentials",
        "access-control-allow-headers",
        "access-control-allow-methods",
        "access-control-allow-origin",
        "access-control-expose-headers",
        "access-control-max-age",
        "access-control-request-headers",
        "access-control-request-method",
        "age",
        "cache-control",
        "connection",
        "content-disposition",
        "content-encoding",
        "content-language",
        "content-length",
        "content-security-policy",
        "content-type",
        "date",
        "etag",
        "expires",
        "host",
        "if-match",
        "if-modified-since",
        "if-none-match",
        "last-modified",
        "origin",
        "pragma",
        "priority",
        "range",
        "referer",
        "referrer-policy",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "sec-ch-ua-platform",
        "sec-fetch-dest",
        "sec-fetch-mode",
        "sec-fetch-site",
        "sec-fetch-user",
        "server",
        "strict-transport-security",
        "te",
        "upgrade-insecure-requests",
        "user-agent",
        "vary",
        "x-content-type-options",
        "x-frame-options",
        "x-powered-by",
        "x-requested-with",
        "x-xss-protection",
    }
)

_SENSITIVE_HEADER_NAMES = frozenset(
    hf._SECRET_HEADER_NAMES
    | {
        "xsrf-token",
        "x-refresh-token",
        "x-secret",
        "x-secret-key",
        "x-token",
        "x-user-token",
        "x-amz-security-token",
        "x-goog-api-key",
        "private-token",
        "access-token",
        "session-token",
    }
)

_SENSITIVE_HEADER_RE = re.compile(
    r"(?:^|[-_])(?:auth|authorization|token|secret|apikey|api[-_]?key|cookie|session|"
    r"csrf|xsrf|password|passwd|passcode|credential|private[-_]?key)(?:$|[-_])",
    re.I,
)

_PAGINATION_TOKEN_KEYS = frozenset(
    {
        "pagetoken",
        "page_token",
        "nextpagetoken",
        "next_page_token",
        "prevpagetoken",
        "prev_page_token",
        "continuationtoken",
        "continuation_token",
        "scrolltoken",
        "scroll_token",
        "cursortoken",
        "cursor_token",
    }
)

_SENSITIVE_BODY_KEY_RE = re.compile(
    r"^(?:password|passwd|passcode|pwd|pin|otp|totp|mfa(?:_?code)?|sms_?code|"
    r"verification_?code|verify_?code|auth_?code|one_?time_?password|"
    r"(?:client_?|app_?|api_?)?secret(?:_?key)?|api_?key|apikey|"
    r"(?:access_?|refresh_?|id_?|auth_?|session_?|bearer_?|csrf_?|xsrf_?|user_?)?token|"
    r"csrf|xsrf|cookies?|raw_?cookie|session_?id|sid|authorization|"
    r"private_?key|credit_?card|card_?number|cvv|cvc|ssn)$",
    re.I,
)

_SENSITIVE_QUERY_EXTRA = frozenset(
    {
        "otp",
        "totp",
        "mfa",
        "pin",
        "verification_code",
        "verify_code",
        "auth_code",
        "client_secret",
        "private_key",
        "refresh_token",
        "access_token",
        "id_token",
    }
)

_INLINE_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_tok", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("slack_tok", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("bearer", re.compile(r"\b(Bearer|Basic|Token)\s+(?!\{\{|hidden_)([A-Za-z0-9._~+/=-]{12,})")),
    ("kv_secret", re.compile(r"(?i)\b(password|passwd|passcode|otp|totp|api_?key|access_?token|refresh_?token|client_?secret|secret)=([^\s&;\"']{4,})")),
)

_BINARY_MIME_PREFIXES = ("image/", "video/", "audio/", "font/")
_BINARY_MIME_EXACT = frozenset({"application/octet-stream", "application/pdf", "application/zip", "application/wasm"})


def _is_standin_or_template(val: str) -> bool:
    s = val.strip()
    return not s or bool(hf._STANDIN_RE.fullmatch(s) or hf._TEMPLATE_VAR_RE.fullmatch(s))


def _is_sensitive_header_name(name: str) -> bool:
    nl = name.strip().lower()
    if not nl or nl in _SAFE_HEADER_ALLOWLIST:
        return False
    if nl in _SENSITIVE_HEADER_NAMES:
        return True
    return bool(_SENSITIVE_HEADER_RE.search(nl))


def _is_sensitive_body_key(key: str) -> bool:
    kl = key.strip().lower()
    if not kl or kl in _PAGINATION_TOKEN_KEYS:
        return False
    if _SENSITIVE_BODY_KEY_RE.fullmatch(kl):
        return True
    return any(tok in kl for tok in ("password", "passwd", "passcode", "secret", "apikey", "api_key", "private_key", "csrf", "xsrf"))


def _is_sensitive_query_param(key: str) -> bool:
    kl = key.strip().lower()
    if not kl or kl in _PAGINATION_TOKEN_KEYS:
        return False
    return kl in _SENSITIVE_QUERY_EXTRA or hf._is_sensitive_query_key(kl)


def _summarize_json_shape(payload: Any, depth: int = 0) -> Any:
    """Compact structural shape summary (types + keys only, zero literal data)."""
    if depth >= 3:
        return type(payload).__name__
    if isinstance(payload, dict):
        return {str(k): _summarize_json_shape(v, depth + 1) for k, v in list(payload.items())[:24]}
    if isinstance(payload, list):
        return [_summarize_json_shape(payload[0], depth + 1)] if payload else []
    if payload is None:
        return "null"
    return type(payload).__name__


def _parse_set_cookie_header(value: str) -> tuple[str, str, list[str]]:
    """Split `name=value; Attr1; Attr2=v` into (name, val, attrs)."""
    parts = [p.strip() for p in value.split(";") if p.strip()]
    if not parts or "=" not in parts[0]:
        return "", value.strip(), parts[1:]
    name, val = parts[0].split("=", 1)
    return name.strip(), val.strip(), parts[1:]


class PrivacyScrubber:
    """Deterministic per-archive privacy scrubber.

    Maps identical plaintext secrets to identical `hidden_<kind>_<10hex>` stand-ins
    so cross-request token propagation and cookie-to-header CSRF bindings survive
    scrubbing cleanly for offline Site2CLI compilation while leaking zero plaintext.
    """

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._counter = 0
        self.stats: dict[str, int] = {
            "entries": 0,
            "headers_scrubbed": 0,
            "cookies_scrubbed": 0,
            "query_params_scrubbed": 0,
            "body_fields_scrubbed": 0,
            "total_scrubbed": 0,
        }

    def standin(self, raw_value: str, *, kind: str = "val") -> str:
        raw = str(raw_value or "")
        if _is_standin_or_template(raw):
            return raw
        existing = self._map.get(raw)
        if existing is not None:
            return existing
        self._counter += 1
        safe_kind = re.sub(r"[^a-z0-9]+", "_", kind.lower()).strip("_") or "val"
        token = f"hidden_{safe_kind}_{self._counter:010x}"
        self._map[raw] = token
        return token

    def _scrub_inline_string(self, text: str, *, record: list[str] | None = None, location: str = "text") -> str:
        if not text or _is_standin_or_template(text):
            return text
        out = text
        changed = False
        for kind, pat in _INLINE_SECRET_PATTERNS:
            if kind == "bearer":
                def _repl_bearer(m: re.Match[str]) -> str:
                    nonlocal changed
                    changed = True
                    scheme, tok = m.group(1), m.group(2)
                    return f"{scheme} {self.standin(tok, kind=scheme.lower())}"
                out = pat.sub(_repl_bearer, out)
            elif kind == "kv_secret":
                def _repl_kv(m: re.Match[str]) -> str:
                    nonlocal changed
                    key_name, val = m.group(1), m.group(2)
                    if _is_standin_or_template(val):
                        return m.group(0)
                    changed = True
                    return f"{key_name}={self.standin(val, kind=key_name.lower())}"
                out = pat.sub(_repl_kv, out)
            else:
                def _repl_pat(m: re.Match[str], _k: str = kind) -> str:
                    nonlocal changed
                    val = m.group(0)
                    if _is_standin_or_template(val):
                        return val
                    changed = True
                    return self.standin(val, kind=_k)
                out = pat.sub(_repl_pat, out)
        # Scrub non-example emails & local user paths
        def _repl_email(m: re.Match[str]) -> str:
            nonlocal changed
            addr = m.group(0)
            if addr.lower().endswith(("@example.com", "@example.test")):
                return addr
            changed = True
            return self.standin(addr, kind="email")
        out = hf._EMAIL_RE.sub(_repl_email, out)
        if hf._LOCAL_PATH_RE.search(out):
            changed = True
            out = hf._LOCAL_PATH_RE.sub("/<user>/", out)
        if hf._is_luhn_payment_card(out):
            changed = True
            out = self.standin(out, kind="card")
        if changed:
            self.stats["total_scrubbed"] += 1
            if record is not None:
                record.append(location)
        return out

    def scrub_url(self, url: str, *, record: list[str] | None = None) -> tuple[str, list[dict[str, str]]]:
        parsed = urlparse(str(url or ""))
        if not parsed.scheme:
            return str(url or ""), []
        netloc = parsed.netloc
        if parsed.username is not None or parsed.password is not None:
            host = parsed.hostname or ""
            port = f":{parsed.port}" if parsed.port else ""
            netloc = f"{host}{port}"
            self.stats["total_scrubbed"] += 1
            if record is not None:
                record.append("url.userinfo")
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        clean_pairs: list[tuple[str, str]] = []
        query_list: list[dict[str, str]] = []
        for qk, qv in pairs:
            if _is_sensitive_query_param(qk) or hf._is_opaque_blob_value(qv):
                new_v = self.standin(qv, kind="val") if qv else qv
                if new_v != qv:
                    self.stats["query_params_scrubbed"] += 1
                    self.stats["total_scrubbed"] += 1
                    if record is not None:
                        record.append(f"query.{qk}")
                clean_pairs.append((qk, new_v))
                query_list.append({"name": qk, "value": new_v})
            else:
                new_v = self._scrub_inline_string(qv, record=record, location=f"query.{qk}")
                if new_v != qv:
                    self.stats["query_params_scrubbed"] += 1
                clean_pairs.append((qk, new_v))
                query_list.append({"name": qk, "value": new_v})
        clean_url = urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, urlencode(clean_pairs, doseq=True), ""))
        return clean_url, query_list

    def _scrub_json_obj(self, obj: Any, *, record: list[str], prefix: str = "body", force_scrub: bool = False) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                ks = str(k)
                sub = f"{prefix}.{ks}"
                sensitive_key = force_scrub or _is_sensitive_body_key(ks)
                if sensitive_key and v is not None and not isinstance(v, (dict, list)):
                    raw_s = str(v)
                    if not _is_standin_or_template(raw_s):
                        out[ks] = self.standin(raw_s, kind="val")
                        self.stats["body_fields_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        record.append(sub)
                    else:
                        out[ks] = v
                elif sensitive_key and isinstance(v, (dict, list)):
                    out[ks] = self._scrub_json_obj(v, record=record, prefix=sub, force_scrub=True)
                else:
                    out[ks] = self._scrub_json_obj(v, record=record, prefix=sub, force_scrub=False)
            return out
        if isinstance(obj, list):
            return [self._scrub_json_obj(item, record=record, prefix=f"{prefix}[]", force_scrub=force_scrub) for item in obj]
        if isinstance(obj, str):
            if force_scrub:
                if _is_standin_or_template(obj):
                    return obj
                self.stats["body_fields_scrubbed"] += 1
                self.stats["total_scrubbed"] += 1
                record.append(prefix)
                return self.standin(obj, kind="val")
            before = obj
            after = self._scrub_inline_string(obj, record=record, location=prefix)
            if after != before:
                self.stats["body_fields_scrubbed"] += 1
            return after
        if force_scrub and obj is not None:
            self.stats["body_fields_scrubbed"] += 1
            self.stats["total_scrubbed"] += 1
            record.append(prefix)
            return self.standin(str(obj), kind="val")
        return obj

    def scrub_body(
        self,
        text: str | None,
        mime_type: str = "",
        *,
        record: list[str] | None = None,
        prefix: str = "body",
    ) -> tuple[str | None, Any]:
        """Scrub a JSON, form-urlencoded, or text body. Returns (scrubbed_text, parsed_json_or_None)."""
        rec = record if record is not None else []
        if text is None or text == "":
            return text, None
        mime_low = str(mime_type or "").lower()
        stripped = text.strip()
        if "json" in mime_low or stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if parsed is not None:
                scrubbed_obj = self._scrub_json_obj(parsed, record=rec, prefix=prefix)
                return json.dumps(scrubbed_obj, ensure_ascii=False), scrubbed_obj
        if "application/x-www-form-urlencoded" in mime_low:
            pairs = parse_qsl(text, keep_blank_values=True)
            out_pairs: list[tuple[str, str]] = []
            for fk, fv in pairs:
                if _is_sensitive_body_key(fk) or _is_sensitive_query_param(fk):
                    nv = self.standin(fv, kind="val") if fv else fv
                    if nv != fv:
                        self.stats["body_fields_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        rec.append(f"{prefix}.{fk}")
                    out_pairs.append((fk, nv))
                else:
                    nv = self._scrub_inline_string(fv, record=rec, location=f"{prefix}.{fk}")
                    if nv != fv:
                        self.stats["body_fields_scrubbed"] += 1
                    out_pairs.append((fk, nv))
            return urlencode(out_pairs, doseq=True), None
        return self._scrub_inline_string(text, record=rec, location=prefix), None

    def _scrub_cookie_array(self, cookies: list[dict[str, Any]], *, record: list[str], prefix: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in cookies:
            if not isinstance(item, dict):
                continue
            cleaned = copy.deepcopy(item)
            cname = str(cleaned.get("name") or "")
            cval = str(cleaned.get("value") or "")
            if cval and not _is_standin_or_template(cval):
                cleaned["value"] = self.standin(cval, kind="val")
                self.stats["cookies_scrubbed"] += 1
                self.stats["total_scrubbed"] += 1
                record.append(f"{prefix}.{cname or 'cookie'}")
            out.append(cleaned)
        return out

    def scrub_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        """Scrub a single HAR 1.2 entry and attach structural `_fmu` metadata."""
        if not isinstance(entry, dict) or not isinstance(entry.get("request"), dict) or not isinstance(entry.get("response"), dict):
            raise ValueError("HAR entry must contain request and response objects")

        out = copy.deepcopy(entry)
        req = out["request"]
        resp = out["response"]
        rec: list[str] = []

        # 1. URL & queryString
        clean_url, clean_qs = self.scrub_url(str(req.get("url") or ""), record=rec)
        req["url"] = clean_url
        if "queryString" in req or clean_qs:
            req["queryString"] = clean_qs

        # 2. Request headers: capture raw cookies first so CSRF cookie-to-header bindings survive
        raw_req_headers = req.get("headers") or []
        raw_cookie_map: dict[str, str] = {}
        for h in raw_req_headers:
            if isinstance(h, dict) and str(h.get("name") or "").lower() == "cookie":
                raw_cookie_map.update(hf._parse_cookie_header(str(h.get("value") or "")))
        for c in req.get("cookies") or []:
            if isinstance(c, dict) and c.get("name"):
                raw_cookie_map.setdefault(str(c["name"]), str(c.get("value") or ""))

        auth_scheme = "none"
        csrf_bindings: list[dict[str, str]] = []
        requires_page_signer = False
        new_req_headers: list[dict[str, Any]] = []

        for h in raw_req_headers:
            if not isinstance(h, dict):
                continue
            hname = str(h.get("name") or "")
            hval = str(h.get("value") or "")
            hl = hname.lower()
            if hl in hf._PAGE_SIGNER_HEADERS:
                requires_page_signer = True
            if hl == "cookie":
                pairs: list[str] = []
                for ck, cv in hf._parse_cookie_header(hval).items():
                    sv = self.standin(cv, kind="val")
                    if sv != cv:
                        self.stats["cookies_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        rec.append(f"cookie.{ck}")
                    pairs.append(f"{ck}={sv}")
                if pairs and auth_scheme == "none":
                    auth_scheme = "cookie"
                new_req_headers.append({"name": hname, "value": "; ".join(pairs)})
            elif hl in ("authorization", "proxy-authorization"):
                stripped = hval.strip()
                if " " in stripped:
                    scheme, tok = stripped.split(" ", 1)
                    sv = self.standin(tok.strip(), kind=scheme.lower())
                    if sv != tok.strip():
                        self.stats["headers_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        rec.append(f"header.{hl}")
                    new_req_headers.append({"name": hname, "value": f"{scheme} {sv}"})
                    if hl == "authorization":
                        auth_scheme = scheme
                else:
                    sv = self.standin(stripped, kind="auth")
                    if sv != stripped:
                        self.stats["headers_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        rec.append(f"header.{hl}")
                    new_req_headers.append({"name": hname, "value": sv})
                    if hl == "authorization" and auth_scheme == "none":
                        auth_scheme = "token"
            elif _is_sensitive_header_name(hname):
                matched_cookie = next((ck for ck, cv in raw_cookie_map.items() if len(cv) >= 6 and cv == hval), None)
                if matched_cookie:
                    csrf_bindings.append({"header": hl, "cookie": matched_cookie})
                sv = self.standin(hval, kind="val")
                if sv != hval:
                    self.stats["headers_scrubbed"] += 1
                    self.stats["total_scrubbed"] += 1
                    rec.append(f"header.{hl}")
                new_req_headers.append({"name": hname, "value": sv})
                if hl in ("x-api-key", "api-key", "apikey", "x-goog-api-key") and auth_scheme in ("none", "cookie"):
                    auth_scheme = "api_key"
            else:
                sv = self._scrub_inline_string(hval, record=rec, location=f"header.{hl}")
                if sv != hval:
                    self.stats["headers_scrubbed"] += 1
                new_req_headers.append({"name": hname, "value": sv})

        req["headers"] = new_req_headers
        if isinstance(req.get("cookies"), list):
            req["cookies"] = self._scrub_cookie_array(req["cookies"], record=rec, prefix="request.cookie")

        if csrf_bindings:
            auth_scheme = "cookie_to_header"
        if requires_page_signer:
            auth_scheme = "page_signer"

        # 3. Request postData
        req_body_keys: list[str] = []
        post_data = req.get("postData")
        if isinstance(post_data, dict):
            pmime = str(post_data.get("mimeType") or "")
            if isinstance(post_data.get("text"), str):
                clean_text, parsed_req_json = self.scrub_body(post_data["text"], pmime, record=rec, prefix="request.body")
                post_data["text"] = clean_text
                if isinstance(parsed_req_json, dict):
                    req_body_keys = sorted(str(k) for k in parsed_req_json.keys())[:32]
            if isinstance(post_data.get("params"), list):
                new_params: list[dict[str, Any]] = []
                for param in post_data["params"]:
                    if not isinstance(param, dict):
                        continue
                    pname = str(param.get("name") or "")
                    pval = str(param.get("value") or "")
                    if _is_sensitive_body_key(pname) or _is_sensitive_query_param(pname):
                        nv = self.standin(pval, kind="val") if pval else pval
                        if nv != pval:
                            self.stats["body_fields_scrubbed"] += 1
                            self.stats["total_scrubbed"] += 1
                            rec.append(f"request.param.{pname}")
                        new_params.append({**param, "value": nv})
                    else:
                        nv = self._scrub_inline_string(pval, record=rec, location=f"request.param.{pname}")
                        if nv != pval:
                            self.stats["body_fields_scrubbed"] += 1
                        new_params.append({**param, "value": nv})
                post_data["params"] = new_params
                if not req_body_keys:
                    req_body_keys = sorted({str(p.get("name") or "") for p in new_params if p.get("name")})[:32]

        # 4. Response headers & Set-Cookie
        set_cookie_names: list[str] = []
        new_resp_headers: list[dict[str, Any]] = []
        for h in resp.get("headers") or []:
            if not isinstance(h, dict):
                continue
            hname = str(h.get("name") or "")
            hval = str(h.get("value") or "")
            hl = hname.lower()
            if hl == "set-cookie":
                cname, cval, attrs = _parse_set_cookie_header(hval)
                if cname:
                    set_cookie_names.append(cname)
                    sv = self.standin(cval, kind="val") if cval else cval
                    if sv != cval:
                        self.stats["cookies_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        rec.append(f"set-cookie.{cname}")
                    rebuilt = "; ".join([f"{cname}={sv}", *attrs]) if attrs else f"{cname}={sv}"
                    new_resp_headers.append({"name": hname, "value": rebuilt})
                else:
                    sv = self.standin(hval, kind="cookie")
                    if sv != hval:
                        self.stats["cookies_scrubbed"] += 1
                        self.stats["total_scrubbed"] += 1
                        rec.append("set-cookie")
                    new_resp_headers.append({"name": hname, "value": sv})
            elif _is_sensitive_header_name(hname):
                sv = self.standin(hval, kind="val")
                if sv != hval:
                    self.stats["headers_scrubbed"] += 1
                    self.stats["total_scrubbed"] += 1
                    rec.append(f"response.header.{hl}")
                new_resp_headers.append({"name": hname, "value": sv})
            else:
                sv = self._scrub_inline_string(hval, record=rec, location=f"response.header.{hl}")
                if sv != hval:
                    self.stats["headers_scrubbed"] += 1
                new_resp_headers.append({"name": hname, "value": sv})
        resp["headers"] = new_resp_headers
        if isinstance(resp.get("cookies"), list):
            resp["cookies"] = self._scrub_cookie_array(resp["cookies"], record=rec, prefix="response.cookie")

        # 5. Response content
        resp_shape: Any = None
        content = resp.get("content")
        if isinstance(content, dict):
            cmime = str(content.get("mimeType") or "")
            cmime_low = cmime.lower().split(";", 1)[0].strip()
            is_binary = cmime_low.startswith(_BINARY_MIME_PREFIXES) or cmime_low in _BINARY_MIME_EXACT
            raw_text = content.get("text")
            if is_binary:
                content.pop("text", None)
                content.pop("encoding", None)
            elif isinstance(raw_text, str):
                if content.get("encoding") == "base64":
                    try:
                        decoded = base64.b64decode("".join(raw_text.split()), validate=True).decode("utf-8", errors="replace")
                    except ValueError:
                        decoded = raw_text
                    content.pop("encoding", None)
                    raw_text = decoded
                clean_resp_text, parsed_resp_json = self.scrub_body(raw_text, cmime, record=rec, prefix="response.body")
                content["text"] = clean_resp_text
                if parsed_resp_json is not None:
                    resp_shape = _summarize_json_shape(parsed_resp_json)

        parsed_clean = urlparse(clean_url)
        host = hf.normalize_domain(parsed_clean.hostname)
        out["_fmu"] = {
            "auth_scheme": auth_scheme,
            "cookie_names": sorted(raw_cookie_map.keys()),
            "set_cookie_names": sorted(set(set_cookie_names)),
            "csrf_bindings": csrf_bindings,
            "endpoint": {
                "method": str(req.get("method") or "GET").upper(),
                "host": host,
                "path": parsed_clean.path or "/",
                "query_keys": sorted({q["name"] for q in clean_qs}),
                "request_body_keys": req_body_keys,
                "response_shape": resp_shape,
            },
            "scrubbed_fields": sorted(set(rec)),
        }
        self.stats["entries"] += 1
        return out

    def scrub_har(self, har: dict[str, Any], *, drop_noise: bool = False) -> dict[str, Any]:
        """Scrub a full HAR 1.2 archive dict and record archive-level `_fmu` metadata."""
        if not isinstance(har, dict) or not isinstance(har.get("log"), dict) or not isinstance(har["log"].get("entries"), list):
            raise ValueError("HAR requires log.entries list")
        out = copy.deepcopy(har)
        raw_entries = out["log"]["entries"]
        cleaned_entries: list[dict[str, Any]] = []
        domains: set[str] = set()
        for entry in raw_entries:
            if drop_noise:
                req = entry.get("request") or {}
                resp = entry.get("response") or {}
                mime = str((resp.get("content") or {}).get("mimeType") or "")
                if hf.is_noise_request(str(req.get("url") or ""), method=str(req.get("method") or "GET"), mime_type=mime):
                    continue
            cleaned = self.scrub_entry(entry)
            dom = str(((cleaned.get("_fmu") or {}).get("endpoint") or {}).get("host") or "")
            if dom:
                domains.add(dom)
            cleaned_entries.append(cleaned)
        out["log"]["entries"] = cleaned_entries
        existing_meta = out["log"].get("_fmu") if isinstance(out["log"].get("_fmu"), dict) else {}
        out["log"]["_fmu"] = {
            **existing_meta,
            "schema_version": 1,
            "scrubbed": True,
            "scrubber": SCRUBBER_VERSION,
            "domains": sorted(domains),
            "stats": dict(self.stats),
        }
        return out


def scrub_har(har: dict[str, Any], *, drop_noise: bool = False) -> dict[str, Any]:
    """Deterministically scrub a HAR 1.2 archive."""
    return PrivacyScrubber().scrub_har(har, drop_noise=drop_noise)


def scrub_event(event: dict[str, Any]) -> dict[str, Any]:
    """Deterministically scrub a single FMU network capture event dict."""
    har = events_to_har([event], scrub=True, drop_noise=False)
    entries = har["log"]["entries"]
    if not entries:
        raise ValueError("Event produced no HAR entry")
    entry = entries[0]
    req = entry["request"]
    resp = entry["response"]
    headers = {str(h["name"]): str(h["value"]) for h in req.get("headers") or [] if "name" in h}
    resp_headers = {str(h["name"]): str(h["value"]) for h in resp.get("headers") or [] if "name" in h}
    post_text = (req.get("postData") or {}).get("text")
    resp_text = (resp.get("content") or {}).get("text")
    resp_json = None
    if isinstance(resp_text, str) and resp_text.lstrip().startswith(("{", "[")):
        try:
            resp_json = json.loads(resp_text)
        except ValueError:
            resp_json = None
    req_body: Any = post_text
    if isinstance(post_text, str) and post_text.lstrip().startswith(("{", "[")):
        try:
            req_body = json.loads(post_text)
        except ValueError:
            req_body = post_text
    return {
        "url": req["url"],
        "method": req["method"],
        "status": resp["status"],
        "ms": entry.get("time", 0),
        "mime_type": (resp.get("content") or {}).get("mimeType", ""),
        "resource_type": str(event.get("resource_type") or "fetch"),
        "request_headers": headers,
        "response_headers": resp_headers,
        "request_body": req_body,
        "response_body": resp_text,
        "response_json": resp_json,
        "_fmu": entry["_fmu"],
    }


def _headers_to_har_list(raw: Any) -> list[dict[str, str]]:
    if isinstance(raw, list):
        return [{"name": str(h["name"]), "value": str(h.get("value") or "")} for h in raw if isinstance(h, dict) and "name" in h]
    if isinstance(raw, dict):
        return [{"name": str(k), "value": str(v)} for k, v in raw.items() if v is not None]
    return []


def events_to_har(
    events: list[dict[str, Any]],
    *,
    source_url: str | None = None,
    title: str | None = None,
    scrub: bool = True,
    drop_noise: bool = False,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert captured FMU network events into a HAR 1.2 archive (scrubbed by default)."""
    entries: list[dict[str, Any]] = []
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for ev in events:
        if not isinstance(ev, dict):
            continue
        url = str(ev.get("url") or "")
        if not url:
            continue
        method = str(ev.get("method") or "GET").upper()
        req_headers = _headers_to_har_list(ev.get("request_headers") or ev.get("headers") or {})
        resp_headers = _headers_to_har_list(ev.get("response_headers") or {})
        parsed = urlparse(url)
        qs = [{"name": k, "value": v} for k, v in parse_qsl(parsed.query, keep_blank_values=True)]

        req_body = ev.get("request_body")
        post_data: dict[str, Any] | None = None
        if req_body is not None:
            ct = next((h["value"] for h in req_headers if h["name"].lower() == "content-type"), "")
            if isinstance(req_body, (dict, list)):
                post_data = {"mimeType": ct or "application/json", "text": json.dumps(req_body, ensure_ascii=False)}
            else:
                post_data = {"mimeType": ct or "text/plain", "text": str(req_body)}

        resp_body = ev.get("response_body")
        if resp_body is None and ev.get("response_json") is not None:
            resp_body = json.dumps(ev["response_json"], ensure_ascii=False)
        mime_type = str(ev.get("mime_type") or "")
        if not mime_type and ev.get("response_json") is not None:
            mime_type = "application/json"

        ts = ev.get("ts")
        if isinstance(ts, (int, float)) and ts > 0:
            started = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        else:
            started = now_iso

        request_obj: dict[str, Any] = {
            "method": method,
            "url": url,
            "httpVersion": "HTTP/1.1",
            "cookies": [],
            "headers": req_headers,
            "queryString": qs,
            "headersSize": -1,
            "bodySize": len(post_data["text"].encode("utf-8")) if post_data else 0,
        }
        if post_data is not None:
            request_obj["postData"] = post_data

        resp_text = "" if resp_body is None else str(resp_body)
        response_obj: dict[str, Any] = {
            "status": int(ev.get("status") or 200),
            "statusText": "",
            "httpVersion": "HTTP/1.1",
            "cookies": [],
            "headers": resp_headers,
            "content": {
                "size": len(resp_text.encode("utf-8")),
                "mimeType": mime_type or "application/octet-stream",
                "text": resp_text,
            },
            "redirectURL": "",
            "headersSize": -1,
            "bodySize": len(resp_text.encode("utf-8")),
        }

        entry: dict[str, Any] = {
            "startedDateTime": started,
            "time": float(ev.get("ms") or ev.get("duration_ms") or 0),
            "request": request_obj,
            "response": response_obj,
            "cache": {},
            "timings": {"send": 0, "wait": float(ev.get("ms") or ev.get("duration_ms") or 0), "receive": 0},
        }
        entries.append(entry)

    har: dict[str, Any] = {
        "log": {
            "version": "1.2",
            "creator": {"name": "faster-mac-use", "version": "1"},
            "pages": [
                {
                    "startedDateTime": now_iso,
                    "id": "page_1",
                    "title": title or source_url or "FMU Site2CLI Capture",
                    "pageTimings": {},
                }
            ],
            "entries": entries,
        }
    }
    if meta:
        har["log"]["_fmu"] = dict(meta)
    if source_url:
        har["log"].setdefault("_fmu", {})["source_url"] = source_url
    return scrub_har(har, drop_noise=drop_noise) if scrub else har


def verify_har_scrubbed(har: dict[str, Any]) -> list[dict[str, str]]:
    """Verify a HAR archive contains zero plaintext cookies, auth headers, tokens, or sensitive body fields."""
    if not isinstance(har, dict) or not isinstance(har.get("log"), dict) or not isinstance(har["log"].get("entries"), list):
        raise ValueError("HAR requires log.entries list")

    findings: list[dict[str, str]] = []

    def _check_json_secrets(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                ks = str(k)
                sub = f"{path}.{ks}"
                if _is_sensitive_body_key(ks) and v is not None and not isinstance(v, (dict, list)):
                    if not _is_standin_or_template(str(v)):
                        findings.append({"kind": "sensitive_body_field", "location": sub})
                else:
                    _check_json_secrets(v, sub)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                _check_json_secrets(item, f"{path}[{idx}]")

    for idx, entry in enumerate(har["log"]["entries"]):
        req = entry.get("request") or {}
        resp = entry.get("response") or {}
        parsed = urlparse(str(req.get("url") or ""))
        if parsed.username is not None or parsed.password is not None:
            findings.append({"kind": "url_userinfo", "location": f"entries[{idx}].request.url"})
        for qk, qv in parse_qsl(parsed.query, keep_blank_values=True):
            if _is_sensitive_query_param(qk) and qv and not _is_standin_or_template(qv):
                findings.append({"kind": "sensitive_query_param", "location": f"entries[{idx}].query.{qk}"})

        for h in req.get("headers") or []:
            hname = str(h.get("name") or "")
            hval = str(h.get("value") or "")
            hl = hname.lower()
            if hl == "cookie":
                for ck, cv in hf._parse_cookie_header(hval).items():
                    if not _is_standin_or_template(cv):
                        findings.append({"kind": "plaintext_cookie", "location": f"entries[{idx}].request.cookie.{ck}"})
            elif hl in ("authorization", "proxy-authorization"):
                tok = hval.strip().split(" ", 1)[-1].strip()
                if tok and not _is_standin_or_template(tok):
                    findings.append({"kind": "plaintext_authorization", "location": f"entries[{idx}].request.header.{hl}"})
            elif _is_sensitive_header_name(hname) and hval and not _is_standin_or_template(hval):
                findings.append({"kind": "plaintext_sensitive_header", "location": f"entries[{idx}].request.header.{hl}"})

        for c in req.get("cookies") or []:
            cv = str(c.get("value") or "")
            if cv and not _is_standin_or_template(cv):
                findings.append({"kind": "plaintext_cookie", "location": f"entries[{idx}].request.cookies"})

        for h in resp.get("headers") or []:
            hname = str(h.get("name") or "")
            hval = str(h.get("value") or "")
            hl = hname.lower()
            if hl == "set-cookie":
                _, cval, _ = _parse_set_cookie_header(hval)
                if cval and not _is_standin_or_template(cval):
                    findings.append({"kind": "plaintext_set_cookie", "location": f"entries[{idx}].response.set-cookie"})
            elif _is_sensitive_header_name(hname) and hval and not _is_standin_or_template(hval):
                findings.append({"kind": "plaintext_sensitive_header", "location": f"entries[{idx}].response.header.{hl}"})

        for c in resp.get("cookies") or []:
            cv = str(c.get("value") or "")
            if cv and not _is_standin_or_template(cv):
                findings.append({"kind": "plaintext_cookie", "location": f"entries[{idx}].response.cookies"})

        post_text = (req.get("postData") or {}).get("text")
        if isinstance(post_text, str) and post_text.strip():
            pmime = str((req.get("postData") or {}).get("mimeType") or "").lower()
            if "json" in pmime or post_text.strip().startswith(("{", "[")):
                try:
                    _check_json_secrets(json.loads(post_text), f"entries[{idx}].request.body")
                except ValueError:
                    pass
            elif "application/x-www-form-urlencoded" in pmime:
                for fk, fv in parse_qsl(post_text, keep_blank_values=True):
                    if _is_sensitive_body_key(fk) and fv and not _is_standin_or_template(fv):
                        findings.append({"kind": "sensitive_form_field", "location": f"entries[{idx}].request.form.{fk}"})

        resp_text = (resp.get("content") or {}).get("text")
        if isinstance(resp_text, str) and resp_text.strip().startswith(("{", "[")):
            try:
                _check_json_secrets(json.loads(resp_text), f"entries[{idx}].response.body")
            except ValueError:
                pass

    serialized = json.dumps(har, ensure_ascii=False)
    for hit in hf.scan_for_secrets(serialized):
        findings.append({"kind": hit["kind"], "location": "serialized_har"})
    return findings
