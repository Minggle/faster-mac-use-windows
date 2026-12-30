# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""7-class response failure classifier ([2.1]) and zero-PII structural response fingerprint ([2.5])."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import re
from typing import Any, Callable

# 11 WAF / anti-bot vendor signatures: (vendor_name, header_checks, body_patterns)
WAF_SIGNATURES: tuple[tuple[str, tuple[str, ...], tuple[re.Pattern[str], ...]], ...] = (
    (
        "cloudflare",
        ("cf-mitigated",),
        (
            re.compile(r"cdn-cgi/challenge-platform|__cf_chl_|just a moment\.\.\.|attention required!\s*\|\s*cloudflare", re.I),
        ),
    ),
    (
        "cloudflare_turnstile",
        (),
        (
            re.compile(r"challenges\.cloudflare\.com/turnstile|cf-turnstile", re.I),
        ),
    ),
    (
        "hcaptcha",
        (),
        (
            re.compile(r"js\.hcaptcha\.com|h-captcha|hcaptcha\.com/1/api\.js", re.I),
        ),
    ),
    (
        "akamai",
        ("akamai-grn", "x-akamai-transformed"),
        (
            re.compile(r"access denied.*reference\s*#[\da-f.]+|_abck|ak_bmsc", re.I | re.S),
        ),
    ),
    (
        "datadome",
        ("x-datadome", "x-dd-b", "x-dd-type"),
        (
            re.compile(r"geo\.captcha-delivery\.com|datadome\.co/captcha|dd\.js", re.I),
        ),
    ),
    (
        "perimeterx",
        ("x-px-vid",),
        (
            re.compile(r"px-captcha|perimeterx|_px3|_pxhd|human challenge", re.I),
        ),
    ),
    (
        "aws_waf",
        ("x-amzn-waf-action",),
        (
            re.compile(r"awswaf|aws-waf|challenge\.js.*aws|token\.awswaf\.com", re.I),
        ),
    ),
    (
        "kasada",
        ("x-kpsdk-ct", "x-kpsdk-cd"),
        (
            re.compile(r"149e9513-01fa-4fb0-aad4-566afd725d1b|ips\.js\?x-kpsdk", re.I),
        ),
    ),
    (
        "imperva",
        ("x-iinfo",),
        (
            re.compile(r"_Incapsula_Resource|incap_ses|visid_incap|powered by incapsula|imperva", re.I),
        ),
    ),
    (
        "shape_f5",
        ("x-f5-cspm",),
        (
            re.compile(r"_imp_apg_r_|f5_cspm|shape-security", re.I),
        ),
    ),
    (
        "arkose",
        (),
        (
            re.compile(r"arkoselabs|funcaptcha|fc-token|client-api\.arkoselabs\.com", re.I),
        ),
    ),
)

_CONSENT_WALL_RE = re.compile(
    r"onetrust|optanon|cookiebot|didomi|quantcast|trustarc|consent\.google\.com|"
    r"accept all cookies|manage cookie preferences|cookie consent|we value your privacy.*cookies|"
    r"before you continue to|gdpr consent",
    re.I | re.S,
)

_LOGIN_WALL_RE = re.compile(
    r"sign in to continue|log in to continue|please log in|please sign in|"
    r"authentication required|unauthorized|session expired|invalid token|"
    r"login required|未登录|请先登录|登录已过期|<form[^>]+(?:login|signin)|"
    r"type=[\"']password[\"']",
    re.I,
)

_GENERIC_BLOCK_RE = re.compile(
    r"bot detection|bot block|request blocked|access blocked|you have been blocked|"
    r"network security|security check|web application firewall|waf|forbidden|"
    r"automated requests|unusual traffic|please enable javascript",
    re.I | re.S,
)

_RATE_LIMIT_BODY_RE = re.compile(
    r"rate limit|too many requests|throttl|quota exceeded|slow down|retry after|访问过于频繁|请求过于频繁",
    re.I,
)

_BAD_ARGS_BODY_RE = re.compile(
    r"not found|does not exist|no such|invalid id|unknown user|unknown repo|invalid parameter|"
    r"missing required|bad request|malformed|找不到|不存在",
    re.I,
)

