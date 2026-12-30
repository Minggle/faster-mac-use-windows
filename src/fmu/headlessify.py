# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Automatic browser-to-headless distillation, 5-tier site adapter runner, and Site2CLI guidance.

Core invariants:
- Turning read-only endpoints headless (`~/.fmu/sites/<domain>.yaml`) happens automatically when safe.
- Write actions (`side_effect: "write"`) are never auto-probed and always require explicit confirmation.
- Generated adapters are secret-scrubbed and validated before save/export/import.
"""

from __future__ import annotations

from collections import Counter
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
import secrets
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

import yaml  # type: ignore[import-untyped]

from fmu.telemetry import (
    _BEARER_TOKEN_RE,
    _SECRET_TOKEN_RE,
    _is_luhn_payment_card,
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
        sess = _CURL_CFFI_MOD.Session(impersonate="chrome", discard_cookies=True)
        _CURL_LOCAL.session = sess
    return sess


ADAPTER_SCHEMA_VERSION = 1
DEFAULT_MAX_FETCH_BYTES = 2 * 1024 * 1024
DEFAULT_RATE_LIMIT_MS = 350
AUTO_PROBE_COOLDOWN_SEC = 600.0
AUTO_MAX_ACTIONS_PER_SITE = 6
AUTO_MAX_PROJECTED_TOKENS = 3000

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
    "/analytics",
    "/metrics",
    "/log/report",
    "/logging/",
    "/consent",
    "/cookie_info",
    "/cookiebot",
    "client_offers",
    "signup_2",
    "kaizen/experiments",
    "/experiments/",
    "/offers/",
    "/ab_test",
    "/abtest",
    "/feature_flags",
    "/feature-flags",
    "/events/track",
    "/rum/",
    "/vitals",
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
    "client_offers",
    "signup_2",
    "experiments",
    "telemetry",
    "analytics",
    "metrics",
    "feature_flag",
    "ab_test",
    "upsell",
    "promo_banner",
    "marketing",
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
_STANDIN_RE = re.compile(r"hidden_[a-z0-9_]+_[0-9a-f]{10}")
_SCAN_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer_literal", re.compile(r"\bBearer\s+(?!\{\{|hidden_)[A-Za-z0-9._~+/=-]{16,}")),
    ("cookie_literal", re.compile(r"(?im)^cookie:\s*(?!\{\{|hidden_)\S+=\S+")),
)


def reads_as_credential(key: str, value: str) -> bool:
    """Linear-time heuristic detecting plaintext credential literals while allowing templates & hidden_* stand-ins."""
    v = str(value or "").strip()
    if not v or _TEMPLATE_VAR_RE.fullmatch(v) or _STANDIN_RE.fullmatch(v):
        return False
    kl = str(key or "").lower()
    if any(tok in kl for tok in ("token", "secret", "password", "passwd", "api_key", "apikey", "cookie", "auth", "session")):
        if len(v) >= 12 and not v.startswith(("http://", "https://", "/")):
            return True
    return False


def scan_for_secrets(text: str) -> list[dict[str, str]]:
    """Post-generation linear-time secret scanner for adapters, SDKs, HARs, and logs."""
    findings: list[dict[str, str]] = []
    if not text:
        return findings
    for kind, pat in _SCAN_SECRET_PATTERNS:
        for m in pat.finditer(text):
            sample = m.group(0)
            if _STANDIN_RE.search(sample):
                continue
            findings.append({"kind": kind, "preview": sample[:12] + "…"})
    return findings


def scan_output_dir(directory: Path | str) -> list[dict[str, str]]:
    """Scan all generated text files in a directory for leaked credentials."""
    root = Path(directory).expanduser()
    findings: list[dict[str, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() in (".png", ".jpg", ".webp", ".gif", ".wasm", ".bin"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for hit in scan_for_secrets(text):
            findings.append({"file": str(path), **hit})
    return findings


class CredentialHider:
    """Deterministic zero-plaintext credential stand-in mapper (`hidden_<kind>_<10hex>`).

    Identical plaintext values map to the exact same stand-in across requests so models and
    data-flow analyzers can trace token propagation without ever seeing plaintext secrets.
    """

    def __init__(self, *, salt: bytes | None = None) -> None:
        self._salt = salt if salt is not None else secrets.token_bytes(16)
        self.vault: dict[str, str] = {}
        self._reverse: dict[str, str] = {}

    def hide(self, value: str, *, kind: str = "secret") -> str:
        raw = str(value or "")
        if not raw or _STANDIN_RE.fullmatch(raw) or _TEMPLATE_VAR_RE.fullmatch(raw):
            return raw
        existing = self._reverse.get(raw)
        if existing is not None:
            return existing
        safe_kind = re.sub(r"[^a-z0-9]+", "_", kind.lower()).strip("_") or "secret"
        digest = hashlib.sha256(self._salt + raw.encode("utf-8")).hexdigest()[:10]
        standin = f"hidden_{safe_kind}_{digest}"
        self._reverse[raw] = standin
        self.vault[standin] = raw
        return standin

    def hide_network_event(self, event: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(event)
        headers = out.get("request_headers") or out.get("headers")
        if isinstance(headers, dict):
            masked_h: dict[str, str] = {}
            for hk, hv in headers.items():
                kl = str(hk).lower()
                if kl == "cookie":
                    pairs = []
                    for ck, cv in _parse_cookie_header(str(hv)).items():
                        pairs.append(f"{ck}={self.hide(cv, kind=f'cookie_{ck}')}")
                    masked_h[hk] = "; ".join(pairs)
                elif kl in _SECRET_HEADER_NAMES:
                    s = str(hv)
                    if " " in s and kl == "authorization":
                        scheme, tok = s.split(" ", 1)
                        masked_h[hk] = f"{scheme} {self.hide(tok.strip(), kind=scheme.lower())}"
                    else:
                        masked_h[hk] = self.hide(s, kind=kl)
                else:
                    masked_h[hk] = str(hv)
            if "request_headers" in out:
                out["request_headers"] = masked_h
            else:
                out["headers"] = masked_h
        for body_key in ("request_body", "response_json"):
            if out.get(body_key) is not None:
                out[body_key] = self._hide_obj(out[body_key])
        return out

    def _hide_obj(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                k: (
                    self.hide(v, kind=str(k))
                    if isinstance(v, str) and (reads_as_credential(str(k), v) or _looks_like_secret_value(v))
                    else self._hide_obj(v)
                )
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [self._hide_obj(x) for x in obj]
        if isinstance(obj, str) and _looks_like_secret_value(obj):
            return self.hide(obj, kind="token")
        return obj

    def hide_har(self, har: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(har)
        for entry in (out.get("log") or {}).get("entries") or []:
            req = entry.get("request") or {}
            for hdr in req.get("headers") or []:
                kl = str(hdr.get("name") or "").lower()
                val = str(hdr.get("value") or "")
                if kl == "cookie":
                    hdr["value"] = "; ".join(
                        f"{ck}={self.hide(cv, kind=f'cookie_{ck}')}"
                        for ck, cv in _parse_cookie_header(val).items()
                    )
                elif kl in _SECRET_HEADER_NAMES:
                    hdr["value"] = self.hide(val, kind=kl)
            post_data = req.get("postData") or {}
            if isinstance(post_data.get("text"), str) and post_data["text"].strip().startswith("{"):
                try:
                    parsed = json.loads(post_data["text"])
                    post_data["text"] = json.dumps(self._hide_obj(parsed), ensure_ascii=False)
                except ValueError:
                    pass
        return out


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
    stripped = val.strip()
    if _TEMPLATE_VAR_RE.fullmatch(stripped) or _STANDIN_RE.fullmatch(stripped):
        return None
    scanned = scan_for_secrets(val)
    if scanned:
        return scanned[0]["kind"]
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
                if k_low.startswith("_"):
                    continue  # loader metadata such as _path is local bookkeeping, never adapter content
                if k_low == "cookie" and ".bindings[" in trail and "header" in obj:
                    continue  # descriptor references a cookie name, never its value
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
        "ms": event.get("ms", event.get("duration_ms")),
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

        _ident_key_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

        def _find_list(obj: Any, prefix: str, depth: int = 0) -> None:
            nonlocal best_path, best_list, best_score
            if depth > 3 or not isinstance(obj, dict):
                return
            for k, v in obj.items():
                if not isinstance(k, str) or not _ident_key_re.fullmatch(k):
                    continue
                p = f"{prefix}.{k}" if prefix else k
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
            from fmu.site_extract import infer_fields

            inferred = infer_fields(payload)
            if inferred["items_path"]:
                extract["items"] = inferred["items_path"]
            extract["fields"] = inferred["selected_fields"] or _pick_fields(payload)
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
            if key in args:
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

    target = _resolve_dotted(payload, items_path[:-2] if items_path.endswith("{}") else items_path) if items_path else payload
    if items_path.endswith("{}") and isinstance(target, dict):
        target = list(target.values())
    if isinstance(target, list):
        sliced = target[:limit] if (limit is not None and limit > 0) else target
        if not fields:
            return sliced
        return [_project_dict(row) if isinstance(row, dict) else row for row in sliced]
    if isinstance(target, dict) and fields:
        return _project_dict(target)
    return target


def cap_site_output(data: Any, max_chars: int = 16000) -> tuple[Any, bool]:
    """Keep structured Site2CLI responses compact while retaining complete rows.

    Passing `max_chars <= 0` disables truncation and returns `(data, False)`.
    """
    if max_chars is not None and int(max_chars) <= 0:
        return data, False
    limit = max(1024, int(max_chars))
    encoded = json.dumps(data, ensure_ascii=False)
    if len(encoded) <= limit:
        return data, False
    if isinstance(data, list):
        kept: list[Any] = []
        used = 2  # []
        for row in data:
            row_len = len(json.dumps(row, ensure_ascii=False))
            sep = 2 if kept else 0
            if used + sep + row_len > limit:
                break
            kept.append(row)
            used += sep + row_len
        if kept:
            return kept, len(kept) != len(data)
        if data:
            first = data[0]
            if isinstance(first, dict):
                budget = max(64, (limit - 64) // max(len(first), 1))
                compact_row = {
                    k: (v[:budget] + "…" if isinstance(v, str) and len(v) > budget else v)
                    for k, v in first.items()
                }
                if len(json.dumps([compact_row], ensure_ascii=False)) <= limit:
                    return [compact_row], True
            return encoded[:limit], True
        return [], False
    if isinstance(data, str):
        return data[:limit], True
    return encoded[:limit], True


def select_default_read_action(adapter: dict[str, Any]) -> str | None:
    """Pick the best verified read-only action (GET or GraphQL query) for one-call reads."""
    actions = adapter.get("actions")
    if not isinstance(actions, dict) or not actions:
        return None
    scored: list[tuple[int, str]] = []
    for name, spec in actions.items():
        if not isinstance(spec, dict) or str(spec.get("side_effect") or "read").lower() != "read":
            continue
        req = spec.get("request") if isinstance(spec.get("request"), dict) else {}
        method = str(req.get("method") or "GET").upper()
        body = req.get("body") if isinstance(req.get("body"), dict) else {}
        is_gql = bool(body.get("operationName") or body.get("query"))
        required_args = [
            k for k, v in (spec.get("args") or {}).items()
            if isinstance(v, dict) and v.get("required") and v.get("default") is None
        ]
        score = 0
        if spec.get("verified"):
            score += 4
        if method == "GET" or is_gql:
            score += 2
        if not required_args:
            score += 3
        scored.append((-score, str(name)))
    if not scored:
        return None
    scored.sort()
    return scored[0][1]


def diff_contract(
    status: int,
    payload: Any,
    contract: dict[str, Any] | None,
    *,
    content_type: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Return a structured contract diff on drift without leaking raw response rows."""
    c = contract or {}
    expected_status = int(c.get("status") or 200)
    expected_ct = str(c.get("content_type") or "json")
    actual_ct = content_type.split(";")[0].strip().lower() if content_type else ("json" if payload is not None else "unknown")
    missing_keys = [
        str(k) for k in (c.get("required_keys") or [])
        if _resolve_dotted(payload, str(k)) is None
    ]
    actual_shape = compute_shape_hash(payload) if payload is not None else None
    diff: dict[str, Any] = {
        "expected_status": expected_status,
        "actual_status": int(status),
        "expected_content_type": expected_ct,
        "actual_content_type": actual_ct,
    }
    if missing_keys:
        diff["missing_keys"] = missing_keys
    if c.get("shape_hash"):
        diff["expected_shape_hash"] = c["shape_hash"]
        diff["actual_shape_hash"] = actual_shape
    if c.get("operation_name"):
        diff["operation_name"] = c["operation_name"]
    if c.get("fingerprint"):
        diff["fingerprint"] = c["fingerprint"]
    if reason:
        diff["reason"] = reason
    return diff


