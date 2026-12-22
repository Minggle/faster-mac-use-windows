# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Automatic browser-to-headless distillation, 5-tier site adapter runner, and project-aware skill scaffolding.

Core invariants:
- Turning read-only endpoints headless (`~/.fmu/sites/<domain>.yaml`) happens automatically when safe.
- Write actions (`side_effect: "write"`) are never auto-probed and always require explicit confirmation.
- Generated adapters are secret-scrubbed and validated before save/export/import.
- Skills (`SKILL.md` + `adapter.yaml` + `scripts/run.py`) are suggested to the user (defaulting to the
  calling project folder when usage concentrates there) and written only on explicit user approval.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import queue
import re
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

import yaml  # type: ignore[import-untyped]

from fmu.sessions import is_non_workspace_path
from fmu.telemetry import (
    _BEARER_TOKEN_RE,
    _SECRET_TOKEN_RE,
    _is_luhn_payment_card,
    load_perf_events,
    record_perf_event,
)

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_YAML_BASE_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


class _NoAliasDumper(_YAML_BASE_DUMPER):  # type: ignore[misc,valid-type]
    def ignore_aliases(self, data: Any) -> bool:
        return True


_CURL_CFFI_STATUS: int = 0  # 0=unloaded, 1=available, -1=unavailable
_CURL_CFFI_MOD: Any = None
_CURL_LOCAL = threading.local()
_CURL_IMPORT_LOCK = threading.Lock()
_ADAPTER_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
_ADAPTER_CACHE_LOCK = threading.Lock()


def _get_curl_session() -> Any:
    """Lazy-load curl_cffi and keep a per-thread pooled Chrome-impersonated Session (HTTP/2 keep-alive)."""
    global _CURL_CFFI_STATUS, _CURL_CFFI_MOD
    if _CURL_CFFI_STATUS == 0:
        with _CURL_IMPORT_LOCK:
            if _CURL_CFFI_STATUS == 0:
                try:
                    from curl_cffi import requests as _cffi_req  # type: ignore[import-untyped]

                    _CURL_CFFI_MOD = _cffi_req
                    _CURL_CFFI_STATUS = 1
                except ImportError:
                    _CURL_CFFI_MOD = None
                    _CURL_CFFI_STATUS = -1
    if _CURL_CFFI_STATUS != 1 or _CURL_CFFI_MOD is None:
        return None
    sess = getattr(_CURL_LOCAL, "session", None)
    if sess is None:
        sess = _CURL_CFFI_MOD.Session(impersonate="chrome")
        _CURL_LOCAL.session = sess
    return sess


ADAPTER_SCHEMA_VERSION = 1
DEFAULT_MAX_FETCH_BYTES = 2 * 1024 * 1024
DEFAULT_RATE_LIMIT_MS = 350
AUTO_PROBE_COOLDOWN_SEC = 600.0
AUTO_MAX_ACTIONS_PER_SITE = 6
AUTO_MAX_PROJECTED_TOKENS = 3000
SKILL_NOTICE_COOLDOWN_SEC = 24 * 3600.0

_STATIC_EXTS = frozenset(
    {
        ".js", ".mjs", ".cjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif", ".webp",
        ".svg", ".ico", ".bmp", ".avif", ".woff", ".woff2", ".ttf", ".eot", ".otf",
        ".mp4", ".webm", ".m4s", ".m3u8", ".mp3", ".ogg", ".wav", ".pdf", ".zip", ".wasm",
        ".cnf", ".conf", ".ini", ".proto",
    }
)

_STATIC_CDN_HOSTS = (
    "hdslb.com",
    "alicdn.com",
    "xhscdn.com",
    "cloudfront.net",
    "akamaized.net",
    "twimg.com",
    "fbcdn.net",
    "redd.it",
    "gstatic.com",
    "ytimg.com",
)

_NOISE_PATH_SUBSTRS = (
    "/polaris_web_conf/",
    "/kv-frontend/",
    "/tooltip/query",
    "/web/index/v2/gray",
    "/pixel_config",
    "/pixel-config",
    "/pixels/",
    "/report/",
    "/beacon",
    "/telemetry",
    "/metrics/collect",
    "/log/report",
    "/consent",
    "/cookie_info",
    "/cookiebot",
)

_AUTO_NOISE_HOST_PREFIXES = (
    "cdn.",
    "static",
    "consent",
    "passport.",
    "rumt",
)

_AUTO_NOISE_PATH_WORDS = (
    "config",
    "white",
    "grey",
    "gray",
    "version",
    "whoami",
    "ip_iscn",
    "web_ip",
    "ip_location",
    "translations",
    "detectable",
    "changelogs",
    "manifest",
    "prefetch",
    "risk_",
    "gaia_",
    "broadcast_servers",
    "click_now",
    "online_total",
    "pagetip",
    "newcomer",
    "collect_whitelist",
)

_SOFT_AUTH_MSG_SUBSTRS = (
    "未登录",
    "not logged in",
    "login required",
    "please log in",
    "please sign in",
    "unauthorized",
    "authentication required",
    "invalid token",
    "csrf",
    "access denied",
)

_SOFT_ERROR_CODES = frozenset({-101, -111, -352, -400, -401, -403, -404, -412, 401, 403})

_ANALYTICS_HOST_SUBSTRS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "analytics.google.com",
    "sentry.io",
    "segment.io",
    "segment.com",
    "mixpanel.com",
    "amplitude.com",
    "hotjar.com",
    "clarity.ms",
    "fullstory.com",
    "datadoghq.com",
    "newrelic.com",
    "intercom.io",
    "connect.facebook.net",
    "ads-twitter.com",
    "bat.bing.com",
    "hm.baidu.com",
    "cnzz.com",
    "umeng.com",
)

_SENSITIVE_HOST_KEYWORDS = (
    "bank",
    "chase.com",
    "bankofamerica.com",
    "wellsfargo.com",
    "usbank.com",
    "citi.com",
    "capitalone.com",
    "americanexpress.com",
    "discover.com",
    "fidelity.com",
    "vanguard.com",
    "schwab.com",
    "robinhood.com",
    "m1.com",
    "coinbase.com",
    "paypal.com",
    "stripe.com",
    "venmo.com",
    "accounts.google.com",
    "appleid.apple.com",
    "login.microsoftonline.com",
    "okta.com",
    "auth0.com",
    "1password.com",
    "bitwarden.com",
    "lastpass.com",
    "irs.gov",
    "ssa.gov",
    "mychart",
)

_SENSITIVE_PATH_PARTS = (
    "/login",
    "/signin",
    "/sign-in",
    "/auth",
    "/oauth",
    "/sso",
    "/checkout",
    "/payment",
    "/billing",
    "/transfer",
    "/wire",
    "/password",
    "/2fa",
    "/mfa",
    "/otp",
)

_SECRET_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-csrf-token",
        "x-xsrf-token",
        "csrf-token",
        "x-api-key",
        "api-key",
        "apikey",
        "x-auth-token",
        "x-access-token",
        "x-session-token",
        "x-session-id",
        "x-guest-token",
    }
)

_PAGE_SIGNER_HEADERS = frozenset(
    {
        "x-client-transaction-id",
        "x-s",
        "x-t",
        "x-s-common",
        "x-b3-traceid",
        "x-super-properties",
        "x-bogus",
        "x-gorgon",
        "x-khronos",
    }
)

_PAGE_SIGNER_QUERY_KEYS = frozenset({"w_rid", "x-bogus", "msToken", "a_bogus", "sig", "signature"})
_SENSITIVE_QUERY_KEY_SUBSTRS = (
    "token", "csrf", "xsrf", "nonce", "secret", "password", "passwd", "passcode",
    "cookie", "session", "auth", "apikey", "api_key", "api-key", "payment",
    "billing", "card", "credential", "ticket", "jwt", "oauth", "hmac", "sig",
)
_SENSITIVE_QUERY_EXACT_KEYS = frozenset(
    {"key", "uin", "uid", "user_id", "userid", "account_id", "sid", "sess", "guild_id", "brp", "sign"}
)
_CACHE_BUST_QUERY_KEYS = frozenset({"t", "_", "_t", "ts", "timestamp", "rnd", "rand", "cb", "cachebuster"})
_EPOCH_TS_RE = re.compile(r"^\d{10,13}$")
_OPAQUE_BLOB_RE = re.compile(r"^[A-Za-z0-9+/=_-]{48,}$")
_PCT_ENCODED_RE = re.compile(r"%[0-9a-fA-F]{2}")

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_ID_RE = re.compile(r"^[0-9a-fA-F]{16,}$")
_NUM_ID_RE = re.compile(r"^\d{2,}$")
_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_LOCAL_PATH_RE = re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/")
_PREFERRED_SUMMARY_FIELDS = (
    "id", "slug", "title", "link_title", "name", "username", "author", "handle", "subreddit",
    "status", "state", "url", "permalink", "path", "price", "score", "ups", "views", "likes",
    "replies", "posts_count", "comments", "num_comments", "created_at", "updated_at", "bumped_at",
    "created_utc", "date", "summary", "body",
)

TIER0_HINTS: dict[str, dict[str, str]] = {
    "github.com": {"tool": "gh", "note": "Official GitHub CLI / REST & GraphQL API"},
    "api.github.com": {"tool": "gh", "note": "Official GitHub CLI / REST API"},
    "dash.cloudflare.com": {"tool": "wrangler / Cloudflare API", "note": "Official Wrangler CLI & REST API"},
    "console.tencentcloud.com": {"tool": "tccli", "note": "Official Tencent Cloud CLI / API"},
    "gitcode.com": {"tool": "GitLab-compatible REST API", "note": "Direct REST API with personal access token"},
    "youtube.com": {"tool": "youtube_transcript_api / yt-dlp / YouTube Data API", "note": "Transcripts, oEmbed, Atom RSS, Data API"},
    "www.youtube.com": {"tool": "youtube_transcript_api / yt-dlp / YouTube Data API", "note": "Transcripts, oEmbed, Atom RSS, Data API"},
    "studio.youtube.com": {"tool": "YouTube Data API v3", "note": "Official API for analytics & metadata updates"},
    "bilibili.com": {"tool": "bili CLI", "note": "Native Bilibili CLI / public JSON APIs"},
    "www.bilibili.com": {"tool": "bili CLI", "note": "Native Bilibili CLI / public JSON APIs"},
    "member.bilibili.com": {"tool": "bili CLI / MV3 API", "note": "Creator APIs via authenticated fetch"},
    "discord.com": {"tool": "Discord REST / Bot / Webhook API", "note": "Official REST API or webhook connector"},
    "linux.do": {"tool": "Discourse JSON API", "note": "Native Discourse JSON endpoints (/latest.json, /t/<id>.json)"},
    "old.reddit.com": {"tool": "Reddit .json endpoints", "note": "Append .json to listing & thread URLs"},
    "www.reddit.com": {"tool": "Reddit .json endpoints", "note": "Append .json to listing & thread URLs"},
}