_SOFT_ERROR_CODES = frozenset({-101, -111, -352, -400, -401, -403, -404, -412, 401, 403})
_HTML_TAG_RE = re.compile(r"<(?:div|span|p|a|br|img|ul|li|table|tr|td|script|style|html|body|h[1-6])\b[^>]*>", re.I)
_ID_FIELD_CANDIDATES = ("id", "_id", "uid", "uuid", "slug", "key", "code", "guid", "sha", "hash", "objectID", "url", "permalink")

RECOVERY_ROUTES: dict[str, str] = {
    "ok": "none",
    "auth_required": "relogin_autofill",
    "consent_wall": "dismiss_consent",
    "waf_challenge": "captcha_chrome",
    "rate_limited": "cooldown_retry",
    "missing_or_bad_args": "return_to_caller",
    "soft_error_envelope": "inspect_or_heal",
    "drift": "self_heal",
}


@dataclass(frozen=True)
class FailureClassification:
    category: str  # ok | auth_required | consent_wall | waf_challenge | rate_limited | missing_or_bad_args | soft_error_envelope | drift
    reason: str = ""
    waf_vendor: str | None = None
    retry_after_s: float | None = None
    recovery: str = "none"
    should_heal: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "category": self.category,
            "reason": self.reason,
            "recovery": self.recovery,
            "should_heal": self.should_heal,
        }
        if self.waf_vendor:
            out["waf_vendor"] = self.waf_vendor
        if self.retry_after_s is not None:
            out["retry_after_s"] = self.retry_after_s
        if self.details:
            out["details"] = self.details
        return out


def detect_waf_vendor(status: int, headers: dict[str, str], body_text: str) -> str | None:
    hdr_ci = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    sample = body_text[:16384]
    for vendor, hdr_names, body_res in WAF_SIGNATURES:
        for h in hdr_names:
            val = hdr_ci.get(h, "")
            if not val:
                continue
            if h == "cf-mitigated":
                if "challenge" in val.lower():
                    return vendor
                continue
            if h == "x-amzn-waf-action":
                if val.lower() in ("challenge", "captcha", "block"):
                    return vendor
                continue
            return vendor
        for pat in body_res:
            if pat.search(sample):
                return vendor
    if status in (403, 503) and "cf-ray" in hdr_ci and ("<html" in sample.lower() or "cloudflare" in sample.lower()):
        return "cloudflare"
    return None


def _parse_retry_after(headers: dict[str, str]) -> float | None:
    for k, v in (headers or {}).items():
        if str(k).lower() == "retry-after":
            try:
                return max(0.0, float(str(v).strip()))
            except ValueError:
                return None
    return None