_GQL_AUTH_CODES = frozenset({
    "UNAUTHENTICATED",
    "FORBIDDEN",
    "UNAUTHORIZED",
    "AUTH_REQUIRED",
    "NOT_AUTHENTICATED",
    "ACCESS_DENIED",
    "SESSION_EXPIRED",
    "INVALID_TOKEN",
    "LOGIN_REQUIRED",
})


def _is_anonymous_viewer_id(val: Any) -> bool:
    if not isinstance(val, str) or not val.strip():
        return False
    s = val.strip()
    low = s.lower()
    if low in ("anon", "anonymous", "viewer:anon", "viewer:anonymous") or low.endswith((":anon", ":anonymous")):
        return True
    if 8 <= len(s) <= 64 and re.fullmatch(r"[A-Za-z0-9+/=]+", s):
        import base64

        try:
            decoded = base64.b64decode(s, validate=True).decode("utf-8", errors="strict").strip().lower()
            if decoded in ("anon", "anonymous") or decoded.endswith((":anon", ":anonymous")):
                return True
        except (ValueError, UnicodeDecodeError):
            pass
    return False


def _detect_graphql_auth_error(payload: dict[str, Any]) -> str | None:
    errors = payload.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    for err in errors:
        if isinstance(err, dict):
            ext = err.get("extensions") if isinstance(err.get("extensions"), dict) else {}
            code_tokens = [
                str(tok).upper()
                for tok in (
                    err.get("code"),
                    ext.get("code"),
                    ext.get("classification"),
                    ext.get("errorType"),
                    err.get("type"),
                )
                if tok
            ]
            for tok in code_tokens:
                if tok in _GQL_AUTH_CODES or any(c in tok for c in _GQL_AUTH_CODES):
                    msg = str(err.get("message") or tok)[:80]
                    return f"soft auth error (GraphQL {tok}: {msg})"
            msg_low = str(err.get("message") or "").lower()
            for needle in (*_SOFT_AUTH_MSG_SUBSTRS, "unauthenticated", "forbidden"):
                if needle in msg_low:
                    return f"soft auth error (GraphQL: {str(err.get('message') or needle)[:80]})"
        else:
            msg_low = str(err or "").lower()
            for needle in (*_SOFT_AUTH_MSG_SUBSTRS, "unauthenticated", "forbidden"):
                if needle in msg_low:
                    return f"soft auth error (GraphQL: {str(err)[:80]})"
    data_val = payload.get("data")
    if isinstance(data_val, dict):
        for key in ("viewer", "me", "currentUser"):
            v = data_val.get(key)
            if isinstance(v, dict) and _is_anonymous_viewer_id(v.get("id")):
                first_err = errors[0]
                err_msg = str(first_err.get("message") if isinstance(first_err, dict) else first_err)[:80]
                return f"soft auth error (GraphQL anonymous {key}: {err_msg})"
    return None