def get_fmu_home() -> Path:
    custom = os.environ.get("FMU_HOME", "").strip()
    base = Path(custom).expanduser() if custom else (Path.home() / ".fmu")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_sites_dir(sites_dir: Path | str | None = None) -> Path:
    if sites_dir is not None:
        base = Path(sites_dir).expanduser()
    else:
        custom = os.environ.get("FMU_SITES_DIR", "").strip()
        base = Path(custom).expanduser() if custom else (get_fmu_home() / "sites")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_headlessify_dir(base_dir: Path | str | None = None) -> Path:
    base = Path(base_dir).expanduser() if base_dir is not None else (get_fmu_home() / "headlessify")
    base.mkdir(parents=True, exist_ok=True)
    return base


def normalize_domain(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        parsed = urlparse(s)
        host = (parsed.hostname or "").lower().strip()
        return re.sub(r"[^a-z0-9._-]", "", host)
    except ValueError:
        return ""


def site_slug(domain: str) -> str:
    clean = normalize_domain(domain) or re.sub(r"[^a-z0-9.-]", "", str(domain or "").lower())
    if clean.startswith("www."):
        clean = clean[4:]
    slug = re.sub(r"[^a-z0-9]+", "-", clean).strip("-")
    return slug or "site"


def _write_private_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _dump_adapter_text(adapter: dict[str, Any], fmt: str = "yaml") -> str:
    if fmt == "yaml":
        return yaml.dump(adapter, Dumper=_NoAliasDumper, sort_keys=False, allow_unicode=True)
    return json.dumps(adapter, indent=2, ensure_ascii=False) + "\n"


def _parse_adapter_text(raw: str, *, suffix: str = "") -> dict[str, Any]:
    txt = raw.strip()
    if not txt:
        raise ValueError("Empty adapter specification")
    try:
        parsed = json.loads(txt) if suffix == ".json" else yaml.load(txt, Loader=_YAML_LOADER)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid adapter YAML: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Adapter specification must be a mapping/object")
    return parsed


def _read_adapter_cached(path: Path) -> dict[str, Any]:
    key = str(path)
    st = path.stat()
    version = (st.st_ino, st.st_mtime_ns)
    with _ADAPTER_CACHE_LOCK:
        hit = _ADAPTER_CACHE.get(key)
        if hit is not None and hit[0] == version:
            out = copy.deepcopy(hit[1])
            out["_path"] = key
            return out
    parsed = _parse_adapter_text(path.read_text(encoding="utf-8"), suffix=path.suffix.lower())
    with _ADAPTER_CACHE_LOCK:
        if len(_ADAPTER_CACHE) > 128:
            _ADAPTER_CACHE.clear()
        _ADAPTER_CACHE[key] = (version, copy.deepcopy(parsed))
    parsed["_path"] = key
    return parsed


def is_sensitive_host(host: str | None, path: str = "") -> bool:
    dom = normalize_domain(host)
    if not dom:
        return True
    if dom in ("localhost", "127.0.0.1", "::1") or dom.endswith(".local") or dom.endswith(".internal"):
        return True
    if any(k in dom for k in _SENSITIVE_HOST_KEYWORDS):
        return True
    low_path = str(path or "").lower()
    if any(part in low_path for part in _SENSITIVE_PATH_PARTS):
        return True
    return False


def is_analytics_host(host: str | None) -> bool:
    dom = normalize_domain(host)
    if not dom:
        return True
    return any(dom == bad or dom.endswith("." + bad) for bad in _ANALYTICS_HOST_SUBSTRS)


def registrable_site(host_or_url: str | None) -> str:
    dom = normalize_domain(host_or_url)
    if not dom:
        return ""
    parts = dom.split(".")
    if len(parts) <= 2:
        return dom
    if parts[-1] in ("uk", "au", "jp", "cn", "kr", "nz", "sg", "hk", "tw") and parts[-2] in ("co", "com", "org", "net", "edu", "gov"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def is_same_site(url: str, page_url: str | None) -> bool:
    if not page_url or not str(page_url).startswith(("http://", "https://")):
        return True
    s1 = registrable_site(url)
    s2 = registrable_site(page_url)
    return bool(s1 and s2 and s1 == s2)


def is_noise_request(url: str, method: str = "GET", mime_type: str = "", resource_type: str = "") -> bool:
    m = str(method or "GET").upper()
    if m == "OPTIONS":
        return True
    if not url or not url.startswith(("http://", "https://")):
        return True
    parsed = urlparse(url)
    host = normalize_domain(parsed.hostname)
    if is_analytics_host(host):
        return True
    if any(host == cdn or host.endswith("." + cdn) for cdn in _STATIC_CDN_HOSTS):
        return True
    low_path = (parsed.path or "").lower()
    if any(np in low_path for np in _NOISE_PATH_SUBSTRS):
        return True
    for ext in _STATIC_EXTS:
        if low_path.endswith(ext):
            return True
    low_mime = str(mime_type or "").lower()
    if low_mime and any(
        low_mime.startswith(p)
        for p in ("image/", "font/", "audio/", "video/", "text/css", "application/javascript", "text/javascript")
    ):
        return True
    low_rt = str(resource_type or "").lower()
    if low_rt and low_rt not in ("xhr", "fetch", "document", "websocket", "other"):
        return True
    return False


def _is_sensitive_query_key(key: str) -> bool:
    kl = str(key or "").lower().strip()
    if not kl:
        return False
    if kl in _SENSITIVE_QUERY_EXACT_KEYS:
        return True
    return any(sub in kl for sub in _SENSITIVE_QUERY_KEY_SUBSTRS)


def _is_opaque_blob_value(val: str) -> bool:
    s = str(val or "").strip()
    if len(s) < 48 or _TEMPLATE_VAR_RE.fullmatch(s):
        return False
    # parse_qsl decodes unescaped '+' in base64 query values to ' '; tolerate sparse spaces inside base64 blobs
    # while never matching ordinary prose sentences (which have spaces every ~5-6 chars).
    space_count = s.count(" ")
    if space_count > max(2, len(s) // 16):
        return False
    compact = s.replace(" ", "")
    if len(compact) < 48 or not _OPAQUE_BLOB_RE.fullmatch(compact):
        return False
    has_letter = any(c.isalpha() for c in compact)
    has_digit = any(c.isdigit() for c in compact)
    return has_letter and has_digit


def _looks_like_secret_value(val: str) -> str | None:
    if not val:
        return None
    if _TEMPLATE_VAR_RE.fullmatch(val.strip()):
        return None
    if _BEARER_TOKEN_RE.search(val):
        return "bearer_token"
    if _SECRET_TOKEN_RE.search(val):
        return "secret_token"
    if _is_luhn_payment_card(val):
        return "payment_card"
    if _LOCAL_PATH_RE.search(val):
        return "local_user_path"
    m_email = _EMAIL_RE.search(val)
    if m_email and not m_email.group(0).lower().endswith("@example.com"):
        return "email_address"
    return None


def audit_adapter_for_secrets(adapter: dict[str, Any]) -> list[str]:
    """Return list of secret/PII violations in an adapter spec (empty means clean & shareable)."""
    violations: list[str] = []

    def _walk(obj: Any, trail: str) -> None:
        if isinstance(obj, dict):
            in_query = trail.endswith(".query")
            for k, v in obj.items():
                k_low = str(k).lower().strip()
                sub = f"{trail}.{k}" if trail else str(k)
                if k_low in _SECRET_HEADER_NAMES:
                    if isinstance(v, str) and v.strip() and not _TEMPLATE_VAR_RE.fullmatch(v.strip()):
                        violations.append(f"{sub}: raw sensitive header literal not allowed")
                    continue
                if k_low in ("password", "passcode", "secret", "cookie", "cookies", "raw_cookie"):
                    if isinstance(v, str) and v.strip() and not _TEMPLATE_VAR_RE.fullmatch(v.strip()):
                        violations.append(f"{sub}: raw sensitive field literal not allowed")
                    continue
                if in_query and isinstance(v, str) and v.strip() and not _TEMPLATE_VAR_RE.fullmatch(v.strip()):
                    if _is_sensitive_query_key(k):
                        violations.append(f"{sub}: sensitive query param literal not allowed")
                        continue
                    if _is_opaque_blob_value(v):
                        violations.append(f"{sub}: opaque session/encrypted query blob not allowed")
                        continue
                _walk(v, sub)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                _walk(item, f"{trail}[{idx}]")
        elif isinstance(obj, str):
            kind = _looks_like_secret_value(obj)
            if kind:
                violations.append(f"{trail}: detected {kind}")

    _walk(adapter, "")
    return violations


def _parse_cookie_header(cookie_header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in str(cookie_header or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k and v:
            out[k] = v
    return out


def scrub_network_event(event: dict[str, Any]) -> dict[str, Any]:
    """Strip raw credentials/cookies from a captured network event and infer auth-source descriptors."""
    url = str(event.get("url") or "")
    method = str(event.get("method") or "GET").upper()
    raw_headers = event.get("request_headers") or event.get("headers") or {}
    if not isinstance(raw_headers, dict):
        raw_headers = {}

    headers_ci = {str(k).lower(): str(v) for k, v in raw_headers.items() if v is not None}
    cookie_map = _parse_cookie_header(headers_ci.get("cookie", ""))
    parsed = urlparse(url)
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)

    safe_headers: dict[str, str] = {}
    auth: dict[str, Any] = {"kind": "public"}
    requires_page_signer = False
    signer_markers: list[str] = []
    csrf_bindings: list[dict[str, str]] = []

    for hk, hv in headers_ci.items():
        if hk in _PAGE_SIGNER_HEADERS:
            requires_page_signer = True
            signer_markers.append(hk)
            continue
        if hk == "cookie":
            if auth["kind"] == "public" and cookie_map:
                auth = {"kind": "chrome_session", "cookie_names": sorted(cookie_map.keys())[:12]}
            continue
        if hk in _SECRET_HEADER_NAMES:
            matched_cookie = next((ck for ck, cv in cookie_map.items() if len(cv) >= 6 and cv == hv), None)
            if matched_cookie:
                csrf_bindings.append({"header": hk, "cookie": matched_cookie})
            elif hk in ("authorization", "x-api-key", "api-key", "x-auth-token"):
                scheme = hv.split(" ", 1)[0] if " " in hv else ""
                auth = {"kind": "header_token", "header": hk, "scheme": scheme}
            continue
        if hk in ("accept", "content-type", "x-requested-with", "accept-language"):
            if not _looks_like_secret_value(hv):
                safe_headers[hk] = hv[:160]

    for qk, _ in query_pairs:
        if qk in _PAGE_SIGNER_QUERY_KEYS:
            requires_page_signer = True
            signer_markers.append(f"query:{qk}")

    if csrf_bindings:
        auth = {
            "kind": "cookie_to_header",
            "bindings": csrf_bindings,
            "cookie_names": sorted(cookie_map.keys())[:12],
        }
    if requires_page_signer:
        auth = {
            "kind": "page_signer",
            "markers": sorted(set(signer_markers)),
            "csrf_bindings": csrf_bindings,
        }

    clean_query: list[tuple[str, str]] = []
    for qk, qv in query_pairs:
        if qk.lower() in _CACHE_BUST_QUERY_KEYS and _EPOCH_TS_RE.fullmatch(qv.strip()):
            continue
        if qk in _PAGE_SIGNER_QUERY_KEYS or _is_sensitive_query_key(qk):
            clean_query.append((qk, f"{{{{{qk}}}}}"))
        elif _looks_like_secret_value(qv) or _is_opaque_blob_value(qv):
            clean_query.append((qk, "<redacted>"))
        else:
            clean_query.append((qk, qv))

    scrubbed_url = urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path, "", urlencode(clean_query, doseq=True), "")
    ) if parsed.scheme else url

    req_body = event.get("request_body")
    scrubbed_body: Any = None
    if isinstance(req_body, str) and req_body.strip():
        try:
            parsed_body = json.loads(req_body)
            scrubbed_body = _scrub_json_obj(parsed_body)
        except ValueError:
            scrubbed_body = None if _looks_like_secret_value(req_body) else req_body[:2048]
    elif isinstance(req_body, (dict, list)):
        scrubbed_body = _scrub_json_obj(req_body)

    resp_json = event.get("response_json")
    if resp_json is None and isinstance(event.get("response_body"), str):
        try:
            resp_json = json.loads(event["response_body"])
        except ValueError:
            resp_json = None

    return {
        "ts": event.get("ts") or time.time(),
        "action_seq": event.get("action_seq"),
        "method": method,
        "url": scrubbed_url,
        "host": normalize_domain(parsed.hostname),
        "path": parsed.path or "/",
        "query": dict(clean_query),
        "status": int(event.get("status") or 0),
        "mime_type": str(event.get("mime_type") or ""),
        "resource_type": str(event.get("resource_type") or ""),
        "safe_headers": safe_headers,
        "auth": auth,
        "requires_page_signer": requires_page_signer,
        "request_body": scrubbed_body,
        "response_json": resp_json,
    }


def _scrub_json_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("password", "passcode", "secret", "token", "access_token", "csrf", "cookie"):
                out[k] = f"{{{{{k}}}}}"
            else:
                out[k] = _scrub_json_obj(v)
        return out
    if isinstance(obj, list):
        return [_scrub_json_obj(x) for x in obj[:50]]
    if isinstance(obj, str) and _looks_like_secret_value(obj):
        return "<redacted>"
    return obj


def filter_network_events(events: list[dict[str, Any]], *, allow_sensitive: bool = False) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        url = str(ev.get("url") or "")
        method = str(ev.get("method") or "GET").upper()
        mime = str(ev.get("mime_type") or "")
        rtype = str(ev.get("resource_type") or "")
        status = int(ev.get("status") or 0)
        if is_noise_request(url, method=method, mime_type=mime, resource_type=rtype):
            continue
        if status and not (200 <= status < 300):
            continue
        parsed = urlparse(url)
        if not allow_sensitive and is_sensitive_host(parsed.hostname, parsed.path):
            continue
        kept.append(scrub_network_event(ev))
    return kept


def _normalize_path_template(path: str) -> tuple[str, dict[str, dict[str, Any]]]:
    parts = [p for p in (path or "/").split("/") if p]
    args: dict[str, dict[str, Any]] = {}
    out_parts: list[str] = []
    id_idx = 0
    for seg in parts:
        base_seg, dot, ext = seg.partition(".")
        suffix = f".{ext}" if dot and ext in ("json", "xml", "rss") else ""
        core = base_seg if suffix else seg
        if _NUM_ID_RE.match(core) or _UUID_RE.match(core) or _HEX_ID_RE.match(core):
            id_idx += 1
            arg_name = "id" if id_idx == 1 else f"id_{id_idx}"
            args[arg_name] = {"type": "int" if core.isdigit() else "string", "default": int(core) if core.isdigit() else core}
            out_parts.append(f"{{{{{arg_name}}}}}{suffix}")
        else:
            out_parts.append(seg)
    return "/" + "/".join(out_parts), args


def _derive_action_name(method: str, path_template: str, body: Any = None) -> str:
    if isinstance(body, dict) and isinstance(body.get("operationName"), str) and body["operationName"].strip():
        op = re.sub(r"[^a-zA-Z0-9]+", "_", body["operationName"]).strip("_").lower()
        return f"gql_{op}"[:40]
    segs = [
        re.sub(r"\.(json|xml|rss)$", "", s)
        for s in path_template.split("/")
        if s and not s.startswith("{{") and s.lower() not in ("api", "v1", "v2", "v3", "rest", "public", "internal")
    ]
    stem = "_".join(segs[-2:]) if segs else "root"
    stem = re.sub(r"[^a-zA-Z0-9]+", "_", stem).strip("_").lower() or "endpoint"
    prefix = "" if method == "GET" else f"{method.lower()}_"
    return f"{prefix}{stem}"[:40]


def _classify_side_effect(method: str, body: Any = None) -> str:
    m = str(method or "GET").upper()
    if m in ("GET", "HEAD"):
        return "read"
    if m == "POST" and isinstance(body, dict):
        q = str(body.get("query") or "").lstrip()
        if q.startswith("query") and "mutation" not in q[:80].lower():
            return "read"
    return "write"


def compute_shape_hash(payload: Any) -> str:
    def _skeleton(obj: Any, depth: int = 0) -> Any:
        if depth >= 3:
            return type(obj).__name__
        if isinstance(obj, dict):
            return {str(k): _skeleton(v, depth + 1) for k, v in sorted(obj.items())[:25]}
        if isinstance(obj, list):
            return [_skeleton(obj[0], depth + 1)] if obj else []
        return type(obj).__name__

    encoded = json.dumps(_skeleton(payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _infer_extract_and_contract(payload: Any, status: int = 200) -> tuple[dict[str, Any], dict[str, Any]]:
    contract: dict[str, Any] = {"status": status or 200, "content_type": "json"}
    extract: dict[str, Any] = {}
    if payload is None:
        contract["content_type"] = "text"
        return extract, contract

    contract["shape_hash"] = compute_shape_hash(payload)

    def _pick_fields(sample: dict[str, Any], prefix: str = "") -> list[str]:
        scalar_keys = [k for k, v in sample.items() if not isinstance(v, (dict, list))]
        # Unwrap standard 1-level row envelopes (Reddit children[].data, GraphQL edges[].node, JSON:API [].attributes)
        if len(scalar_keys) <= 2 and not prefix:
            for wrap_k in ("data", "node", "attributes", "item", "record"):
                if isinstance(sample.get(wrap_k), dict) and sample[wrap_k]:
                    return _pick_fields(sample[wrap_k], prefix=f"{wrap_k}.")
        picked = [
            f"{prefix}{f}"
            for f in _PREFERRED_SUMMARY_FIELDS
            if f in sample and not isinstance(sample[f], (dict, list))
        ]
        if len(picked) < 5:
            for k, v in sample.items():
                fk = f"{prefix}{k}"
                if fk not in picked and not isinstance(v, (dict, list)):
                    picked.append(fk)
                if len(picked) >= 8:
                    break
        return picked[:8]

    if isinstance(payload, list):
        contract["min_items"] = 1 if len(payload) > 0 else 0
        extract["items"] = "$"
        if payload and isinstance(payload[0], dict):
            extract["fields"] = _pick_fields(payload[0])
        return extract, contract

    if isinstance(payload, dict):
        top_keys = [str(k) for k in list(payload.keys())[:6]]
        if top_keys:
            contract["required_keys"] = top_keys[:3]

        best_path: str | None = None
        best_list: list[Any] = []
        best_score: float = -1.0
        _aux_names = {"users", "avatars", "groups", "badges", "flairs", "facets", "filters", "meta", "class", "typelist", "categories"}
        _content_keys = {"title", "subject", "headline", "name", "body", "text", "summary", "url", "permalink", "slug", "price", "score", "views", "posts_count"}

        def _find_list(obj: Any, prefix: str, depth: int = 0) -> None:
            nonlocal best_path, best_list, best_score
            if depth > 3 or not isinstance(obj, dict):
                return
            for k, v in obj.items():
                p = f"{prefix}.{k}" if prefix else str(k)
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    sample = v[0]
                    richness = sum(3 if ck in ("title", "subject", "headline", "body", "text") else 1 for ck in _content_keys if ck in sample)
                    penalty = 0.25 if str(k).lower() in _aux_names else 1.0
                    score = (richness + 0.5) * min(len(v), 50) * penalty
                    if score > best_score:
                        best_score = score
                        best_path = p
                        best_list = v
                elif isinstance(v, dict):
                    _find_list(v, p, depth + 1)

        _find_list(payload, "")
        if best_path:
            contract["required_keys"] = [best_path]
            contract["min_items"] = 1 if len(best_list) > 0 else 0
            extract["items"] = best_path
            if best_list and isinstance(best_list[0], dict):
                extract["fields"] = _pick_fields(best_list[0])
        elif isinstance(payload.get("data"), dict) and payload["data"]:
            contract["required_keys"] = ["data"]
            extract["items"] = "data"
            extract["fields"] = _pick_fields(payload["data"])
        else:
            extract["fields"] = _pick_fields(payload)
    return extract, contract


def synthesize_actions_from_trace(
    events: list[dict[str, Any]],
    ui_actions: list[dict[str, Any]] | None = None,
    *,
    allow_sensitive: bool = False,
) -> dict[str, dict[str, Any]]:
    """Convert raw captured network + UI action trace into candidate per-domain adapter specs."""
    filtered = filter_network_events(events, allow_sensitive=allow_sensitive)
    action_inputs: dict[int, list[str]] = {}
    for act in ui_actions or []:
        if not isinstance(act, dict):
            continue
        seq = act.get("action_seq")
        if seq is None:
            continue
        vals = [str(v).strip() for v in (act.get("input_values") or []) if str(v).strip()]
        if vals:
            action_inputs[int(seq)] = vals

    by_domain: dict[str, dict[str, Any]] = {}
    seen_shapes: set[tuple[str, str, str]] = set()

    for ev in filtered:
        dom = ev.get("host") or ""
        if not dom:
            continue
        method = ev["method"]
        path_tpl, path_args = _normalize_path_template(ev["path"])
        shape_key = (dom, method, path_tpl)
        if shape_key in seen_shapes:
            continue
        seen_shapes.add(shape_key)

        args: dict[str, dict[str, Any]] = dict(path_args)
        matched_inputs = action_inputs.get(int(ev["action_seq"]), []) if ev.get("action_seq") is not None else []

        query_tpl: dict[str, Any] = {}
        for qk, qv in (ev.get("query") or {}).items():
            if _TEMPLATE_VAR_RE.fullmatch(str(qv)):
                query_tpl[qk] = qv
                args[qk] = {"type": "string", "required": True}
            elif matched_inputs and any(inp == qv or (len(inp) >= 3 and inp in qv) for inp in matched_inputs):
                query_tpl[qk] = f"{{{{{qk}}}}}"
                args[qk] = {"type": "string", "required": True, "example": qv[:80]}
            elif qk.lower() in ("q", "query", "search", "keyword", "page", "limit", "offset", "cursor", "sort"):
                query_tpl[qk] = f"{{{{{qk}}}}}"
                args[qk] = {"type": "int" if str(qv).isdigit() else "string", "default": int(qv) if str(qv).isdigit() else qv}
            else:
                query_tpl[qk] = qv

        req_body = ev.get("request_body")
        body_tpl = req_body
        if isinstance(req_body, dict) and matched_inputs:
            body_tpl = dict(req_body)
            for bk, bv in list(body_tpl.items()):
                if isinstance(bv, str) and any(inp == bv for inp in matched_inputs):
                    body_tpl[bk] = f"{{{{{bk}}}}}"
                    args[bk] = {"type": "string", "required": True}

        side_effect = _classify_side_effect(method, req_body)
        parsed = urlparse(ev["url"])
        base_url = f"{parsed.scheme}://{parsed.netloc}{path_tpl}"

        tier = "page_fetch" if ev.get("requires_page_signer") else (
            "http" if ev["auth"]["kind"] == "public" else "mv3_fetch"
        )
        extract, contract = _infer_extract_and_contract(ev.get("response_json"), status=ev.get("status") or 200)
        action_name = _derive_action_name(method, path_tpl, req_body)

        site_entry = by_domain.setdefault(
            dom,
            {
                "schema_version": ADAPTER_SCHEMA_VERSION,
                "site": site_slug(dom),
                "domain": dom,
                "shareable": True,
                "rate_limit_ms": DEFAULT_RATE_LIMIT_MS,
                "auto_learned": False,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "actions": {},
            },
        )
        final_name = action_name
        suffix = 2
        while final_name in site_entry["actions"]:
            final_name = f"{action_name}_{suffix}"
            suffix += 1

        req_spec: dict[str, Any] = {
            "method": method,
            "url": base_url,
            "auth": ev["auth"],
        }
        if query_tpl:
            req_spec["query"] = query_tpl
        if ev.get("safe_headers"):
            req_spec["headers"] = dict(ev["safe_headers"])
        if body_tpl is not None:
            req_spec["body"] = body_tpl

        site_entry["actions"][final_name] = {
            "description": f"{method} {path_tpl} on {dom}",
            "side_effect": side_effect,
            "tier": tier,
            "args": args,
            "request": req_spec,
            "extract": extract,
            "contract": contract,
            "fallback": "browser",
            "verified": False,
        }

    return by_domain


def render_template(val: Any, args: dict[str, Any]) -> Any:
    if isinstance(val, str):
        exact = _TEMPLATE_VAR_RE.fullmatch(val.strip())
        if exact:
            key = exact.group(1)
            if key in args and args[key] is not None:
                return args[key]
        def _repl(match: re.Match[str]) -> str:
            k = match.group(1)
            return str(args[k]) if (k in args and args[k] is not None) else match.group(0)
        return _TEMPLATE_VAR_RE.sub(_repl, val)
    if isinstance(val, list):
        return [render_template(item, args) for item in val]
    if isinstance(val, dict):
        return {k: render_template(v, args) for k, v in val.items()}
    return val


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


_HTML_DROP_BLOCK_RE = re.compile(r"<(?:svg|style|script)\b[^>]*>.*?</(?:svg|style|script)>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _strip_html(text: str) -> str:
    if "<" not in text:
        return text
    cleaned = _HTML_DROP_BLOCK_RE.sub(" ", text)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", html.unescape(cleaned)).strip()


def extract_projection(payload: Any, extract_spec: dict[str, Any] | None, args: dict[str, Any] | None = None) -> Any:
    if not extract_spec:
        return payload
    args = args or {}
    items_path = str(extract_spec.get("items") or "").strip()
    fields = [str(f) for f in (extract_spec.get("fields") or []) if f]
    strip_html = bool(extract_spec.get("strip_html"))
    limit_val = args.get("limit")
    limit = int(limit_val) if (limit_val is not None and str(limit_val).isdigit()) else None

    def _project_dict(d: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for f in fields:
            v = _resolve_dotted(d, f)
            if v is not None:
                out[f] = _strip_html(v) if (strip_html and isinstance(v, str)) else v
        return out

    target = _resolve_dotted(payload, items_path) if items_path else payload
    if isinstance(target, list):
        sliced = target[:limit] if (limit is not None and limit > 0) else target
        if not fields:
            return sliced
        return [_project_dict(row) if isinstance(row, dict) else row for row in sliced]
    if isinstance(target, dict) and fields:
        return _project_dict(target)
    return target


def detect_soft_api_error(payload: Any) -> str | None:
    """Detect HTTP-200 JSON auth/error envelopes (e.g. Bilibili code=-101 or tRPC null-result) so probing escalates tiers."""
    if isinstance(payload, list) and payload and all(isinstance(x, dict) and "result" in x for x in payload):
        if all(
            isinstance(x.get("result"), dict)
            and isinstance(x["result"].get("data"), dict)
            and x["result"]["data"].get("json") is None
            for x in payload
        ):
            return "soft auth error (tRPC null result)"
        return None
    if not isinstance(payload, dict):
        return None
    for code_key in ("code", "errno", "errcode"):
        cval = payload.get(code_key)
        if isinstance(cval, int) and not isinstance(cval, bool) and cval in _SOFT_ERROR_CODES:
            msg = str(payload.get("message") or payload.get("msg") or payload.get("error") or "").strip()[:80]
            return f"soft API error ({code_key}={cval}{': ' + msg if msg else ''})"
    if payload.get("ok") is False or payload.get("success") is False:
        msg = str(payload.get("message") or payload.get("msg") or payload.get("error") or "").strip()[:80]
        return f"soft API error (ok/success=false{': ' + msg if msg else ''})"
    if str(payload.get("status") or "").lower() in ("error", "fail", "failed", "unauthorized"):
        msg = str(payload.get("message") or payload.get("msg") or payload.get("error") or "").strip()[:80]
        return f"soft API error (status={payload.get('status')}{': ' + msg if msg else ''})"
    if isinstance(payload.get("errors"), list) and payload["errors"] and not payload.get("data") and len(payload) <= 3:
        return f"soft API error (errors={str(payload['errors'][0])[:80]})"
    has_data = bool(payload.get("data"))
    if not has_data and len(payload) <= 5:
        combined = " ".join(
            str(payload.get(k) or "") for k in ("message", "msg", "error", "detail", "reason")
        ).lower()
        for needle in _SOFT_AUTH_MSG_SUBSTRS:
            if needle in combined:
                return f"soft auth error ({needle})"
    return None


def verify_contract(status: int, payload: Any, contract: dict[str, Any] | None) -> tuple[bool, str]:
    if not contract:
        if not (200 <= status < 300):
            return False, f"HTTP {status}"
        soft_err = detect_soft_api_error(payload)
        return (soft_err is None), (soft_err or "")
    expected_status = int(contract.get("status") or 200)
    if status != expected_status:
        return False, f"expected HTTP {expected_status}, got {status}"
    if contract.get("content_type") == "json" and payload is None:
        return False, "expected JSON payload, got non-JSON"
    soft_err = detect_soft_api_error(payload)
    if soft_err:
        return False, soft_err
    for req_key in contract.get("required_keys") or []:
        val = _resolve_dotted(payload, str(req_key))
        if val is None:
            return False, f"missing required key '{req_key}'"
    min_items = int(contract.get("min_items") or 0)
    if min_items > 0:
        check_target = payload
        req_keys = contract.get("required_keys") or []
        if isinstance(payload, dict) and req_keys:
            cand = _resolve_dotted(payload, str(req_keys[0]))
            if isinstance(cand, list):
                check_target = cand
        if isinstance(check_target, list) and len(check_target) < min_items:
            return False, f"expected >= {min_items} items, got {len(check_target)}"
    return True, ""


def execute_http_tier1(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout_s: float = 12.0,
    max_bytes: int = DEFAULT_MAX_FETCH_BYTES,
) -> dict[str, Any]:
    """Tier 1 direct headless HTTP using curl_cffi (BoringSSL JA4 impersonation) with stdlib fallback."""
    t0 = time.perf_counter()
    req_headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
    }
    for k, v in (headers or {}).items():
        if v is not None:
            req_headers[str(k)] = str(v)

    data_bytes: bytes | None = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            if not any(k.lower() == "content-type" for k in req_headers):
                req_headers["Content-Type"] = "application/json"
        elif isinstance(body, bytes):
            data_bytes = body
        else:
            data_bytes = str(body).encode("utf-8")

    # Prefer curl_cffi pooled Session for external HTTPS (real Chrome TLS + HTTP/2 keep-alive); stdlib for loopback.
    parsed = urlparse(url)
    curl_sess = None if parsed.hostname in ("127.0.0.1", "localhost", "::1") else _get_curl_session()

    if curl_sess is not None:
        try:
            resp = curl_sess.request(
                method=method.upper(),
                url=url,
                headers=req_headers,
                data=data_bytes,
                timeout=timeout_s,
            )
            raw = resp.content[:max_bytes]
            ct = str(resp.headers.get("content-type") or "")
            text = raw.decode("utf-8", errors="replace")
            parsed_json = None
            if "json" in ct.lower() or text.lstrip().startswith(("{", "[")):
                try:
                    parsed_json = json.loads(text)
                except ValueError:
                    parsed_json = None
            ra = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
            return {
                "ok": 200 <= int(resp.status_code) < 300,
                "status": int(resp.status_code),
                "url": str(resp.url or url),
                "contentType": ct,
                "headers": {"retry-after": str(ra)} if ra else {},
                "body": text,
                "json": parsed_json,
                "truncated": len(resp.content) > max_bytes,
                "client": "curl_cffi",
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            return {
                "ok": False,
                "status": 0,
                "url": url,
                "error": f"{type(exc).__name__}: {exc}",
                "client": "curl_cffi",
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    req = Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    try:
        with urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read(max_bytes + 1)
            truncated = len(raw) > max_bytes
            raw = raw[:max_bytes]
            ct = str(resp.headers.get("Content-Type") or "")
            text = raw.decode("utf-8", errors="replace")
            parsed_json = None
            if "json" in ct.lower() or text.lstrip().startswith(("{", "[")):
                try:
                    parsed_json = json.loads(text)
                except ValueError:
                    parsed_json = None
            return {
                "ok": 200 <= int(resp.status) < 300,
                "status": int(resp.status),
                "url": str(resp.geturl() or url),
                "contentType": ct,
                "body": text,
                "json": parsed_json,
                "truncated": truncated,
                "client": "urllib",
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
    except HTTPError as exc:
        err_raw = exc.read(8192) if hasattr(exc, "read") else b""
        ra = exc.headers.get("Retry-After") if exc.headers else None
        return {
            "ok": False,
            "status": int(exc.code),
            "url": url,
            "contentType": str(exc.headers.get("Content-Type") or "") if exc.headers else "",
            "headers": {"retry-after": str(ra)} if ra else {},
            "body": err_raw.decode("utf-8", errors="replace"),
            "json": None,
            "client": "urllib",
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    except (URLError, OSError, TimeoutError) as exc:
        return {
            "ok": False,
            "status": 0,
            "url": url,
            "error": f"{type(exc).__name__}: {exc}",
            "client": "urllib",
            "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


def _build_request_url_and_payload(action: dict[str, Any], user_args: dict[str, Any] | None = None) -> tuple[str, str, dict[str, str], Any, dict[str, Any]]:
    arg_defs = action.get("args") or {}
    merged_args: dict[str, Any] = {}
    for k, spec in arg_defs.items():
        if isinstance(spec, dict) and "default" in spec:
            merged_args[k] = spec["default"]
    for k, v in (user_args or {}).items():
        if v is not None:
            merged_args[k] = v

    missing = [
        k for k, spec in arg_defs.items()
        if isinstance(spec, dict) and spec.get("required") and k not in merged_args
    ]
    if missing:
        raise ValueError(f"Missing required argument(s): {', '.join(missing)}")

    req = action.get("request") or {}
    method = str(req.get("method") or "GET").upper()
    url = str(render_template(req.get("url") or "", merged_args))
    query_spec = req.get("query") or {}
    if query_spec:
        rendered_q = render_template(query_spec, merged_args)
        pairs = [(str(k), str(v)) for k, v in rendered_q.items() if v is not None and not _TEMPLATE_VAR_RE.fullmatch(str(v))]
        if pairs:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urlencode(pairs, doseq=True)}"
    headers = {str(k): str(v) for k, v in (render_template(req.get("headers") or {}, merged_args)).items() if v is not None}
    body = render_template(req.get("body"), merged_args) if req.get("body") is not None else None
    return method, url, headers, body, merged_args


def _adapter_path_candidates(site_or_domain: str, sites_dir: Path) -> list[Path]:
    raw = str(site_or_domain or "").strip()
    dom = normalize_domain(raw)
    slug = site_slug(raw)
    cands: list[Path] = []
    for stem in dict.fromkeys([dom, slug, raw]):
        if not stem:
            continue
        for ext in (".yaml", ".yml", ".json"):
            cands.append(sites_dir / f"{stem}{ext}")
    return cands


def load_adapter(site_or_domain: str, *, sites_dir: Path | str | None = None) -> dict[str, Any] | None:
    sdir = get_sites_dir(sites_dir)
    for cand in _adapter_path_candidates(site_or_domain, sdir):
        if cand.is_file():
            try:
                return _read_adapter_cached(cand)
            except (OSError, ValueError):
                continue
    dom = normalize_domain(site_or_domain)
    slug = site_slug(site_or_domain)
    for p in sorted(sdir.iterdir()):
        if p.suffix.lower() not in (".yaml", ".yml", ".json") or not p.is_file():
            continue
        try:
            data = _read_adapter_cached(p)
            domain = normalize_domain(data.get("domain"))
            if domain == dom or data.get("site") == slug or (domain and site_slug(domain) == dom):
                return data
        except (OSError, ValueError):
            continue
    return None


def save_adapter(
    adapter: dict[str, Any],
    *,
    sites_dir: Path | str | None = None,
    merge: bool = True,
) -> Path:
    clean = {k: v for k, v in adapter.items() if not str(k).startswith("_")}
    dom = normalize_domain(clean.get("domain"))
    if not dom:
        raise ValueError("Adapter requires a valid 'domain'")
    clean.setdefault("schema_version", ADAPTER_SCHEMA_VERSION)
    clean.setdefault("site", site_slug(dom))
    clean["domain"] = dom
    clean.setdefault("shareable", True)
    clean.setdefault("rate_limit_ms", DEFAULT_RATE_LIMIT_MS)
    clean["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    violations = audit_adapter_for_secrets(clean)
    if violations:
        raise ValueError("Adapter failed secret audit: " + "; ".join(violations[:5]))

    sdir = get_sites_dir(sites_dir)
    dest = sdir / f"{dom}.yaml"
    # Hold a stable lock across the merge, including CLI and daemon writers.
    with (sdir / f".{dom}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if merge:
            existing = load_adapter(dom, sites_dir=sdir)
            if existing:
                merged_actions = dict(existing.get("actions") or {})
                merged_actions.update(clean.get("actions") or {})
                clean["actions"] = merged_actions
                if existing.get("auto_learned") is False:
                    clean["auto_learned"] = False

        _write_private_text(dest, _dump_adapter_text(clean))
        with _ADAPTER_CACHE_LOCK:
            _ADAPTER_CACHE.pop(str(dest), None)
    return dest


def list_adapters(*, sites_dir: Path | str | None = None) -> list[dict[str, Any]]:
    sdir = get_sites_dir(sites_dir)
    items: list[dict[str, Any]] = []
    seen_domains: set[str] = set()
    for p in sorted(sdir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml", ".json"):
            continue
        try:
            data = _read_adapter_cached(p)
        except (OSError, ValueError):
            continue
        dom = normalize_domain(data.get("domain")) or p.stem
        if dom in seen_domains:
            continue
        seen_domains.add(dom)
        items.append(data)
    return items


def delete_adapter(site_or_domain: str, *, sites_dir: Path | str | None = None) -> bool:
    existing = load_adapter(site_or_domain, sites_dir=sites_dir)
    if not existing or not existing.get("_path"):
        return False
    try:
        Path(existing["_path"]).unlink(missing_ok=True)
        with _ADAPTER_CACHE_LOCK:
            _ADAPTER_CACHE.pop(str(existing["_path"]), None)
        return True
    except OSError:
        return False


def export_adapter(site_or_domain: str, *, sites_dir: Path | str | None = None, fmt: str = "yaml") -> str:
    adapter = load_adapter(site_or_domain, sites_dir=sites_dir)
    if not adapter:
        raise ValueError(f"No site adapter found for '{site_or_domain}'")
    clean = {k: v for k, v in adapter.items() if not str(k).startswith("_")}
    violations = audit_adapter_for_secrets(clean)
    if violations:
        raise ValueError("Refusing to export adapter with secrets: " + "; ".join(violations[:5]))
    return _dump_adapter_text(clean, fmt=fmt)


def import_adapter(path_or_text: str | Path, *, sites_dir: Path | str | None = None) -> Path:
    raw: str
    if isinstance(path_or_text, Path):
        raw = path_or_text.expanduser().read_text(encoding="utf-8")
    else:
        s = str(path_or_text)
        if "\n" not in s and len(s) < 512 and Path(s).expanduser().is_file():
            raw = Path(s).expanduser().read_text(encoding="utf-8")
        else:
            raw = s
    data = _parse_adapter_text(raw)
    if int(data.get("schema_version") or 1) > ADAPTER_SCHEMA_VERSION:
        raise ValueError(f"Unsupported schema_version: {data.get('schema_version')}")
    if not isinstance(data.get("actions"), dict) or not data["actions"]:
        raise ValueError("Imported adapter must define at least one action")
    return save_adapter(data, sites_dir=sites_dir, merge=True)


def probe_and_verify_action(
    domain: str,
    action: dict[str, Any],
    *,
    sample_args: dict[str, Any] | None = None,
    bg_fetch_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    tab_fetch_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    allow_write: bool = False,
) -> dict[str, Any]:
    """Auto-probe tiers (T1 http -> T2 mv3_fetch -> T3 page_fetch) and verify replay contract."""
    side_effect = str(action.get("side_effect") or "read").lower()
    if side_effect != "read" and not allow_write:
        return {
            "ok": False,
            "skipped": True,
            "reason": "Auto-probe refused non-read action (pass allow_write=True to override)",
        }

    method, url, headers, body, merged_args = _build_request_url_and_payload(action, sample_args)
    req_spec = action.get("request") or {}
    auth = req_spec.get("auth") or {}
    auth_kind = str(auth.get("kind") or "public")
    contract = dict(action.get("contract") or {"status": 200, "content_type": "json"})

    if auth_kind == "page_signer":
        tiers = ["page_fetch"]
    elif auth_kind == "cookie_to_header":
        tiers = ["page_fetch", "mv3_fetch"]
    elif auth_kind == "chrome_session":
        tiers = ["http", "mv3_fetch", "page_fetch"]
    else:
        tiers = ["http", "mv3_fetch", "page_fetch"]

    attempts: list[dict[str, Any]] = []
    for tier in tiers:
        if tier == "http":
            res = execute_http_tier1(url, method=method, headers=headers, body=body)
        elif tier == "mv3_fetch":
            if bg_fetch_fn is None:
                attempts.append({"tier": tier, "ok": False, "reason": "mv3 bridge unavailable"})
                continue
            res = bg_fetch_fn(url, {"method": method, "headers": headers, "body": body})
        elif tier == "page_fetch":
            if tab_fetch_fn is None:
                attempts.append({"tier": tier, "ok": False, "reason": "no live tab available"})
                continue
            csrf_bindings = auth.get("bindings") or auth.get("csrf_bindings") or []
            res = tab_fetch_fn(
                domain,
                url,
                {"method": method, "headers": headers, "body": body, "csrfBindings": csrf_bindings},
            )
        else:
            continue

        status = int(res.get("status") or 0)
        payload = res.get("json")
        if payload is None and isinstance(res.get("body"), str) and res["body"].lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(res["body"])
            except ValueError:
                payload = None
        ok_contract, reason = verify_contract(status, payload, contract)
        attempts.append({"tier": tier, "status": status, "ok": ok_contract, "ms": res.get("ms", 0), "reason": reason or res.get("error", "")})
        if ok_contract:
            inferred_extract, inferred_contract = _infer_extract_and_contract(payload, status=status)
            updated = dict(action)
            updated["tier"] = tier
            updated["verified"] = True
            updated["verified_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if not updated.get("extract"):
                updated["extract"] = inferred_extract
            if not updated.get("contract") or not updated["contract"].get("shape_hash"):
                updated["contract"] = inferred_contract
            projected = extract_projection(payload, updated.get("extract"), merged_args)
            proj_chars = len(json.dumps(projected, ensure_ascii=False)) if projected is not None else 0
            raw_chars = int(res.get("rawBytes") or len(str(res.get("body") or "")) or proj_chars)
            updated["bench"] = {
                "ms": round(float(res.get("ms") or 0.0), 1),
                "raw_chars": raw_chars,
                "projected_tokens": max(1, (proj_chars + 3) // 4),
            }
            if tier == "http":
                updated["request"] = {**req_spec, "auth": {"kind": "public"}}
            elif tier == "mv3_fetch":
                updated["request"] = {**req_spec, "auth": {"kind": "chrome_session"}}
            return {
                "ok": True,
                "tier": tier,
                "action": updated,
                "sample": projected,
                "attempts": attempts,
            }

    return {"ok": False, "attempts": attempts, "reason": attempts[-1]["reason"] if attempts else "no tiers tried"}


_DOMAIN_LAST_HIT: dict[str, float] = {}
_RATE_FILE_CACHE: tuple[str, int, dict[str, float]] = ("", -1, {})
_RATE_LOCK = threading.Lock()


def _enforce_rate_limit(domain: str, rate_limit_ms: int) -> None:
    global _RATE_FILE_CACHE
    if rate_limit_ms <= 0:
        return
    min_gap = rate_limit_ms / 1000.0
    rl_file = get_headlessify_dir() / "ratelimit.json"
    with _RATE_LOCK:
        now = time.time()
        state: dict[str, float] = {}
        try:
            st_mtime = rl_file.stat().st_mtime_ns
            if _RATE_FILE_CACHE[0] == str(rl_file) and _RATE_FILE_CACHE[1] == st_mtime:
                state = dict(_RATE_FILE_CACHE[2])
            else:
                loaded = json.loads(rl_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state = {str(k): float(v) for k, v in loaded.items()}
                _RATE_FILE_CACHE = (str(rl_file), st_mtime, dict(state))
        except (OSError, ValueError):
            state = {}
        last = max(_DOMAIN_LAST_HIT.get(domain, 0.0), state.get(domain, 0.0))
        wait_s = min_gap - (now - last)
        if wait_s > 0:
            time.sleep(min(wait_s, 10.0))
            now = time.time()
        _DOMAIN_LAST_HIT[domain] = now
        state[domain] = now
        try:
            _write_private_text(rl_file, json.dumps(state))
            _RATE_FILE_CACHE = (str(rl_file), rl_file.stat().st_mtime_ns, dict(state))
        except OSError:
            pass


def run_site_action(
    site_or_domain: str,
    action_name: str,
    args: dict[str, Any] | None = None,
    *,
    confirm_write: bool = False,
    raw: bool = False,
    adapter_path: Path | str | None = None,
    sites_dir: Path | str | None = None,
    bg_fetch_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    tab_fetch_fn: Callable[[str, str, dict[str, Any]], dict[str, Any]] | None = None,
    macro_fn: Callable[[str, str, dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """Execute a verified site adapter action with write-gate, rate-limiting, and contract drift detection."""
    adapter: dict[str, Any] | None = None
    if adapter_path is not None:
        ap = Path(adapter_path).expanduser()
        if ap.is_file():
            adapter = _read_adapter_cached(ap)
    if adapter is None:
        adapter = load_adapter(site_or_domain, sites_dir=sites_dir)
    if not adapter:
        return {"ok": False, "error": f"No site adapter found for '{site_or_domain}'"}
    actions = adapter.get("actions") or {}
    action = actions.get(action_name)
    if not isinstance(action, dict):
        avail = ", ".join(sorted(actions.keys())) or "(none)"
        return {"ok": False, "error": f"Unknown action '{action_name}' on '{adapter['domain']}'. Available: {avail}"}

    domain = str(adapter["domain"])
    side_effect = str(action.get("side_effect") or "read").lower()
    tier = str(action.get("tier") or "http").lower()

    if tier == "dom_macro":
        if side_effect != "read" and not confirm_write:
            return {
                "ok": False,
                "requires_confirmation": True,
                "domain": domain,
                "action": action_name,
                "side_effect": side_effect,
                "tier": tier,
                "preview": {"macro": action.get("macro") or action_name, "args": args or {}},
                "message": "Write action requires explicit user confirmation (pass confirmWrite=true / --confirm-write).",
            }
        if macro_fn is None:
            return {"ok": False, "error": "DOM macro runner unavailable for tier='dom_macro'"}
        t0 = time.perf_counter()
        out = macro_fn(domain, str(action.get("macro") or action_name), args or {})
        return {"ok": True, "domain": domain, "action": action_name, "tier": tier, "ms": round((time.perf_counter() - t0) * 1000.0, 2), "data": out}

    method, url, headers, body, merged_args = _build_request_url_and_payload(action, args)
    if side_effect != "read" and not confirm_write:
        return {
            "ok": False,
            "requires_confirmation": True,
            "domain": domain,
            "action": action_name,
            "side_effect": side_effect,
            "tier": tier,
            "preview": {"method": method, "url": url, "headers": headers, "body": body},
            "message": "Write action blocked pending explicit user confirmation (re-run with --confirm-write / confirmWrite=true).",
        }

    rate_ms = int(adapter.get("rate_limit_ms") or DEFAULT_RATE_LIMIT_MS)
    _enforce_rate_limit(domain, rate_ms)
    t0 = time.perf_counter()

    req_spec = action.get("request") or {}
    auth = req_spec.get("auth") or {}

    def _dispatch_once() -> dict[str, Any]:
        if tier == "http":
            return execute_http_tier1(url, method=method, headers=headers, body=body)
        if tier == "mv3_fetch":
            if bg_fetch_fn is None:
                return {"ok": False, "error": "Tier 2 mv3_fetch requires connected Chrome MV3 extension bridge"}
            return bg_fetch_fn(url, {"method": method, "headers": headers, "body": body})
        if tier == "page_fetch":
            if tab_fetch_fn is None:
                return {"ok": False, "error": "Tier 3 page_fetch requires a live browser session"}
            csrf_bindings = auth.get("bindings") or auth.get("csrf_bindings") or []
            return tab_fetch_fn(domain, url, {"method": method, "headers": headers, "body": body, "csrfBindings": csrf_bindings})
        return {"ok": False, "error": f"Unsupported adapter tier: {tier}"}

    res = _dispatch_once()
    retry_status = int(res.get("status") or 0)
    if side_effect == "read" and retry_status in (429, 502, 503, 504):
        ra_raw = None
        if isinstance(res.get("headers"), dict):
            ra_raw = res["headers"].get("retry-after") or res["headers"].get("Retry-After")
        backoff_s = min(max(rate_ms / 1000.0, 2.0), 3.0) if retry_status == 429 else 0.8
        if ra_raw is not None:
            try:
                backoff_s = min(max(float(str(ra_raw).strip()), 0.5), 5.0)
            except ValueError:
                pass
        time.sleep(backoff_s)
        _enforce_rate_limit(domain, rate_ms)
        res = _dispatch_once()
    if res.get("error") and not res.get("status") and tier not in ("http", "mv3_fetch", "page_fetch"):
        return res
    if res.get("error") and "requires" in str(res["error"]) and not res.get("status"):
        return res

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    status = int(res.get("status") or 0)
    if status in (429, 502, 503, 504) or status == 0:
        is_rl = status == 429
        trans_label = "RATE_LIMITED" if is_rl else "TRANSIENT_ERROR"
        trans_msg = str(res.get("error") or f"HTTP {status}")
        record_perf_event(
            {
                "surface": "headlessify",
                "bridge": tier,
                "target": f"{domain}/{action_name}",
                "ops": [f"site:{action_name}"],
                "transient_error": True,
                "error_count": 1,
                "errors": [f"{trans_label}: {trans_msg}"],
                "timings_ms": {"total": elapsed_ms},
            }
        )
        return {
            "ok": False,
            "transient_error": True,
            "rate_limited": is_rl,
            "retryable": True,
            "drift_detected": False,
            "domain": domain,
            "action": action_name,
            "tier": tier,
            "status": status,
            "ms": elapsed_ms,
            "reason": trans_msg,
            "fallback": action.get("fallback") or "browser",
        }
    payload = res.get("json")
    if payload is None and isinstance(res.get("body"), str) and res["body"].lstrip().startswith(("{", "[")):
        try:
            payload = json.loads(res["body"])
        except ValueError:
            payload = None

    ok_contract, reason = verify_contract(status, payload, action.get("contract"))
    if not ok_contract:
        drift_msg = reason or str(res.get("error") or f"HTTP {status}")
        record_perf_event(
            {
                "surface": "headlessify",
                "bridge": tier,
                "target": f"{domain}/{action_name}",
                "ops": [f"site:{action_name}"],
                "drift": True,
                "error_count": 1,
                "errors": [f"DRIFT_DETECTED: {drift_msg}"],
                "timings_ms": {"total": elapsed_ms},
            }
        )
        return {
            "ok": False,
            "drift_detected": True,
            "domain": domain,
            "action": action_name,
            "tier": tier,
            "status": status,
            "ms": elapsed_ms,
            "reason": drift_msg,
            "fallback": action.get("fallback") or "browser",
            "heal_command": f"fmu headlessify heal {domain}",
        }

    data = payload if raw else extract_projection(payload, action.get("extract"), merged_args)
    if data is None and payload is None:
        data = res.get("body", "")
    est_tokens = max(1, (len(json.dumps(data, ensure_ascii=False)) + 3) // 4)
    record_perf_event(
        {
            "surface": "headlessify",
            "bridge": tier,
            "target": f"{domain}/{action_name}",
            "ops": [f"site:{action_name}"],
            "est_tokens": est_tokens,
            "error_count": 0,
            "timings_ms": {"total": elapsed_ms},
        }
    )
    return {
        "ok": True,
        "domain": domain,
        "action": action_name,
        "tier": tier,
        "status": status,
        "ms": elapsed_ms,
        "est_tokens": est_tokens,
        "data": data,
    }


def _projects_state_path(base_dir: Path | str | None = None) -> Path:
    return get_headlessify_dir(base_dir) / "projects.json"


def _notices_state_path(base_dir: Path | str | None = None) -> Path:
    return get_headlessify_dir(base_dir) / "skill_notices.json"


_PROJ_LOCK = threading.Lock()


def record_project_host(
    project_name: str | None,
    project_path: str | None,
    host_or_url: str | None,
    *,
    base_dir: Path | str | None = None,
) -> None:
    """Record local (0600) project -> host usage counts so skill suggestions point to the user's project folder."""
    dom = normalize_domain(host_or_url)
    pname = str(project_name or "").strip()
    ppath = str(project_path or "").strip()
    if not dom or not pname:
        return
    if ppath and is_non_workspace_path(ppath):
        return
    pfile = _projects_state_path(base_dir)
    with _PROJ_LOCK:
        data: dict[str, Any] = {"projects": {}, "host_projects": {}}
        if pfile.is_file():
            try:
                loaded = json.loads(pfile.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
            except (OSError, ValueError):
                pass
        if ppath:
            data.setdefault("projects", {})[pname] = ppath
        hp = data.setdefault("host_projects", {}).setdefault(dom, {})
        hp[pname] = int(hp.get(pname) or 0) + 1
        try:
            _write_private_text(pfile, json.dumps(data, indent=2, ensure_ascii=False))
        except OSError:
            pass


def _load_projects_state(base_dir: Path | str | None = None) -> dict[str, Any]:
    pfile = _projects_state_path(base_dir)
    if not pfile.is_file():
        return {"projects": {}, "host_projects": {}}
    try:
        loaded = json.loads(pfile.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {"projects": {}, "host_projects": {}}
    except (OSError, ValueError):
        return {"projects": {}, "host_projects": {}}


def _skill_exists_at(skill_slug: str, project_path: str | None = None) -> tuple[bool, str | None]:
    names = (f"site-{skill_slug}", skill_slug)
    roots: list[Path] = []
    if project_path:
        roots.append(Path(project_path).expanduser() / ".agents" / "skills")
    roots.append(Path.home() / ".agents" / "skills")
    for root in roots:
        for name in names:
            cand = root / name / "SKILL.md"
            if cand.is_file():
                return True, str(cand)
    return False, None


def suggest_headlessify_candidates(
    *,
    days: int = 14,
    min_sessions: int = 3,
    min_calls: int = 15,
    limit: int = 15,
    log_dir: Path | None = None,
    sites_dir: Path | str | None = None,
    base_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Rank repeated browser hosts from perf-*.jsonl and recommend project-local vs global skill destinations."""
    events = load_perf_events(days=days, log_dir=log_dir)
    proj_state = _load_projects_state(base_dir)
    proj_paths: dict[str, str] = proj_state.get("projects") or {}
    host_projects_state: dict[str, dict[str, int]] = proj_state.get("host_projects") or {}

    adapters_by_dom = {normalize_domain(a.get("domain")): a for a in list_adapters(sites_dir=sites_dir)}

    by_host: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "ms": 0.0, "tokens": 0, "errors": 0, "sessions": set(), "projects": Counter()}
    )

    for ev in events:
        if ev.get("surface") != "web":
            continue
        tgt = str(ev.get("target") or "").strip()
        if not tgt or tgt in ("about:blank", "*", "<redacted-url>") or tgt.startswith("file://"):
            continue
        dom = normalize_domain(tgt)
        if not dom or dom in ("localhost", "127.0.0.1", "::1"):
            continue
        bucket = by_host[dom]
        bucket["calls"] += 1
        tm = ev.get("timings_ms") if isinstance(ev.get("timings_ms"), dict) else {}
        bucket["ms"] += float(tm.get("total") or 0.0)
        bucket["tokens"] += int(ev.get("est_tokens") or 0)
        bucket["errors"] += int(ev.get("error_count") or 0)
        if ev.get("session"):
            bucket["sessions"].add(str(ev["session"]))
        if ev.get("project"):
            bucket["projects"][str(ev["project"])] += 1

    candidates: list[dict[str, Any]] = []
    for dom, d in by_host.items():
        sess_count = len(d["sessions"])
        calls = int(d["calls"])
        if calls < min_calls and sess_count < min_sessions:
            continue
        proj_counts: Counter[str] = Counter(d["projects"])
        for pname, cnt in (host_projects_state.get(dom) or {}).items():
            if pname not in proj_counts:
                proj_counts[pname] = int(cnt)

        dominant_project: str | None = None
        dominant_project_path: str | None = None
        total_proj_hits = sum(proj_counts.values())
        if total_proj_hits > 0:
            top_name, top_hits = proj_counts.most_common(1)[0]
            cand_path = proj_paths.get(top_name)
            if (
                (top_hits / total_proj_hits) >= 0.65
                and cand_path
                and not is_non_workspace_path(cand_path)
                and Path(cand_path).expanduser().is_dir()
            ):
                dominant_project = top_name
                dominant_project_path = cand_path

        slug = site_slug(dom)
        scope = "project" if dominant_project_path else "global"
        rec_dir = (
            str(Path(dominant_project_path) / ".agents" / "skills" / f"site-{slug}")
            if dominant_project_path
            else str(Path.home() / ".agents" / "skills" / f"site-{slug}")
        )
        skill_exists, skill_path = _skill_exists_at(slug, dominant_project_path)
        adapter = adapters_by_dom.get(dom)
        adapter_actions = sorted((adapter.get("actions") or {}).keys()) if adapter else []

        wall_sec = round(d["ms"] / 1000.0, 1)
        err_rate = d["errors"] / max(calls, 1)
        roi_score = round((max(sess_count, 1) * max(d["tokens"], 500) * (1.0 + err_rate)) / 1000.0, 1)
        if adapter_actions:
            roi_score = round(roi_score * 0.4, 1)

        approve_cmd = (
            f'fmu headlessify skill {dom} --project "{dominant_project_path}"'
            if dominant_project_path
            else f"fmu headlessify skill {dom} --global"
        )
        candidates.append(
            {
                "domain": dom,
                "site": slug,
                "calls": calls,
                "sessions": sess_count,
                "wall_sec": wall_sec,
                "est_tokens": int(d["tokens"]),
                "errors": int(d["errors"]),
                "roi_score": roi_score,
                "sensitive": is_sensitive_host(dom),
                "tier0_hint": TIER0_HINTS.get(dom),
                "has_adapter": bool(adapter_actions),
                "adapter_actions": adapter_actions,
                "skill_exists": skill_exists,
                "skill_path": skill_path,
                "recommended_skill_scope": scope,
                "dominant_project": dominant_project,
                "recommended_skill_dir": rec_dir,
                "approve_skill_command": approve_cmd,
            }
        )

    candidates.sort(key=lambda c: (-float(c["roi_score"]), -int(c["calls"])))
    return candidates[:limit]


def format_suggest_report(candidates: list[dict[str, Any]], *, days: int = 14) -> str:
    if not candidates:
        return f"# fmu-headlessify suggest window={days}d candidates=0\nNo repeated high-cost browser hosts found."
    lines = [
        f"# fmu-headlessify suggest window={days}d candidates={len(candidates)}",
        "# Note: Read-only adapters auto-learn into ~/.fmu/sites/. Skills are NEVER created automatically; ask the user first.",
    ]
    for c in candidates:
        status = f"adapter=[{','.join(c['adapter_actions'][:4])}]" if c["has_adapter"] else "adapter=none"
        skill_tag = "skill=installed" if c["skill_exists"] else f"suggest_skill={c['recommended_skill_scope']}:{c['recommended_skill_dir']}"
        t0 = f" tier0={c['tier0_hint']['tool']}" if c.get("tier0_hint") else ""
        sens = " [sensitive:manual-only]" if c.get("sensitive") else ""
        lines.append(
            f"- {c['domain']}: calls={c['calls']} sess={c['sessions']} sec={c['wall_sec']}s "
            f"tokens={c['est_tokens']} err={c['errors']} {status} {skill_tag}{t0}{sens}"
        )
        if not c["skill_exists"]:
            lines.append(f"  approve: {c['approve_skill_command']}")
    return "\n".join(lines)


def maybe_skill_suggestion_notice(
    host_or_url: str,
    *,
    project_path: str | None = None,
    min_sessions: int = 3,
    log_dir: Path | None = None,
    sites_dir: Path | str | None = None,
    base_dir: Path | str | None = None,
) -> str | None:
    """Return a throttled 1-line skill suggestion notice for repeated sites (never auto-creates skills)."""
    dom = normalize_domain(host_or_url)
    if not dom or is_sensitive_host(dom):
        return None
    slug = site_slug(dom)
    exists, _ = _skill_exists_at(slug, project_path)
    if exists:
        return None

    npath = _notices_state_path(base_dir)
    now = time.time()
    notices: dict[str, float] = {}
    if npath.is_file():
        try:
            loaded = json.loads(npath.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                notices = {str(k): float(v) for k, v in loaded.items()}
        except (OSError, ValueError):
            pass
    if now - notices.get(dom, 0.0) < SKILL_NOTICE_COOLDOWN_SEC:
        return None

    cands = suggest_headlessify_candidates(
        days=14, min_sessions=min_sessions, min_calls=12, limit=30,
        log_dir=log_dir, sites_dir=sites_dir, base_dir=base_dir,
    )
    hit = next((c for c in cands if c["domain"] == dom and not c["skill_exists"]), None)
    if not hit:
        return None

    notices[dom] = now
    try:
        _write_private_text(npath, json.dumps(notices, indent=2))
    except OSError:
        pass

    dest = (
        str(Path(project_path) / ".agents" / "skills" / f"site-{slug}")
        if project_path
        else hit["recommended_skill_dir"]
    )
    return (
        f'# headlessify_skill_suggest domain="{dom}" sessions={hit["sessions"]} calls={hit["calls"]} '
        f'tokens={hit["est_tokens"]} dest="{dest}" '
        f'(ask user before running: fmu headlessify skill {dom} --dest "{dest}")'
    )


def scaffold_site_skill(
    site_or_domain: str,
    *,
    dest_dir: Path | str | None = None,
    project_dir: Path | str | None = None,
    is_global: bool = False,
    skill_name: str | None = None,
    dry_run: bool = False,
    sites_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Generate a portable, secret-free Agent Skill (`SKILL.md` + `adapter.yaml` + `scripts/run.py`) after user approval."""
    adapter = load_adapter(site_or_domain, sites_dir=sites_dir)
    if not adapter:
        raise ValueError(
            f"No site adapter found for '{site_or_domain}'. Capture or probe it first via `fmu headlessify probe {site_or_domain}` or `fmu headlessify watch`."
        )
    clean_adapter = {k: v for k, v in adapter.items() if not str(k).startswith("_")}
    violations = audit_adapter_for_secrets(clean_adapter)
    if violations:
        raise ValueError("Refusing to scaffold skill; adapter failed secret audit: " + "; ".join(violations[:5]))

    dom = str(clean_adapter["domain"])
    slug = site_slug(dom)
    final_skill_name = re.sub(r"[^a-z0-9-]+", "-", str(skill_name or f"site-{slug}").lower()).strip("-") or f"site-{slug}"

    if dest_dir is not None:
        target_dir = Path(dest_dir).expanduser().resolve()
    elif project_dir is not None:
        target_dir = Path(project_dir).expanduser().resolve() / ".agents" / "skills" / final_skill_name
    elif is_global:
        target_dir = Path.home() / ".agents" / "skills" / final_skill_name
    else:
        raise ValueError("Specify --dest <dir>, --project <project-dir>, or --global to confirm where to place the skill.")

    actions = clean_adapter.get("actions") or {}
    read_actions = [k for k, v in actions.items() if isinstance(v, dict) and str(v.get("side_effect") or "read") == "read"]
    write_actions = [k for k, v in actions.items() if isinstance(v, dict) and str(v.get("side_effect") or "read") != "read"]

    action_rows = []
    for aname, aspec in sorted(actions.items()):
        if not isinstance(aspec, dict):
            continue
        tier = aspec.get("tier", "http")
        se = aspec.get("side_effect", "read")
        arg_keys = ", ".join(f"`--{k}`" for k in (aspec.get("args") or {}).keys()) or "none"
        desc = str(aspec.get("description") or "").replace("|", "\\|")
        action_rows.append(f"| `{aname}` | `{tier}` | `{se}` | {arg_keys} | {desc} |")

    write_rule = (
        "\n- **Write confirmation gate:** Actions marked `write` (`" + "`, `".join(write_actions) + "`) "
        "always run a dry-run preview first. Show the exact payload to the user and pass `--confirm-write` only after explicit approval.\n"
        if write_actions
        else ""
    )

    skill_md = (
        f"---\n"
        f"name: {final_skill_name}\n"
        f"description: Headless-first workflow for {dom} via Faster Mac Use (`fmu site {slug}`) with automatic drift fallback to Chrome.\n"
        f"---\n\n"
        f"# {dom} (Headlessified Workflow)\n\n"
        f"Use the verified headless adapter for `{dom}` instead of driving browser DOM clicks.\n\n"
        f"## Quick commands\n\n"
        f"```bash\n"
        f"# Run a verified read action (zero browser DOM overhead)\n"
        f"python3 scripts/run.py {read_actions[0] if read_actions else '<action>'} --json\n\n"
        f"# Or directly via fmu\n"
        f"fmu site {slug} {read_actions[0] if read_actions else '<action>'} --json\n"
        f"```\n\n"
        f"## Available actions\n\n"
        f"| Action | Tier | Side Effect | Args | Description |\n"
        f"| :--- | :--- | :--- | :--- | :--- |\n"
        + ("\n".join(action_rows) if action_rows else "| *(none)* | - | - | - | - |")
        + "\n\n## Rules & fallback\n\n"
        f"- **Fast path first:** Prefer `fmu site {slug} <action>` (or `cua.runSite(\"{slug}\", ...)` inside `cua` REPL) before opening a browser tab.\n"
        f"- **Never hardcode credentials:** Auth stays inside your live Chrome session (T2/T3) or OS Keychain (T1).{write_rule}"
        f"- **On `DRIFT_DETECTED`:** Fall back to `fmu` browser mode to finish the user's task, then refresh the adapter with `fmu headlessify heal {dom}`.\n"
    )

    adapter_ext = "adapter.yaml"
    adapter_text = _dump_adapter_text(clean_adapter)

    run_py = (
        "#!/usr/bin/env python3\n"
        f'"""Thin runner for the headlessified {dom} skill (delegates to fmu site)."""\n\n'
        "import os\n"
        "from pathlib import Path\n"
        "import shutil\n"
        "import sys\n\n"
        f'SITE = "{slug}"\n'
        f'ADAPTER = Path(__file__).resolve().parents[1] / "{adapter_ext}"\n\n'
        "def main() -> int:\n"
        '    fmu_bin = shutil.which("fmu") or "fmu"\n'
        "    if len(sys.argv) < 2:\n"
        '        sys.stderr.write(f"Usage: {sys.argv[0]} <action> [--arg val] [--json] [--confirm-write]\\n")\n'
        "        return 2\n"
        '    cmd = [fmu_bin, "site", "run", SITE, *sys.argv[1:]]\n'
        "    if ADAPTER.is_file():\n"
        '        cmd.extend(["--adapter", str(ADAPTER)])\n'
        "    os.execvp(fmu_bin, cmd)\n"
        "    return 0\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n"
    )

    planned_files = {
        str(target_dir / "SKILL.md"): skill_md,
        str(target_dir / adapter_ext): adapter_text,
        str(target_dir / "scripts" / "run.py"): run_py,
    }
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "skill_name": final_skill_name,
            "domain": dom,
            "target_dir": str(target_dir),
            "files": list(planned_files.keys()),
        }

    (target_dir / "scripts").mkdir(parents=True, exist_ok=True)
    for fpath, content in planned_files.items():
        p = Path(fpath)
        p.write_text(content, encoding="utf-8")
        if p.name == "run.py":
            p.chmod(0o755)

    return {
        "ok": True,
        "dry_run": False,
        "skill_name": final_skill_name,
        "domain": dom,
        "target_dir": str(target_dir),
        "files": list(planned_files.keys()),
    }


class AutoHeadlessifier:
    """Non-blocking background learner that automatically verifies and saves read-only JSON site adapters.

    Strictly read-only (GET 200 JSON), skips sensitive hosts, probes only tab-less T1/T2 tiers,
    audits for zero secrets before writing to `~/.fmu/sites/`, and NEVER creates skills automatically.
    """

    def __init__(
        self,
        *,
        bg_fetch_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        sites_dir: Path | str | None = None,
        enabled: bool | None = None,
        min_hits: int = 1,
        skip_tier0: bool = True,
    ) -> None:
        if enabled is None:
            env_val = os.environ.get("FMU_AUTO_HEADLESSIFY", "1").strip().lower()
            enabled = env_val not in ("0", "false", "off", "no")
        self.enabled = bool(enabled)
        self._bg_fetch_fn = bg_fetch_fn
        self._sites_dir = sites_dir
        self._min_hits = max(1, int(min_hits))
        self._skip_tier0 = bool(skip_tier0)
        self._queue: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        self._seen_at: dict[tuple[str, str], float] = {}
        self._host_hits: Counter[str] = Counter()
        self._lock = threading.Lock()
        self._started = False

    def _ensure_worker(self) -> None:
        if self._started:
            return
        with self._lock:
            if not self._started:
                t = threading.Thread(target=self._worker_loop, name="fmu-auto-headlessify", daemon=True)
                t.start()
                self._started = True

    def on_json_endpoint_hint(
        self,
        url: str,
        *,
        method: str = "GET",
        status: int = 200,
        mime_type: str = "application/json",
        page_url: str | None = None,
    ) -> bool:
        """O(1) non-blocking intake called from MV3/Playwright passive network listeners."""
        if not self.enabled:
            return False
        if str(method).upper() != "GET" or int(status) != 200:
            return False
        if "json" not in str(mime_type or "").lower():
            return False
        # Fail closed on missing or cross-site page_url so third-party widgets/trackers never pollute ~/.fmu/sites/
        if not page_url or not str(page_url).startswith(("http://", "https://")) or not is_same_site(url, page_url):
            return False
        if is_noise_request(url, method="GET", mime_type=mime_type, resource_type="fetch"):
            return False
        parsed = urlparse(url)
        dom = normalize_domain(parsed.hostname)
        if not dom or is_sensitive_host(dom, parsed.path):
            return False
        if self._skip_tier0 and dom in TIER0_HINTS:
            return False
        if any(dom.startswith(pref) for pref in _AUTO_NOISE_HOST_PREFIXES):
            return False
        low_path = (parsed.path or "").lower()
        if "/_next/data/" in low_path:
            return False
        if _PCT_ENCODED_RE.search(parsed.path or ""):
            return False
        if any(len(seg) > 40 and seg.count("-") >= 3 for seg in (parsed.path or "").split("/")):
            return False
        if any(w in low_path for w in _AUTO_NOISE_PATH_WORDS):
            return False
        for qk, qv in parse_qsl(parsed.query, keep_blank_values=True):
            if qk.lower() in _CACHE_BUST_QUERY_KEYS and _EPOCH_TS_RE.fullmatch(qv.strip()):
                continue
            if (
                qk in _PAGE_SIGNER_QUERY_KEYS
                or _is_sensitive_query_key(qk)
                or _looks_like_secret_value(qv)
                or _is_opaque_blob_value(qv)
                or len(qv) > 200
            ):
                return False
        path_tpl, _ = _normalize_path_template(parsed.path)
        key = (dom, path_tpl)
        now = time.monotonic()
        with self._lock:
            self._host_hits[dom] += 1
            if self._host_hits[dom] < self._min_hits:
                return False
            last = self._seen_at.get(key)
            if last is not None and (now - last) < AUTO_PROBE_COOLDOWN_SEC:
                return False
            self._seen_at[key] = now
        self._ensure_worker()
        self._queue.put_nowait({"url": url, "domain": dom, "path_tpl": path_tpl, "mime_type": mime_type})
        return True

    def process_hint_sync(self, hint: dict[str, Any]) -> dict[str, Any] | None:
        dom = str(hint.get("domain") or "")
        url = str(hint.get("url") or "")
        if not dom or not url:
            return None
        existing = load_adapter(dom, sites_dir=self._sites_dir)
        if existing:
            # Never auto-pollute hand-curated/probed adapters with background page XHRs
            if existing.get("auto_learned") is False:
                return None
            if len(existing.get("actions") or {}) >= AUTO_MAX_ACTIONS_PER_SITE:
                return None

        synth = synthesize_actions_from_trace(
            [{"url": url, "method": "GET", "status": 200, "mime_type": hint.get("mime_type", "application/json"), "resource_type": "fetch"}],
            allow_sensitive=False,
        )
        site_spec = synth.get(dom)
        if not site_spec or not site_spec.get("actions"):
            return None
        action_name, cand_action = next(iter(site_spec["actions"].items()))
        if any(w in action_name for w in _AUTO_NOISE_PATH_WORDS):
            return None

        if existing:
            for ex_act in (existing.get("actions") or {}).values():
                if isinstance(ex_act, dict) and (ex_act.get("request") or {}).get("url") == (cand_action.get("request") or {}).get("url"):
                    if ex_act.get("verified"):
                        return None

        # Only probe tab-less T1/T2 tiers in background auto-mode (0 tabs opened, 0 focus intrusion)
        probe_res = probe_and_verify_action(
            dom,
            cand_action,
            bg_fetch_fn=self._bg_fetch_fn,
            tab_fetch_fn=None,
            allow_write=False,
        )
        if not probe_res.get("ok"):
            return None

        verified_action = probe_res["action"]
        # Quality gate: skip tiny scalar feature-flag/IP/status pings; require a list of items or rich structured data
        ext = verified_action.get("extract") or {}
        ctr = verified_action.get("contract") or {}
        bench = verified_action.get("bench") or {}
        has_items = bool(ext.get("items")) and int(ctr.get("min_items") or 0) >= 1
        has_rich_obj = int(bench.get("raw_chars") or 0) >= 400 and len(ext.get("fields") or []) >= 3
        if not (has_items or has_rich_obj):
            return None
        if int(bench.get("projected_tokens") or 0) > AUTO_MAX_PROJECTED_TOKENS:
            return None

        verified_action["auto_learned"] = True
        site_spec["auto_learned"] = True
        site_spec["actions"] = {action_name: verified_action}
        try:
            saved_path = save_adapter(site_spec, sites_dir=self._sites_dir, merge=True)
            record_perf_event(
                {
                    "surface": "headlessify",
                    "bridge": str(probe_res["tier"]),
                    "target": f"{dom}/{action_name}",
                    "ops": ["auto_learn"],
                    "est_tokens": int((verified_action.get("bench") or {}).get("projected_tokens") or 0),
                    "timings_ms": {"total": float((verified_action.get("bench") or {}).get("ms") or 0.0)},
                }
            )
            return {"domain": dom, "action": action_name, "tier": probe_res["tier"], "path": str(saved_path)}
        except ValueError:
            return None

    def _worker_loop(self) -> None:
        while True:
            hint = self._queue.get()
            try:
                self.process_hint_sync(hint)
            except (OSError, RuntimeError, ValueError):
                continue