def detect_soft_error_envelope(payload: Any) -> tuple[bool, str, bool]:
    """Return (is_soft_error, reason, is_auth_hint) for HTTP 200 error/GraphQL-partial envelopes."""
    if isinstance(payload, list) and payload and all(isinstance(x, dict) and "result" in x for x in payload):
        if all(
            isinstance(x.get("result"), dict)
            and isinstance(x["result"].get("data"), dict)
            and x["result"]["data"].get("json") is None
            for x in payload
        ):
            return True, "tRPC null-result auth envelope", True
        return False, "", False
    if not isinstance(payload, dict):
        return False, "", False

    # GraphQL errors (full, auth-coded, anonymous-viewer, or partial null data)
    if isinstance(payload.get("errors"), list) and payload["errors"]:
        from fmu.headlessify import _detect_graphql_auth_error

        gql_auth = _detect_graphql_auth_error(payload)
        if gql_auth:
            return True, gql_auth, True
        first_err = payload["errors"][0]
        err_msg = str(first_err.get("message") if isinstance(first_err, dict) else first_err)[:120]
        is_auth = bool(_LOGIN_WALL_RE.search(err_msg))
        if not payload.get("data"):
            return True, f"GraphQL error: {err_msg}", is_auth
        # Partial errors where all data values are None
        if isinstance(payload.get("data"), dict) and all(v is None for v in payload["data"].values()):
            return True, f"GraphQL partial error with null data: {err_msg}", is_auth

    for code_key in ("code", "errno", "errcode"):
        cval = payload.get(code_key)
        if isinstance(cval, int) and not isinstance(cval, bool) and cval in _SOFT_ERROR_CODES:
            msg = str(payload.get("message") or payload.get("msg") or payload.get("error") or "").strip()[:100]
            is_auth = cval in (-101, 401, 403) or bool(_LOGIN_WALL_RE.search(msg))
            return True, f"soft error envelope ({code_key}={cval}{': ' + msg if msg else ''})", is_auth

    if payload.get("ok") is False or payload.get("success") is False:
        msg = str(payload.get("message") or payload.get("msg") or payload.get("error") or "").strip()[:100]
        is_auth = bool(_LOGIN_WALL_RE.search(msg))
        return True, f"soft error envelope (ok/success=false{': ' + msg if msg else ''})", is_auth

    if str(payload.get("status") or "").lower() in ("error", "fail", "failed", "unauthorized"):
        msg = str(payload.get("message") or payload.get("msg") or payload.get("error") or "").strip()[:100]
        is_auth = str(payload.get("status") or "").lower() == "unauthorized" or bool(_LOGIN_WALL_RE.search(msg))
        return True, f"soft error envelope (status={payload.get('status')}{': ' + msg if msg else ''})", is_auth

    if not payload.get("data") and len(payload) <= 5:
        combined = " ".join(str(payload.get(k) or "") for k in ("message", "msg", "error", "detail", "reason"))
        if combined.strip():
            if _RATE_LIMIT_BODY_RE.search(combined):
                return True, f"soft rate-limit envelope: {combined.strip()[:100]}", False
            if _LOGIN_WALL_RE.search(combined):
                return True, f"soft auth envelope: {combined.strip()[:100]}", True
    return False, "", False


def _resolve_dotted(obj: Any, path: str) -> Any:
    if not path or path == "$":
        return obj
    cur = obj
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