def detect_soft_api_error(payload: Any) -> str | None:
    """Detect HTTP-200 JSON auth/error envelopes (e.g. Bilibili code=-101, GraphQL errors[], or tRPC null-result) so probing escalates tiers."""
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
    gql_auth = _detect_graphql_auth_error(payload)
    if gql_auth:
        return gql_auth
    if isinstance(payload.get("errors"), list) and payload["errors"]:
        data_val = payload.get("data")
        if not data_val or (isinstance(data_val, dict) and all(v is None for v in data_val.values())):
            first_err = payload["errors"][0]
            err_msg = str(first_err.get("message") if isinstance(first_err, dict) else first_err)[:80]
            return f"soft API error (errors={err_msg})"
    has_data = bool(payload.get("data"))
    if not has_data and len(payload) <= 5:
        combined = " ".join(
            str(payload.get(k) or "") for k in ("message", "msg", "error", "detail", "reason")
        ).lower()
        for needle in _SOFT_AUTH_MSG_SUBSTRS:
            if needle in combined:
                return f"soft auth error ({needle})"
    return None


_ATOM_NS = {"a": "http://www.w3.org/2005/Atom", "os": "http://a9.com/-/spec/opensearch/1.1/"}


def atom_to_json(text: str) -> dict[str, Any] | None:
    """Project an Atom feed (arXiv API) into JSON so XML sources use the same extract/contract path."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        return None

    def _text(node: ET.Element, path: str) -> str:
        found = node.find(path, _ATOM_NS)
        return _WS_RE.sub(" ", found.text or "").strip() if found is not None else ""

    entries = []
    for entry in root.findall("a:entry", _ATOM_NS):
        links = {link.get("rel") or "alternate": link.get("href") for link in entry.findall("a:link", _ATOM_NS)}
        primary = entry.find("{http://arxiv.org/schemas/atom}primary_category")
        entries.append({
            "id": _text(entry, "a:id"),
            "title": _text(entry, "a:title"),
            "summary": _text(entry, "a:summary"),
            "published": _text(entry, "a:published"),
            "updated": _text(entry, "a:updated"),
            "authors": [_text(author, "a:name") for author in entry.findall("a:author", _ATOM_NS)],
            "link": links.get("alternate"),
            "pdf": links.get("related"),
            "category": primary.get("term") if primary is not None else None,
        })
    total = root.find("os:totalResults", _ATOM_NS)
    return {"total_results": int(total.text) if total is not None and total.text else len(entries), "entries": entries}


def verify_contract(status: int, payload: Any, contract: dict[str, Any] | None) -> tuple[bool, str]:
    if not contract:
        if not (200 <= status < 300):
            return False, f"HTTP {status}"
        soft_err = detect_soft_api_error(payload)
        return (soft_err is None), (soft_err or "")
    expected_status = int(contract.get("status") or 200)
    if status != expected_status:
        return False, f"expected HTTP {expected_status}, got {status}"
    if contract.get("content_type") in ("json", "atom") and payload is None:
        return False, f"expected {contract['content_type'].upper()} payload, got non-{contract['content_type'].upper()}"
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
    baseline_shape = contract.get("shape_baseline")
    if isinstance(baseline_shape, dict) and payload is not None:
        from fmu.site_classify import compare_shapes, shape_of

        cur_shape = shape_of(payload, items_path=baseline_shape.get("list_path"))
        regressions = compare_shapes(baseline_shape, cur_shape)
        if regressions:
            return False, "Silent structural quality degradation: " + "; ".join(r["message"] for r in regressions[:3])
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
            if "json" in ct.lower() or text.lstrip().startswith(("{", "[", ")]}'", "for (", "while(")):
                from fmu.site_extract import parse_json_text

                parsed_json = parse_json_text(text)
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
        except _CURL_CFFI_MOD.RequestsError as exc:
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
            if "json" in ct.lower() or text.lstrip().startswith(("{", "[", ")]}'", "for (", "while(")):
                from fmu.site_extract import parse_json_text

                parsed_json = parse_json_text(text)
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
    slots = req.get("slots")
    if isinstance(slots, list) and slots:
        from fmu import site_codec

        view: dict[str, Any] = {
            "url": str(req.get("url") or ""),
            "headers": {str(k): str(v) for k, v in (req.get("headers") or {}).items() if v is not None},
            "body": copy.deepcopy(req.get("body")),
        }
        for slot in slots:
            path = slot.get("path")
            if not path:
                continue
            if slot.get("omit"):
                try:
                    view = site_codec.set_at(view, path, None, omit=True)
                except site_codec.StepPathError:
                    pass
                continue
            if slot.get("gen"):
                gen_kind = str(slot["gen"])
                if gen_kind == "uuid":
                    gen_val: Any = str(uuid.uuid4())
                elif gen_kind == "timestamp_ms":
                    gen_val = str(int(time.time() * 1000))
                elif gen_kind == "timestamp_s":
                    gen_val = str(int(time.time()))
                else:
                    gen_val = secrets.token_hex(12)
                view = site_codec.set_at(view, path, gen_val)
                continue
            arg_key = slot.get("arg")
            if arg_key and arg_key in merged_args and merged_args[arg_key] is not None:
                view = site_codec.set_at(view, path, merged_args[arg_key])
        return method, view["url"], view["headers"], view["body"], merged_args

    def _sub_url_var(match: re.Match[str]) -> str:
        key = match[1]
        if key not in merged_args or merged_args[key] is None:
            raise ValueError(f"Missing required URL parameter: {key}")
        return quote(str(merged_args[key]), safe="")

    url = _TEMPLATE_VAR_RE.sub(_sub_url_var, req.get("url") or "")
    query_spec = req.get("query") or {}
    if query_spec:
        rendered_q = render_template(query_spec, merged_args)
        pairs = [(str(k), str(v).lower() if isinstance(v, bool) else str(v)) for k, v in rendered_q.items() if v is not None and not _TEMPLATE_VAR_RE.fullmatch(str(v))]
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
    backup: bool = False,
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
        existing = load_adapter(dom, sites_dir=sdir)
        if existing is None and adapter.get("_path") and Path(adapter["_path"]).is_file():
            try:
                existing = _read_adapter_cached(Path(adapter["_path"]))
            except (OSError, ValueError):
                existing = None
        if merge and existing:
            merged_actions = dict(existing.get("actions") or {})
            merged_actions.update(clean.get("actions") or {})
            clean["actions"] = merged_actions
            if existing.get("auto_learned") is False:
                clean["auto_learned"] = False

        if merge and existing and audit_adapter_for_secrets(clean):
            raise ValueError("Merged adapter failed secret audit")
        prev_path = (
            Path(existing["_path"])
            if existing and existing.get("_path") and Path(existing["_path"]).is_file()
            else (dest if dest.is_file() else None)
        )
        if backup and prev_path is not None:
            if prev_path.suffix.lower() == ".json" and existing is not None:
                prev_clean = {k: v for k, v in existing.items() if not str(k).startswith("_")}
                bak_text = _dump_adapter_text(prev_clean)
            else:
                bak_text = prev_path.read_text(encoding="utf-8")
            _write_private_text(dest.with_suffix(".yaml.bak"), bak_text)
        _write_private_text(dest, _dump_adapter_text(clean))
        if (
            prev_path is not None
            and prev_path.resolve() != dest.resolve()
            and prev_path.parent.resolve() == sdir.resolve()
        ):
            prev_path.unlink(missing_ok=True)
            with _ADAPTER_CACHE_LOCK:
                _ADAPTER_CACHE.pop(str(prev_path), None)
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


def import_adapter(
    path_or_text: str | Path,
    *,
    sites_dir: Path | str | None = None,
    allow_sensitive: bool = False,
) -> Path:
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
    from fmu.site_vet import vet_adapter

    vet = vet_adapter(data, strict_pure_data=True, allow_sensitive_host=allow_sensitive)
    if not vet.ok:
        raise ValueError("Imported adapter failed security vetting: " + "; ".join(vet.violations[:4]))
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
    elif auth_kind == "chrome_session" and action.get("compiled"):
        tiers = ["mv3_fetch", "page_fetch"]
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
    pages: int = 1,
    auto_heal: bool = False,
    relogin=None,
    confirm_write: bool = False,
    raw: bool = False,
    adapter_path: Path | str | None = None,
    sites_dir: Path | str | None = None,
    bg_fetch_fn=None,
    tab_fetch_fn=None,
    macro_fn=None,
    max_chars: int | None = None,
    max_age_ms: int = 0,
    changes_only: bool = False,
    watch_id: str = "",
    threshold: str = "",
    out_dir: Path | str | None = None,
) -> dict[str, Any]:
    eff_max_chars = (0 if raw else 16000) if max_chars is None else int(max_chars)
    if adapter_path:
        ap = Path(adapter_path).expanduser()
        if not ap.is_file():
            return {"ok": False, "error": f"Site adapter file not found: {ap}"}
        adapter = _read_adapter_cached(ap)
    else:
        adapter = load_adapter(site_or_domain, sites_dir=sites_dir)
    if not adapter:
        from fmu.site_registry import install_hint

        return {"ok": False, "error": f"No site adapter found for '{site_or_domain}'", "hint": install_hint(site_or_domain)}
    if not action_name or action_name == "auto":
        picked = select_default_read_action(adapter)
        if picked:
            action_name = picked
    action = adapter["actions"].get(action_name)
    if not action:
        return {"ok": False, "error": f"Unknown action '{action_name}'. Available: {', '.join(sorted(adapter['actions']))}"}
    pagination = action.get("pagination")
    read = action.get("side_effect", "read") == "read"
    if pages < 1 or (pages > 1 and (not pagination or not read)):
        return {"ok": False, "error": "Use --pages N with a paginated read action and N >= 1"}
    current = dict(args or {})
    if action.get("compiled"):
        from fmu.site_compiler import coerce_args
        current = coerce_args(action, current)

    # [4.3] Rung 0 local sealed snapshot cache hit when max_age_ms > 0
    if read and max_age_ms > 0 and not changes_only and not watch_id and pages == 1:
        from fmu.site_snapshots import get_cached_snapshot

        cached = get_cached_snapshot(adapter["site"], action_name, current, max_age_ms=max_age_ms)
        if cached is not None:
            data = cached["data"]
            capped, trunc = cap_site_output(data, eff_max_chars)
            return {
                "ok": True,
                "domain": adapter["domain"],
                "site": adapter["site"],
                "action": action_name,
                "tier": "snapshot_cache",
                "cached": True,
                "age_ms": cached["age_ms"],
                "ms": 0.5,
                "data": capped,
                "output_truncated": trunc,
                "output_limit_chars": eff_max_chars,
            }

    rows, attempts = [], []
    elapsed = 0.0
    seen = set()
    login_attempted = False
    tier = action.get("tier", "http")
    for page in range(pages):
        while True:
            result = _run_site_action_once(
                adapter, action_name, current, tier=tier, confirm_write=confirm_write, raw=raw,
                bg_fetch_fn=bg_fetch_fn, tab_fetch_fn=tab_fetch_fn, macro_fn=macro_fn,
                max_chars=eff_max_chars, out_dir=out_dir,
            )
            elapsed += result.get("ms", 0)
            if result["ok"] or not auto_heal or not read:
                break
            status = result.get("status", 0)
            if status == 404 or status == 429 or status >= 500:
                break
            if status in (401, 403) and not login_attempted and relogin and tier != "http":
                login_attempted = True
                attempts.append("L1")
                if relogin(action["request"]["url"]):
                    continue
            if tier == "http" and bg_fetch_fn:
                tier = "mv3_fetch"
            elif tier in ("http", "mv3_fetch") and tab_fetch_fn:
                tier = "page_fetch"
            else:
                break
            attempts.append("L2")
        if attempts:
            result["healing"] = attempts
        cursor = result.pop("_cursor", None)
        if not result["ok"] or pages == 1:
            if result.get("ok") and read:
                if max_age_ms > 0:
                    from fmu.site_snapshots import put_snapshot
                    put_snapshot(adapter["site"], action_name, current, result.get("data"))
                if changes_only or watch_id:
                    from fmu.site_snapshots import update_watch_baseline
                    wid = watch_id or f"{adapter['site']}_{action_name}"
                    delta = update_watch_baseline(
                        wid,
                        result.get("data"),
                        source=f"{adapter['domain']}/{action_name}",
                        threshold=threshold or None,
                    )
                    result["changes"] = delta
                    if changes_only:
                        result["data"] = delta
            return result
        data = result["data"]
        rows.extend(data if isinstance(data, list) and not raw else [data])
        if page + 1 == pages or data == []:
            break
        key = pagination["arg"]
        arg_default = ((action.get("args") or {}).get(key) or {}).get("default")
        start = current.get(key, arg_default)
        if pagination["mode"] == "cursor":
            if not cursor or cursor == start or cursor in seen:
                break
            seen.add(cursor)
            current[key] = cursor
        else:
            step = pagination.get("step", 1)
            if pagination["mode"] == "offset" and "step" not in pagination:
                step = current.get("limit", (action.get("args") or {}).get("limit", {}).get("default", len(data)))
            base = (1 if pagination["mode"] == "page" else 0) if start is None else int(start)
            current[key] = base + int(step)
    full_rows = rows
    rows, output_truncated = cap_site_output(full_rows, eff_max_chars)
    result_id = ""
    if output_truncated:
        from fmu.site_results import store_result
        result_id = store_result(full_rows, site=adapter["site"], action=action_name)["result_id"]
    result.update(
        data=rows,
        pages=page + 1,
        ms=round(elapsed, 2),
        est_tokens=max(1, (len(json.dumps(rows, ensure_ascii=False)) + 3) // 4),
        output_truncated=output_truncated,
        output_limit_chars=eff_max_chars,
    )
    if result_id:
        result["result_id"] = result_id
    return result


def _run_site_action_once(adapter, action_name, args, *, tier, confirm_write, raw,
                          bg_fetch_fn, tab_fetch_fn, macro_fn, max_chars=16000, out_dir=None):
    action = adapter["actions"][action_name]
    domain = adapter["domain"]
    side_effect = action.get("side_effect", "read")

    if tier == "spa_tap":
        if side_effect != "read" and not confirm_write:
            return {
                "ok": False,
                "requires_confirmation": True,
                "domain": domain,
                "action": action_name,
                "side_effect": side_effect,
                "tier": tier,
                "preview": {"tap": action.get("tap") or {}, "args": args or {}},
                "message": "Write SPA store action requires explicit user confirmation (pass --confirm-write).",
            }
        if tab_fetch_fn is None:
            return {"ok": False, "error": "Tier 3 spa_tap requires a live browser session"}
        t0 = time.perf_counter()
        tap_spec = render_template(action.get("tap") or {}, args or {})
        res = tab_fetch_fn(domain, f"https://{domain}", {"tap": tap_spec})
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if not res.get("ok"):
            return {"ok": False, "domain": domain, "action": action_name, "tier": tier, "ms": elapsed_ms, "error": res.get("error", "spa_tap failed")}
        data = res.get("data")
        capped, trunc = cap_site_output(data, max_chars)
        return {"ok": True, "domain": domain, "action": action_name, "tier": tier, "ms": elapsed_ms, "data": capped, "output_truncated": trunc}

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

    # [1.4] Execute declarative 1-hop derived pre-steps if defined on the action
    resolved_args = dict(args or {})
    pre_steps = action.get("steps")
    if isinstance(pre_steps, list) and pre_steps and side_effect == "read":
        for step_spec in pre_steps:
            if not isinstance(step_spec, dict):
                continue
            step_action = {
                "side_effect": "read",
                "args": step_spec.get("args") or action.get("args") or {},
                "request": step_spec.get("request") or {},
            }
            sm, su, sh, sb, _ = _build_request_url_and_payload(step_action, resolved_args)
            step_tier = str(step_spec.get("tier") or tier)
            if step_tier == "mv3_fetch" and bg_fetch_fn is not None:
                sres = bg_fetch_fn(su, {"method": sm, "headers": sh, "body": sb})
            elif step_tier == "page_fetch" and tab_fetch_fn is not None:
                sres = tab_fetch_fn(domain, su, {"method": sm, "headers": sh, "body": sb})
            else:
                sres = execute_http_tier1(su, method=sm, headers=sh, body=sb)
            spayload = sres.get("json")
            if spayload is None and isinstance(sres.get("body"), str) and sres["body"].lstrip().startswith(("{", "[")):
                try:
                    spayload = json.loads(sres["body"])
                except ValueError:
                    spayload = None
            for bind_key, extract_path in (step_spec.get("provides") or {}).items():
                if str(extract_path).startswith("header:"):
                    hk = str(extract_path)[7:].lower()
                    for rk, rv in (sres.get("headers") or {}).items():
                        if str(rk).lower() == hk:
                            resolved_args[str(bind_key)] = rv
                            break
                elif spayload is not None:
                    val = _resolve_dotted(spayload, str(extract_path))
                    if val is not None:
                        resolved_args[str(bind_key)] = val

    method, url, headers, body, merged_args = _build_request_url_and_payload(action, resolved_args)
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
    resp_spec = action.get("response") if isinstance(action.get("response"), dict) else {}
    resp_format = str(resp_spec.get("format") or (action.get("contract") or {}).get("content_type") or "").lower()

    # [3.6] bareCall credential isolation for untrusted/unreviewed adapters
    from fmu.site_vet import requires_bare_call

    bare_call = requires_bare_call(adapter, action)
    if bare_call:
        tier = "http"
        headers = {k: v for k, v in headers.items() if k.lower() not in _SECRET_HEADER_NAMES}

    # [3.4] First-class SSE streaming & binary file downloads
    if resp_format == "sse":
        from fmu.site_media import execute_sse_tier1

        sse_res = execute_sse_tier1(
            url,
            method=method,
            headers=headers,
            body=body,
            max_events=int(resp_spec.get("max_events") or 200),
            max_bytes=int(resp_spec.get("max_bytes") or 262144),
            timeout_s=float(resp_spec.get("timeout_s") or 15.0),
        )
        return {
            **sse_res,
            "domain": domain,
            "action": action_name,
            "tier": tier,
            "bare_call": bare_call,
            "data": sse_res["events"],
        }
    if resp_format == "file":
        from fmu.site_media import download_file_tier1

        target_dir = out_dir or merged_args.get("out_dir")
        if not target_dir:
            return {"ok": False, "error": "response.format='file' requires caller-specified out_dir"}
        file_res = download_file_tier1(
            url,
            target_dir,
            filename=merged_args.get("filename"),
            method=method,
            headers=headers,
            body=body,
        )
        return {**file_res, "domain": domain, "action": action_name, "tier": tier, "bare_call": bare_call}

    # [1.7] Apply offline request signer (closed-form or confined JS sandbox) before T1/T2 dispatch
    signer_spec = req_spec.get("signer")
    if isinstance(signer_spec, dict) and tier in ("http", "mv3_fetch"):
        from fmu.site_signing import apply_signer

        try:
            signed_hdrs = apply_signer(signer_spec, method=method, url=url, headers=headers, body=body)
            headers = {**headers, **signed_hdrs}
        except (OSError, RuntimeError, ValueError):
            if tab_fetch_fn is not None:
                tier = "page_fetch"

    # [P0-3] storage_token auth is resolved strictly inside MV3 memory (never in Python/CLI/LLM/disk)
    storage_auth = dict(auth) if isinstance(auth, dict) and str(auth.get("kind") or "").lower() == "storage_token" else None
    if storage_auth and tier == "http" and not bare_call:
        tier = "mv3_fetch"

    def _dispatch_once() -> dict[str, Any]:
        if tier == "http":
            return execute_http_tier1(url, method=method, headers=headers, body=body)
        if tier == "mv3_fetch":
            if bg_fetch_fn is None:
                return {"ok": False, "error": "Tier 2 mv3_fetch requires connected Chrome MV3 extension bridge"}
            fetch_opts: dict[str, Any] = {"method": method, "headers": headers, "body": body}
            if storage_auth:
                fetch_opts["storageAuth"] = storage_auth
            return bg_fetch_fn(url, fetch_opts)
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

    if payload is None and (action.get("contract") or {}).get("content_type") == "atom":
        payload = atom_to_json(str(res.get("body") or ""))
    ok_contract, reason = verify_contract(status, payload, action.get("contract"))
    if not ok_contract:
        from fmu.site_classify import classify_response

        actual_ct = str(res.get("contentType") or res.get("content_type") or "")
        clf = classify_response(
            status,
            payload,
            headers=res.get("headers") or {},
            body_text=str(res.get("body") or ""),
            content_type=actual_ct,
            contract=action.get("contract"),
            baseline_shape=(action.get("contract") or {}).get("shape_baseline"),
        )
        drift_msg = reason or str(res.get("error") or f"HTTP {status}")
        cdiff = diff_contract(status, payload, action.get("contract"), content_type=actual_ct, reason=drift_msg)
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
            "should_heal": clf.should_heal,
            "failure_class": clf.category,
            "recovery": clf.recovery,
            "waf_vendor": clf.waf_vendor,
            "domain": domain,
            "action": action_name,
            "tier": tier,
            "status": status,
            "content_type": actual_ct,
            "ms": elapsed_ms,
            "reason": drift_msg,
            "contract_diff": cdiff,
            "fallback": action.get("fallback") or "browser",
            "heal_command": f"fmu site heal {domain} {action_name}",
            "reprobe_command": f"fmu learn {req_spec.get('url') or url}",
        }

    cursor = None
    pagination = action.get("pagination") or {}
    if pagination.get("mode") == "cursor":
        from fmu.site_compiler import _cursor_path
        path = pagination.get("next") or _cursor_path(payload)
        if path:
            info = _resolve_dotted(payload, path.rpartition(".")[0])
            if not (isinstance(info, dict) and info.get("hasNextPage") is False):
                cursor = _resolve_dotted(payload, path)
    ext_spec = action.get("extract") if isinstance(action.get("extract"), dict) else {}
    if raw:
        data = payload if payload is not None else res.get("body", "")
    elif payload is not None:
        data = extract_projection(payload, ext_spec or None, merged_args)
    else:
        raw_body = res.get("body", "")
        from fmu.site_extract import extract_html_spec, has_html_extract_spec

        if isinstance(raw_body, str) and raw_body and has_html_extract_spec(ext_spec):
            extracted_html = extract_html_spec(raw_body, ext_spec, base_url=url)
            if ext_spec.get("items") or ext_spec.get("fields"):
                data = extract_projection(extracted_html, ext_spec, merged_args)
            else:
                data = extracted_html
        else:
            data = raw_body
    # [4.1] Attach omitted-fields catalog when projection dropped fields
    other_fields: list[str] = []
    if not raw and payload is not None and ext_spec.get("fields"):
        from fmu.site_extract import list_omitted_fields
        other_fields = list_omitted_fields(payload, list(ext_spec["fields"]), items_path=str(ext_spec.get("items") or ""))
    full_data = data
    data, output_truncated = cap_site_output(full_data, max_chars)
    result_id = ""
    if output_truncated:
        from fmu.site_results import store_result
        result_id = store_result(full_data, site=adapter.get("site") or domain, action=action_name)["result_id"]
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
    out_payload: dict[str, Any] = {
        "ok": True,
        "domain": domain,
        "action": action_name,
        "tier": tier,
        "status": status,
        "ms": elapsed_ms,
        "client": res.get("client", tier),
        "est_tokens": est_tokens,
        "_cursor": cursor,
        "data": data,
        "output_truncated": output_truncated,
        "output_limit_chars": max_chars,
    }
    if bare_call:
        out_payload["bare_call"] = True
    if result_id:
        out_payload["result_id"] = result_id
    if other_fields:
        out_payload["other_fields"] = other_fields
    return out_payload


# --- [4.5] Bounded batch & param fan-out (`each`) + single-IPC MV3 batch fast path --------------

BATCH_MAX = 200
BATCH_CONCURRENCY = 4
SITE_WIDTH = 6


def run_site_batch(
    calls: list[dict[str, Any]],
    *,
    concurrency: int = BATCH_CONCURRENCY,
    max_calls: int = BATCH_MAX,
    sites_dir: Path | str | None = None,
    bg_fetch_fn=None,
    bg_fetch_batch_fn=None,
    tab_fetch_fn=None,
    max_chars: int = 16000,
) -> dict[str, Any]:
    """Execute up to 200 read-only site calls with bounded concurrency and single-IPC MV3 batching."""
    from concurrent.futures import ThreadPoolExecutor

    t0 = time.perf_counter()
    if not isinstance(calls, list):
        raise ValueError("calls must be a list of {site, action, args} objects")
    capped = calls[: max(1, min(BATCH_MAX, int(max_calls)))]
    if not capped:
        return {"ok": True, "count": 0, "ms": 0.0, "results": []}

    # Single-IPC fast path: when bg_fetch_batch_fn is available and all calls are mv3_fetch reads
    if bg_fetch_batch_fn is not None:
        prepared: list[tuple[dict[str, Any], str, dict[str, Any], dict[str, Any]]] = []
        can_ipc_batch = True
        for item in capped:
            ad = load_adapter(str(item.get("site") or ""), sites_dir=sites_dir)
            if not ad:
                can_ipc_batch = False
                break
            aname = str(item.get("action") or "") or (select_default_read_action(ad) or "")
            spec = (ad.get("actions") or {}).get(aname)
            if not spec or spec.get("tier") != "mv3_fetch" or spec.get("side_effect", "read") != "read":
                can_ipc_batch = False
                break
            m, u, h, b, merged = _build_request_url_and_payload(spec, item.get("args") or {})
            req_entry: dict[str, Any] = {"url": u, "method": m, "headers": h, "body": b}
            req_auth = (spec.get("request") or {}).get("auth") or {}
            if isinstance(req_auth, dict) and str(req_auth.get("kind") or "").lower() == "storage_token":
                req_entry["storageAuth"] = dict(req_auth)
            prepared.append((ad, aname, req_entry, merged))
        if can_ipc_batch and prepared:
            batch_res = bg_fetch_batch_fn(
                [p[2] for p in prepared],
                min(SITE_WIDTH, max(1, int(concurrency))),
            )
            raw_results = batch_res.get("results") or []
            out_items: list[dict[str, Any]] = []
            from fmu.site_extract import extract_html_spec, has_html_extract_spec

            for (ad, aname, req_entry, merged), r in zip(prepared, raw_results):
                spec = ad["actions"][aname]
                ext_spec = spec.get("extract") if isinstance(spec.get("extract"), dict) else {}
                payload = r.get("json")
                if payload is None and isinstance(r.get("body"), str) and r["body"].lstrip().startswith(("{", "[")):
                    try:
                        payload = json.loads(r["body"])
                    except ValueError:
                        payload = None
                soft_err = r.get("softAuthError") or (detect_soft_api_error(payload) if payload is not None else None)
                item_ok = bool(r.get("ok")) and not soft_err
                if payload is not None:
                    data = extract_projection(payload, ext_spec or None, merged)
                else:
                    raw_body = r.get("body")
                    if isinstance(raw_body, str) and raw_body and has_html_extract_spec(ext_spec):
                        extracted_html = extract_html_spec(raw_body, ext_spec, base_url=req_entry["url"])
                        data = (
                            extract_projection(extracted_html, ext_spec, merged)
                            if (ext_spec.get("items") or ext_spec.get("fields"))
                            else extracted_html
                        )
                    else:
                        data = raw_body
                capped_data, trunc = cap_site_output(data, max_chars)
                row_out: dict[str, Any] = {
                    "ok": item_ok,
                    "site": ad["site"],
                    "action": aname,
                    "tier": "mv3_fetch",
                    "status": int(r.get("status") or 0),
                    "data": capped_data,
                    "output_truncated": trunc,
                }
                if soft_err:
                    row_out["error"] = soft_err
                    if r.get("authRequired") or "auth" in str(soft_err).lower():
                        row_out["auth_required"] = True
                elif not item_ok and r.get("error"):
                    row_out["error"] = r["error"]
                out_items.append(row_out)
            return {
                "ok": all(x["ok"] for x in out_items),
                "count": len(out_items),
                "single_ipc": True,
                "ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "results": out_items,
            }

    workers = max(1, min(SITE_WIDTH, int(concurrency)))

    def _run_one(item: dict[str, Any]) -> dict[str, Any]:
        return run_site_action(
            str(item.get("site") or ""),
            str(item.get("action") or ""),
            dict(item.get("args") or {}),
            sites_dir=sites_dir,
            bg_fetch_fn=bg_fetch_fn,
            tab_fetch_fn=tab_fetch_fn,
            max_chars=max_chars,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_run_one, capped))
    return {
        "ok": all(r.get("ok") for r in results),
        "count": len(results),
        "single_ipc": False,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "results": results,
    }


def run_site_each(
    site: str,
    action: str,
    param: str,
    values: list[Any],
    *,
    base_args: dict[str, Any] | None = None,
    concurrency: int = BATCH_CONCURRENCY,
    sites_dir: Path | str | None = None,
    bg_fetch_fn=None,
    bg_fetch_batch_fn=None,
    tab_fetch_fn=None,
    max_chars: int = 16000,
) -> dict[str, Any]:
    """Fan one site action out over N values of `param` in a single compact call."""
    calls = [
        {"site": site, "action": action, "args": {**(base_args or {}), param: val}}
        for val in values[:BATCH_MAX]
    ]
    res = run_site_batch(
        calls,
        concurrency=concurrency,
        sites_dir=sites_dir,
        bg_fetch_fn=bg_fetch_fn,
        bg_fetch_batch_fn=bg_fetch_batch_fn,
        tab_fetch_fn=tab_fetch_fn,
        max_chars=max_chars,
    )
    res["each_param"] = param
    return res


class AutoHeadlessifier:
    """Non-blocking background learner that automatically verifies and saves read-only JSON site adapters.

    Strictly read-only (GET 200 JSON), skips sensitive hosts, probes only tab-less T1/T2 tiers,
    audits for zero secrets before writing to `~/.fmu/sites/`.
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
        self._drafts: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._started = False

    def clean_call(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: Any = None,
        contract: dict[str, Any] | None = None,
    ) -> bool:
        """Cookieless public replay check: returns True iff endpoint succeeds over plain T1 HTTP with zero credentials."""
        safe_h = {
            k: v for k, v in (headers or {}).items()
            if str(k).lower() not in _SECRET_HEADER_NAMES
        }
        res = execute_http_tier1(url, method=method, headers=safe_h, body=body, timeout_s=8.0)
        status = int(res.get("status") or 0)
        payload = res.get("json")
        ok, _ = verify_contract(status, payload, contract)
        return ok

    def record_exchange(
        self,
        event: dict[str, Any],
        *,
        page_url: str | None = None,
        args_hint: dict[str, Any] | None = None,
        clean_call_fn: Callable[..., bool] | None = None,
    ) -> dict[str, Any]:
        """[1.5] Passive CUA traffic auto-distillation with Confirm-by-Use (0 synthetic probes on 1st sighting).

        - 1st sighting records a draft candidate (`status: "draft"`).
        - 2nd organic sighting on the same endpoint with distinct input diffs sighting #1 vs #2,
          runs cookieless `clean_call` to choose minimum tier (`http` vs `mv3_fetch`), and promotes
          a verified local adapter (`status: "confirmed"`).
        """
        if not self.enabled:
            return {"status": "disabled"}
        url = str(event.get("url") or "")
        method = str(event.get("method") or "GET").upper()
        status = int(event.get("status") or 0)
        mime = str(event.get("mime_type") or event.get("mimeType") or "application/json")
        if status < 200 or status >= 300:
            return {"status": "ignored", "reason": "non-2xx"}
        if page_url and not is_same_site(url, page_url):
            return {"status": "ignored", "reason": "cross-site"}
        if is_noise_request(url, method=method, mime_type=mime, resource_type="fetch"):
            return {"status": "ignored", "reason": "noise"}

        scrubbed = scrub_network_event(event)
        dom = scrubbed["host"]
        if not dom or is_sensitive_host(dom, scrubbed["path"]):
            return {"status": "ignored", "reason": "sensitive"}
        if self._skip_tier0 and dom in TIER0_HINTS:
            return {"status": "ignored", "reason": "tier0"}
        if _classify_side_effect(method, scrubbed.get("request_body")) != "read":
            return {"status": "ignored", "reason": "non-read"}

        path_tpl, _ = _normalize_path_template(scrubbed["path"])
        body = scrubbed.get("request_body")
        op = str(body.get("operationName") or "") if isinstance(body, dict) else ""
        key = (dom, method, path_tpl, op)

        with self._lock:
            first = self._drafts.get(key)
            if first is None:
                if len(self._drafts) >= 256:
                    self._drafts.pop(next(iter(self._drafts)), None)
                self._drafts[key] = {"event": event, "scrubbed": scrubbed, "args": dict(args_hint or {})}
                return {"status": "draft", "domain": dom, "endpoint": f"{method} {path_tpl}"}
            if first["scrubbed"]["url"] == scrubbed["url"] and first["scrubbed"].get("request_body") == body:
                return {"status": "draft", "domain": dom, "reason": "awaiting distinct second sighting"}
            self._drafts.pop(key, None)

        from fmu.site_compiler import compile_differential

        a1 = first["args"] or self._derive_diff_args(first["scrubbed"], scrubbed, which=0)
        a2 = dict(args_hint or {}) or self._derive_diff_args(first["scrubbed"], scrubbed, which=1)
        adapter = compile_differential((first["event"], a1), (event, a2), allow_sensitive=False)
        action_name, action = next(iter(adapter["actions"].items()))
        if "json" in mime.lower():
            action.setdefault("contract", {})["content_type"] = "json"

        checker = clean_call_fn or self.clean_call
        is_public = bool(checker(
            scrubbed["url"],
            method=method,
            headers=scrubbed.get("safe_headers"),
            body=body,
            contract=action.get("contract"),
        ))
        action["tier"] = "http" if is_public else "mv3_fetch"
        action["request"]["auth"] = {"kind": "public" if is_public else "chrome_session"}
        action["verified"] = True
        action["confirmed_by_use"] = True
        action["auto_learned"] = True
        adapter["auto_learned"] = True

        saved_path = save_adapter(adapter, sites_dir=self._sites_dir, merge=True)
        return {
            "status": "confirmed",
            "domain": dom,
            "action": action_name,
            "tier": action["tier"],
            "public": is_public,
            "path": str(saved_path),
        }

    @staticmethod
    def _derive_diff_args(ev1: dict[str, Any], ev2: dict[str, Any], *, which: int) -> dict[str, Any]:
        from fmu import site_codec

        s1 = {tuple(p): v for p, v in site_codec.walk_slots({"url": ev1["url"], "headers": ev1.get("safe_headers") or {}, "body": ev1.get("request_body")})}
        s2 = {tuple(p): v for p, v in site_codec.walk_slots({"url": ev2["url"], "headers": ev2.get("safe_headers") or {}, "body": ev2.get("request_body")})}
        out: dict[str, Any] = {}
        for idx, k in enumerate(sorted(set(s1) & set(s2))):
            if s1[k] != s2[k]:
                last = k[-1]
                name = re.sub(r"[^a-zA-Z0-9_]", "_", last.rsplit("/", 1)[-1].split(":", 1)[-1]) or f"arg_{idx}"
                out[name] = s1[k] if which == 0 else s2[k]
        return out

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

    def enqueue_exchange(
        self,
        event: dict[str, Any],
        *,
        page_url: str | None = None,
    ) -> bool:
        """O(1) non-blocking intake for passive POST/body exchanges from WS/Playwright listeners."""
        if not self.enabled or not event.get("url"):
            return False
        self._ensure_worker()
        self._queue.put_nowait({"kind": "exchange", "event": event, "page_url": page_url})
        return True

    def _worker_loop(self) -> None:
        while True:
            hint = self._queue.get()
            try:
                if hint.get("kind") == "exchange":
                    self.record_exchange(hint["event"], page_url=hint.get("page_url"))
                else:
                    self.process_hint_sync(hint)
            except (OSError, RuntimeError, ValueError):
                continue