def classify_response(
    status: int,
    payload: Any = None,
    *,
    headers: dict[str, str] | None = None,
    body_text: str = "",
    content_type: str = "",
    contract: dict[str, Any] | None = None,
    baseline_shape: dict[str, Any] | None = None,
    probe_example_fn: Callable[[], dict[str, Any]] | None = None,
) -> FailureClassification:
    """Classify any Site2CLI response into one of 8 states (ok + 7 distinct failure classes)."""
    hdrs = headers or {}
    text = str(body_text or "")
    hdr_ct = next((str(v) for k, v in hdrs.items() if str(k).lower() == "content-type"), "")
    ct = str(content_type or hdr_ct).lower()
    expected_ct = str((contract or {}).get("content_type") or "json").lower()

    # 1. Rate limiting (HTTP 429 or vendor JSON/header rate limit)
    retry_after = _parse_retry_after(hdrs)
    if status == 429:
        return FailureClassification(
            category="rate_limited",
            reason="HTTP 429 Too Many Requests",
            retry_after_s=retry_after,
            recovery=RECOVERY_ROUTES["rate_limited"],
            should_heal=False,
        )
    if payload is not None and isinstance(payload, dict) and not payload.get("data"):
        msg = " ".join(str(payload.get(k) or "") for k in ("message", "msg", "error", "detail"))
        if msg and _RATE_LIMIT_BODY_RE.search(msg):
            return FailureClassification(
                category="rate_limited",
                reason=f"Vendor rate limit: {msg.strip()[:100]}",
                retry_after_s=retry_after,
                recovery=RECOVERY_ROUTES["rate_limited"],
                should_heal=False,
            )

    # 2. WAF / anti-bot challenge (11 vendor signatures)
    waf_vendor = detect_waf_vendor(status, hdrs, text)
    if waf_vendor is not None and (status in (403, 429, 503, 202) or payload is None):
        return FailureClassification(
            category="waf_challenge",
            reason=f"WAF challenge detected ({waf_vendor})",
            waf_vendor=waf_vendor,
            recovery=RECOVERY_ROUTES["waf_challenge"],
            should_heal=False,
        )

    # 3. Consent / GDPR cookie banner (NOT login!)
    if payload is None and ("html" in ct or "<html" in text[:512].lower()) and _CONSENT_WALL_RE.search(text[:16384]):
        return FailureClassification(
            category="consent_wall",
            reason="Cookie/GDPR consent wall intercepted response",
            recovery=RECOVERY_ROUTES["consent_wall"],
            should_heal=False,
        )

    # A JSON endpoint returning a large HTML block page is a bot/WAF failure,
    # even when the vendor does not expose a recognizable signature. Do not
    # send these responses down the login/autofill recovery route.
    if status == 403 and payload is None and ("html" in ct or "<html" in text[:512].lower()):
        sample = text[:16384]
        if _GENERIC_BLOCK_RE.search(sample) or (expected_ct == "json" and not _LOGIN_WALL_RE.search(sample)):
            return FailureClassification(
                category="waf_challenge",
                reason="Generic HTML bot-block/WAF response returned for API request",
                recovery=RECOVERY_ROUTES["waf_challenge"],
                should_heal=False,
            )

    # 4. Auth required (401/403 without WAF, or HTML login redirect/form)
    if status == 401 or (status == 403 and waf_vendor is None):
        return FailureClassification(
            category="auth_required",
            reason=f"HTTP {status} authentication required",
            recovery=RECOVERY_ROUTES["auth_required"],
            should_heal=False,
        )
    if payload is None and ("html" in ct or "<html" in text[:512].lower()) and _LOGIN_WALL_RE.search(text[:16384]):
        return FailureClassification(
            category="auth_required",
            reason="HTML login wall returned instead of API data",
            recovery=RECOVERY_ROUTES["auth_required"],
            should_heal=False,
        )

    # 5. Soft error envelope on HTTP 200
    if 200 <= status < 300 and payload is not None:
        is_soft, soft_reason, is_auth = detect_soft_error_envelope(payload)
        if is_soft:
            if is_auth:
                return FailureClassification(
                    category="auth_required",
                    reason=soft_reason,
                    recovery=RECOVERY_ROUTES["auth_required"],
                    should_heal=False,
                )
            if _BAD_ARGS_BODY_RE.search(soft_reason) and callable(probe_example_fn):
                ex = probe_example_fn()
                if ex.get("ok"):
                    return FailureClassification(
                        category="missing_or_bad_args",
                        reason=f"Caller args rejected while known-good example args succeeded ({soft_reason})",
                        recovery=RECOVERY_ROUTES["missing_or_bad_args"],
                        should_heal=False,
                    )
            return FailureClassification(
                category="soft_error_envelope",
                reason=soft_reason,
                recovery=RECOVERY_ROUTES["soft_error_envelope"],
                should_heal=False,
            )

    # 6. Missing or bad caller arguments (400/404/422 verified against known-good example args)
    if status in (400, 404, 422):
        if callable(probe_example_fn):
            ex = probe_example_fn()
            if ex.get("ok"):
                return FailureClassification(
                    category="missing_or_bad_args",
                    reason=f"HTTP {status} on caller args, but example args succeeded",
                    recovery=RECOVERY_ROUTES["missing_or_bad_args"],
                    should_heal=False,
                )
            # Example args ALSO failed -> real endpoint drift!
            return FailureClassification(
                category="drift",
                reason=f"HTTP {status} on both caller args and example args",
                recovery=RECOVERY_ROUTES["drift"],
                should_heal=True,
            )
        if payload is not None and _BAD_ARGS_BODY_RE.search(text or str(payload)):
            return FailureClassification(
                category="missing_or_bad_args",
                reason=f"HTTP {status} structured bad-args/not-found response",
                recovery=RECOVERY_ROUTES["missing_or_bad_args"],
                should_heal=False,
            )
        return FailureClassification(
            category="drift",
            reason=f"HTTP {status} endpoint/route mismatch",
            recovery=RECOVERY_ROUTES["drift"],
            should_heal=True,
        )

    # 7. Contract & structural shape drift checks
    expected_status = int((contract or {}).get("status") or 200)
    if status != expected_status:
        return FailureClassification(
            category="drift",
            reason=f"Expected HTTP {expected_status}, got {status}",
            recovery=RECOVERY_ROUTES["drift"],
            should_heal=True,
        )
    if expected_ct in ("json", "atom") and payload is None:
        return FailureClassification(
            category="drift",
            reason=f"Expected {expected_ct.upper()} payload, got {ct or 'non-JSON'}",
            recovery=RECOVERY_ROUTES["drift"],
            should_heal=True,
        )
    for req_key in (contract or {}).get("required_keys") or []:
        if _resolve_dotted(payload, str(req_key)) is None:
            return FailureClassification(
                category="drift",
                reason=f"Missing required key '{req_key}'",
                recovery=RECOVERY_ROUTES["drift"],
                should_heal=True,
            )

    min_items = int((contract or {}).get("min_items") or 0)
    if min_items > 0 and payload is not None:
        req_keys = (contract or {}).get("required_keys") or []
        target = _resolve_dotted(payload, str(req_keys[0])) if (isinstance(payload, dict) and req_keys) else payload
        if isinstance(target, list) and len(target) < min_items:
            if callable(probe_example_fn):
                ex = probe_example_fn()
                if ex.get("ok"):
                    return FailureClassification(
                        category="missing_or_bad_args",
                        reason="Empty result for caller args, but example args returned items",
                        recovery=RECOVERY_ROUTES["missing_or_bad_args"],
                        should_heal=False,
                    )
            return FailureClassification(
                category="drift",
                reason=f"Expected >= {min_items} items, got {len(target)}",
                recovery=RECOVERY_ROUTES["drift"],
                should_heal=True,
            )

    if baseline_shape and payload is not None:
        current_shape = shape_of(payload, items_path=baseline_shape.get("list_path"))
        regressions = compare_shapes(baseline_shape, current_shape)
        if regressions:
            return FailureClassification(
                category="drift",
                reason="Silent structural quality degradation: " + "; ".join(r["message"] for r in regressions[:3]),
                recovery=RECOVERY_ROUTES["drift"],
                should_heal=True,
                details={"shape_regressions": regressions},
            )

    return FailureClassification(category="ok", reason="", recovery="none", should_heal=False)


# --- [2.5] Zero-PII Structural Response Fingerprint (`shape_of` & `compare_shapes`) --------------

def _type_bucket(val: Any) -> str:
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, (int, float)):
        return "number"
    if isinstance(val, str):
        return "text"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "object"
    return "null"


def _find_primary_list(payload: Any, items_path: str | None = None) -> tuple[str, list[dict[str, Any]]]:
    if items_path:
        target = _resolve_dotted(payload, items_path)
        if isinstance(target, list):
            return items_path, [r for r in target if isinstance(r, dict)]
        if isinstance(target, dict):
            return items_path, [target]
        return items_path, []
    if isinstance(payload, list):
        return "$", [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        best_path = ""
        best_rows: list[dict[str, Any]] = []

        def _walk(obj: Any, prefix: str, depth: int) -> None:
            nonlocal best_path, best_rows
            if depth > 3 or not isinstance(obj, dict):
                return
            for k, v in obj.items():
                p = f"{prefix}.{k}" if prefix else str(k)
                if isinstance(v, list):
                    dicts = [x for x in v if isinstance(x, dict)]
                    if len(dicts) > len(best_rows):
                        best_path = p
                        best_rows = dicts
                elif isinstance(v, dict):
                    _walk(v, p, depth + 1)

        _walk(payload, "", 0)
        if best_path:
            return best_path, best_rows
        return "$", [payload]
    return "$", []


def _pick_id_field(rows: list[dict[str, Any]]) -> str | None:
    if not rows:
        return None
    for cand in _ID_FIELD_CANDIDATES:
        present = [r.get(cand) for r in rows if r.get(cand) is not None and not isinstance(r.get(cand), (dict, list))]
        if len(present) >= max(1, len(rows) // 2):
            return cand
    return None


def shape_of(payload: Any, *, items_path: str | None = None, today_iso: str | None = None) -> dict[str, Any]:
    """Compute a zero-PII structural fingerprint capturing fill rates, types, cardinality, HTML leakage, and ID digests."""
    list_path, rows = _find_primary_list(payload, items_path=items_path)
    today = today_iso or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    total = len(rows)
    field_stats: dict[str, dict[str, Any]] = {}
    id_field = _pick_id_field(rows)
    id_digests: list[str] = []

    if id_field:
        for row in rows[:20]:
            val = row.get(id_field)
            if val is not None:
                id_digests.append(hashlib.sha256(str(val).encode("utf-8")).hexdigest()[:12])

    all_keys: set[str] = set()
    for row in rows[:200]:
        all_keys.update(str(k) for k in row.keys())

    for key in sorted(all_keys):
        fill_count = 0
        types: dict[str, int] = {}
        distinct_texts: set[str] = set()
        text_count = 0
        html_count = 0
        today_date_count = 0

        for row in rows[:200]:
            val = row.get(key)
            if val is None or val == "" or val == [] or val == {}:
                continue
            fill_count += 1
            bucket = _type_bucket(val)
            types[bucket] = types.get(bucket, 0) + 1
            if bucket == "text":
                text_count += 1
                s = str(val).strip()
                # Store only a hash in the working set so no PII leaves memory or hits disk
                distinct_texts.add(hashlib.sha256(s.encode("utf-8")).hexdigest()[:12])
                if "<" in s and _HTML_TAG_RE.search(s):
                    html_count += 1
                if s.startswith(today):
                    today_date_count += 1

        fill_rate = round(fill_count / total, 4) if total > 0 else 0.0
        field_stats[key] = {
            "fill_count": fill_count,
            "fill_rate": fill_rate,
            "types": types,
            "distinct_text_count": len(distinct_texts),
            "text_count": text_count,
            "html_count": html_count,
            "constant_text": bool(text_count >= 3 and len(distinct_texts) == 1),
            "today_date_count": today_date_count,
        }

    return {
        "list_path": list_path,
        "item_count": total,
        "id_field": id_field,
        "id_digests": id_digests,
        "fields": field_stats,
    }


def compare_shapes(baseline: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect silent data-quality regressions between baseline and current zero-PII shape fingerprints."""
    regressions: list[dict[str, Any]] = []
    base_count = int(baseline.get("item_count") or 0)
    cur_count = int(current.get("item_count") or 0)
    if base_count >= 2 and cur_count == 0:
        regressions.append({
            "kind": "item_count_collapse",
            "field": baseline.get("list_path", "$"),
            "message": f"Item list collapsed from {base_count} to 0",
        })
        return regressions

    base_fields = baseline.get("fields") or {}
    cur_fields = current.get("fields") or {}
    for fname, bstat in base_fields.items():
        cstat = cur_fields.get(fname)
        b_fill = float(bstat.get("fill_rate") or 0.0)
        if cstat is None:
            if b_fill >= 0.7:
                regressions.append({
                    "kind": "empty_field_collapse",
                    "field": fname,
                    "message": f"Field '{fname}' disappeared (was {int(b_fill * 100)}% populated)",
                })
            continue

        c_fill = float(cstat.get("fill_rate") or 0.0)
        if b_fill >= 0.7 and c_fill <= 0.1 and cur_count >= 2:
            regressions.append({
                "kind": "empty_field_collapse",
                "field": fname,
                "message": f"Field '{fname}' collapsed from {int(b_fill * 100)}% to {int(c_fill * 100)}% populated",
            })

        b_html = int(bstat.get("html_count") or 0)
        c_html = int(cstat.get("html_count") or 0)
        if b_html == 0 and c_html >= max(1, cur_count // 2) and c_html > 0:
            regressions.append({
                "kind": "html_leakage",
                "field": fname,
                "message": f"Field '{fname}' started leaking raw HTML ({c_html}/{cur_count} rows)",
            })

        if (
            not bstat.get("constant_text")
            and int(bstat.get("distinct_text_count") or 0) >= 3
            and cstat.get("constant_text")
        ):
            regressions.append({
                "kind": "constant_value_degradation",
                "field": fname,
                "message": f"Field '{fname}' collapsed from {bstat['distinct_text_count']} distinct values to a single constant",
            })

        b_types = bstat.get("types") or {}
        c_types = cstat.get("types") or {}
        if b_types and c_types:
            b_dom = max(b_types, key=lambda k: b_types[k])
            c_dom = max(c_types, key=lambda k: c_types[k])
            if b_dom != c_dom and b_fill >= 0.7 and c_fill >= 0.5:
                regressions.append({
                    "kind": "type_drift",
                    "field": fname,
                    "message": f"Field '{fname}' dominant type drifted from {b_dom} to {c_dom}",
                })

    return regressions
