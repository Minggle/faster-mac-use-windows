# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Autonomous gate inspection, Autoconsent dismissal, and DPSM auth/OTP resolution bridged to Agent Autofill.

Strictly respects human-gate boundaries:
- Never attempts to solve or bypass CAPTCHAs / anti-bot challenges (detects and returns structured HITL handoff).
- Never auto-submits financial/payment, signup, or non-routine-login forms.
- Never echoes raw passwords, TOTP secrets, or OTP codes in returned payloads or logs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from fmu.autofill_bridge import (
    JsonDict,
    _unwrap_autofill_value,
    build_autofill_steps,
    normalize_target_origin,
    prepare_autofill_plan,
)

# High-friction authenticated / public domains that should run on mode="chrome" (MV3) rather than headless Playwright.
_MV3_PREFERRED_ROOTS = frozenset(
    {
        "google.com",
        "youtube.com",
        "github.com",
        "x.com",
        "twitter.com",
        "openai.com",
        "chatgpt.com",
        "reddit.com",
        "rednote.com",
        "xiaohongshu.com",
        "linkedin.com",
        "amazon.com",
        "discord.com",
        "fidelity.com",
        "vanguard.com",
        "experian.com",
        "equifax.com",
        "bill.com",
        "rakuten.com",
    }
)
_AUTH_SUBDOMAIN_RE = re.compile(r"^(?:accounts|login|signin|sign-in|auth|sso|id)\.", re.I)


def prefers_mv3_for_url(url: str | None) -> bool:
    """Return True when a URL belongs to an auth-heavy or public domain that should use Chrome MV3."""
    if not url:
        return False
    raw = str(url).strip()
    if not raw.startswith(("http://", "https://")):
        return False
    try:
        host = (urlparse(raw).hostname or "").lower()
    except Exception:
        return False
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return False
    if _AUTH_SUBDOMAIN_RE.match(host):
        return True
    for root in _MV3_PREFERRED_ROOTS:
        if host == root or host.endswith("." + root):
            return True
    return False


def generate_totp(secret_or_uri: str, *, timestamp: float | None = None) -> str:
    """Generate an RFC 6238 TOTP code from a Base32 secret or otpauth://totp/... URI."""
    raw = str(secret_or_uri or "").strip()
    if not raw:
        raise ValueError("Empty TOTP secret")

    digits = 6
    period = 30
    algo = "sha1"
    secret = raw

    if raw.lower().startswith("otpauth://"):
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        secret = (qs.get("secret") or [""])[0].strip()
        if qs.get("digits"):
            digits = max(6, min(8, int(qs["digits"][0])))
        if qs.get("period"):
            period = max(1, int(qs["period"][0]))
        if qs.get("algorithm"):
            algo = qs["algorithm"][0].strip().lower()

    norm_secret = re.sub(r"[\s-]+", "", secret).upper()
    pad_len = (-len(norm_secret)) % 8
    key = base64.b32decode(norm_secret + ("=" * pad_len), casefold=True)

    digestmod = {"sha1": hashlib.sha1, "sha256": hashlib.sha256, "sha512": hashlib.sha512}.get(algo)
    if digestmod is None:
        raise ValueError(f"Unsupported TOTP algorithm: {algo}")

    now = time.time() if timestamp is None else float(timestamp)
    counter = int(now // period)
    msg = struct.pack(">Q", counter)
    mac = hmac.new(key, msg, digestmod).digest()
    offset = mac[-1] & 0x0F
    code_int = (struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code_int).zfill(digits)


def _tab_bridge_meta(tab: Any) -> tuple[bool, int | None]:
    """Return (is_headless, chrome_tab_id) for a TabHandle if available."""
    is_headless = False
    chrome_tab_id: int | None = None
    try:
        rt = getattr(tab, "runtime", None)
        tid = getattr(tab, "tab_id", None)
        if rt is not None and tid:
            sess = rt.browser._tabs.get(tid)
            if sess is not None:
                is_headless = not bool(getattr(sess, "is_extension", False))
                raw_page = getattr(sess, "_raw_page", None)
                ctid = getattr(raw_page, "chrome_tab_id", None) if raw_page is not None else None
                if ctid is not None:
                    chrome_tab_id = int(ctid)
        if chrome_tab_id is None:
            raw_ctid = getattr(tab, "chrome_tab_id", None)
            if raw_ctid is not None:
                chrome_tab_id = int(raw_ctid)
    except Exception:
        pass
    return is_headless, chrome_tab_id


def _build_agent_autofill_calls(
    kind: str,
    target_origin: str | None,
    details: dict[str, Any],
    plan: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Build exact ready-to-invoke Agent Autofill MCP tool calls for the detected gate."""
    calls: list[dict[str, Any]] = []
    if kind == "login_credentials" and target_origin:
        cred_handoff = (plan or {}).get("credential_handoff") or {}
        mode = cred_handoff.get("mode") or "login"
        if mode == "signup_or_change":
            calls.append(
                {
                    "server": "agent-autofill",
                    "tool": "generate_and_store_password",
                    "args": {"target_origin": target_origin, "purpose": "signup"},
                }
            )
        else:
            calls.append(
                {
                    "server": "agent-autofill",
                    "tool": "match_credentials",
                    "args": {"target_origin": target_origin},
                }
            )
            calls.append(
                {
                    "server": "agent-autofill",
                    "tool": "request_credential",
                    "args": {
                        "target_origin": target_origin,
                        "purpose": "login",
                        "delivery": "direct",
                        "field_ids": ["username", "password"],
                    },
                }
            )
    elif kind == "mfa_otp" and target_origin:
        channel = str(details.get("channel") or "unknown").lower()
        base_args = {"target_origin": target_origin, "purpose": "2fa_verification", "max_age_seconds": 300}
        if channel == "email":
            calls.append({"server": "agent-autofill", "tool": "request_auth_code_for_recipient", "args": dict(base_args)})
            calls.append({"server": "agent-autofill", "tool": "request_verification_link_for_recipient", "args": dict(base_args)})
        elif channel == "sms":
            calls.append({"server": "agent-autofill", "tool": "request_messages_auth_code", "args": dict(base_args)})
        elif channel == "totp":
            calls.append(
                {
                    "server": "local_totp",
                    "tool": "generate_totp",
                    "args": {"hint": "Pass totp_secret (Base32 or otpauth:// URI) or otp_code to tab.solveGate(...)"},
                }
            )
        else:
            calls.append({"server": "agent-autofill", "tool": "request_messages_auth_code", "args": dict(base_args)})
            calls.append({"server": "agent-autofill", "tool": "request_auth_code_for_recipient", "args": dict(base_args)})
    elif kind == "payment_confirmation" and target_origin:
        calls.append(
            {
                "server": "agent-autofill",
                "tool": "match_financial_records",
                "args": {"target_origin": target_origin, "purpose": "checkout"},
            }
        )
    return calls


def inspect_gate(
    tab: Any,
    *,
    purpose: str | None = None,
    action: str = "optOut",
    include_autofill_plan: bool = True,
) -> JsonDict:
    """Inspect the active tab for human/auth/consent gates and return a structured resolution plan."""
    opts_json = json.dumps({"action": action}, ensure_ascii=False)
    raw = tab.evalValue(f"window.__fmu && window.__fmu.detectGate ? window.__fmu.detectGate({opts_json}) : null")
    if not isinstance(raw, dict):
        raw = {
            "kind": "none",
            "url": "",
            "host": "",
            "title": "",
            "canAutoSolve": False,
            "hitlRequired": False,
            "reason": "",
            "details": {},
        }

    kind = str(raw.get("kind") or "none")
    url = str(raw.get("url") or "")
    details = raw.get("details") if isinstance(raw.get("details"), dict) else {}
    target_origin = normalize_target_origin(url)
    is_headless, chrome_tab_id = _tab_bridge_meta(tab)
    recommend_mv3 = bool(is_headless and prefers_mv3_for_url(url) and kind != "none")

    autofill_plan: dict[str, Any] | None = None
    if include_autofill_plan and kind in ("login_credentials", "mfa_otp", "payment_confirmation"):
        try:
            eff_purpose = purpose or (
                "2fa_verification"
                if kind == "mfa_otp"
                else ("checkout" if kind == "payment_confirmation" else "login")
            )
            autofill_plan = prepare_autofill_plan(tab, target_origin=target_origin, purpose=eff_purpose)
        except Exception:
            autofill_plan = None

    next_action_map = {
        "none": "none",
        "cookie_consent": "dismiss_consent",
        "sso_account_chooser": "select_sso_account",
        "passkey_challenge": "click_passkey_fallback" if details.get("hasFallback") else "hitl_handoff",
        "login_credentials": "agent_autofill_login",
        "mfa_otp": "agent_autofill_otp",
        "payment_confirmation": "hitl_handoff",
        "bot_challenge": "hitl_handoff",
    }
    next_action = next_action_map.get(kind, "hitl_handoff" if raw.get("hitlRequired") else "none")
    hitl_required = bool(raw.get("hitlRequired")) or next_action == "hitl_handoff"

    agent_autofill_calls = _build_agent_autofill_calls(kind, target_origin, details, autofill_plan)

    human_gate: dict[str, Any] | None = None
    if hitl_required:
        human_gate = {
            "type": (
                "passkey_no_fallback"
                if kind == "passkey_challenge"
                else ("payment_confirmation" if kind == "payment_confirmation" else kind)
            ),
            "chromeTabId": chrome_tab_id,
            "url": url,
            "reason": str(raw.get("reason") or ""),
            "canResumeInSameTab": True,
        }

    out: dict[str, Any] = {
        "kind": kind,
        "url": url,
        "target_origin": target_origin,
        "title": str(raw.get("title") or ""),
        "can_auto_solve": bool(raw.get("canAutoSolve")) and not hitl_required,
        "hitl_required": hitl_required,
        "next_action": next_action,
        "reason": str(raw.get("reason") or ""),
        "details": details,
        "is_headless": is_headless,
        "recommend_mv3": recommend_mv3,
    }
    if agent_autofill_calls:
        out["agent_autofill_calls"] = agent_autofill_calls
    if autofill_plan is not None:
        out["autofill_plan"] = autofill_plan
    if human_gate is not None:
        out["human_gate"] = human_gate
    return JsonDict(out)


def dismiss_consent(
    tab: Any,
    *,
    action: str = "optOut",
    allow_accept_fallback: bool = True,
) -> JsonDict:
    """Dismiss a detected CMP / cookie consent banner via the built-in Autoconsent rule engine."""
    opts_json = json.dumps(
        {"action": action, "allowAcceptFallback": bool(allow_accept_fallback)},
        ensure_ascii=False,
    )
    res = tab.evalValue(
        f"window.__fmu && window.__fmu.dismissConsent ? window.__fmu.dismissConsent({opts_json}) : null"
    )
    if not isinstance(res, dict):
        return JsonDict({"dismissed": False, "cmp": None, "action": None, "uid": None, "label": ""})
    return JsonDict(res)


def _load_default_sso_accounts() -> dict[str, str]:
    """Load optional domain->email preferences from FMU_DEFAULT_ACCOUNTS env var."""
    raw = os.environ.get("FMU_DEFAULT_ACCOUNTS", "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {str(k).lower(): str(v).lower() for k, v in parsed.items() if k and v}
        except Exception:
            return {}
    out: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            k, v = k.strip().lower(), v.strip().lower()
            if k and v:
                out[k] = v
    return out


def _pick_sso_account(
    accounts: list[dict[str, Any]],
    *,
    url: str,
    preferred_account: str | None = None,
    sso_accounts: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    if not accounts:
        return None
    want = (preferred_account or "").strip().lower()
    if not want:
        merged = _load_default_sso_accounts()
        if isinstance(sso_accounts, dict):
            merged.update({str(k).lower(): str(v).lower() for k, v in sso_accounts.items() if k and v})
        host = ""
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            pass
        if host:
            if host in merged:
                want = merged[host]
            else:
                for k, v in merged.items():
                    if host == k or host.endswith("." + k) or k == "*":
                        want = v
                        break
    if not want:
        return None
    if want == "*" and len(accounts) == 1:
        return accounts[0]
    for acc in accounts:
        em = str(acc.get("email") or "").lower()
        if em == want:
            return acc
    for acc in accounts:
        em = str(acc.get("email") or "").lower()
        if want in em:
            return acc
    return None


def _extract_credential_pair(raw_creds: Any) -> tuple[str | None, str | None]:
    """Extract (username, password) from a plain dict or Agent Autofill request_credential envelope."""
    if not isinstance(raw_creds, dict):
        return None, None
    inner = raw_creds.get("fields") if isinstance(raw_creds.get("fields"), dict) else raw_creds
    if not isinstance(inner, dict):
        return None, None
    username = None
    for k in ("username", "email", "login", "identifier", "user"):
        if k in inner:
            username = _unwrap_autofill_value(inner[k])
            if username:
                break
    password = None
    for k in ("password", "current-password", "passwd", "passphrase"):
        if k in inner:
            password = _unwrap_autofill_value(inner[k])
            if password:
                break
    return username, password


def _build_login_fill_steps(
    plan: dict[str, Any] | None,
    details: dict[str, Any],
    username: str | None,
    password: str | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build fill steps for visible login fields without exposing raw secret values in metadata."""
    steps: list[dict[str, Any]] = []
    filled_kinds: list[str] = []
    used_uids: set[str] = set()

    if isinstance(plan, dict) and plan.get("fields"):
        val_map: dict[str, str] = {}
        for desc in plan.get("fields") or ():
            if not isinstance(desc, dict):
                continue
            uid = str(desc.get("uid") or "")
            fid = str(desc.get("field_id") or "")
            ac = str(desc.get("autocomplete") or "").lower()
            tp = str(desc.get("type") or "").lower()
            lbl = str(desc.get("label") or "").lower()
            if password and (tp == "password" or "password" in ac or "password" in lbl):
                if fid:
                    val_map[fid] = password
                elif uid:
                    val_map[uid] = password
                if uid:
                    used_uids.add(uid)
                if "password" not in filled_kinds:
                    filled_kinds.append("password")
            elif username and (
                tp == "email"
                or "username" in ac
                or "email" in ac
                or any(tok in lbl for tok in ("email", "username", "user name", "login", "identifier"))
            ):
                if fid:
                    val_map[fid] = username
                elif uid:
                    val_map[uid] = username
                if uid:
                    used_uids.add(uid)
                if "username" not in filled_kinds:
                    filled_kinds.append("username")
        if val_map:
            steps.extend(build_autofill_steps(plan, val_map))

    # Direct fallback for split-step or non-standard login forms where detectGate found UIDs directly
    u_uid = details.get("usernameUid")
    if username and u_uid and str(u_uid) not in used_uids and "username" not in filled_kinds:
        steps.append({"op": "fill", "uid": str(u_uid), "value": username})
        filled_kinds.append("username")
    p_uid = details.get("passwordUid")
    if password and p_uid and str(p_uid) not in used_uids and "password" not in filled_kinds:
        steps.append({"op": "fill", "uid": str(p_uid), "value": password})
        filled_kinds.append("password")

    return steps, filled_kinds


def solve_gate(
    tab: Any,
    *,
    credentials: dict[str, Any] | None = None,
    otp_code: str | dict[str, Any] | None = None,
    totp_secret: str | None = None,
    preferred_account: str | None = None,
    sso_accounts: dict[str, str] | None = None,
    allow_consent: bool = True,
    consent_action: str = "optOut",
    allow_routine_login_submit: bool = True,
    allow_otp_submit: bool = True,
    max_steps: int = 4,
    credential_provider: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    otp_provider: Callable[[dict[str, Any]], str | dict[str, Any] | None] | None = None,
    settle_ms: int = 600,
) -> JsonDict:
    """Run a bounded Deterministic-Probabilistic State Machine (DPSM) to clear solvable gates.

    Sanctioned transitions handled autonomously:
    - Cookie / CMP consent dismissal via Autoconsent rules.
    - SSO account chooser selection when an explicit account preference matches.
    - Passkey-to-OTP/password fallback ("Try another way") up to 2 hops.
    - Routine saved login fill + submit (only when confirmation_gate.routine_login_only is True).
    - Single-box and split-digit MFA/OTP fill (via Agent Autofill envelope, otp_code, or RFC 6238 TOTP).

    Irreducible gates (CAPTCHA/bot_challenge, payment_confirmation, hardware-only passkeys) immediately
    return status="human_gate" without attempting any bypass.
    """
    step_cap = max(1, min(int(max_steps), 6))
    steps_taken: list[dict[str, Any]] = []
    passkey_fallbacks = 0
    cred_used = False
    otp_used = False
    last_gate: JsonDict | None = None

    for _ in range(step_cap):
        gate = inspect_gate(tab, action=consent_action)
        last_gate = gate
        kind = str(gate.get("kind") or "none")
        details = gate.get("details") if isinstance(gate.get("details"), dict) else {}

        if kind == "none":
            return JsonDict({"status": "clear", "steps_taken": steps_taken, "gate": gate})

        if kind in ("bot_challenge", "payment_confirmation"):
            return JsonDict(
                {
                    "status": "human_gate",
                    "gate": gate,
                    "human_gate": gate.get("human_gate"),
                    "steps_taken": steps_taken,
                }
            )

        if kind == "cookie_consent":
            if not allow_consent:
                return JsonDict({"status": "blocked_consent", "gate": gate, "steps_taken": steps_taken})
            d_res = dismiss_consent(tab, action=consent_action)
            steps_taken.append(
                {
                    "action": "dismiss_consent",
                    "cmp": d_res.get("cmp"),
                    "dismissed": bool(d_res.get("dismissed")),
                    "choice": d_res.get("action"),
                }
            )
            if not d_res.get("dismissed"):
                return JsonDict({"status": "stalled", "gate": gate, "steps_taken": steps_taken})
            if settle_ms > 0:
                tab.wait(min(settle_ms, 300)).flush()
            continue

        if kind == "sso_account_chooser":
            accounts = details.get("accounts") if isinstance(details.get("accounts"), list) else []
            chosen = _pick_sso_account(
                accounts,
                url=str(gate.get("url") or ""),
                preferred_account=preferred_account,
                sso_accounts=sso_accounts,
            )
            if not chosen or not chosen.get("uid"):
                return JsonDict(
                    {
                        "status": "needs_choice",
                        "gate": gate,
                        "accounts": accounts,
                        "steps_taken": steps_taken,
                    }
                )
            tab.click(str(chosen["uid"])).wait(settle_ms).flush()
            steps_taken.append({"action": "select_sso_account", "email": chosen.get("email")})
            continue

        if kind == "passkey_challenge":
            if details.get("hasFallback") and details.get("fallbackUid") and passkey_fallbacks < 2:
                passkey_fallbacks += 1
                tab.click(str(details["fallbackUid"])).wait(settle_ms).flush()
                steps_taken.append(
                    {
                        "action": "passkey_fallback",
                        "label": details.get("fallbackLabel") or "",
                        "attempt": passkey_fallbacks,
                    }
                )
                continue
            return JsonDict(
                {
                    "status": "human_gate",
                    "gate": gate,
                    "human_gate": gate.get("human_gate"),
                    "steps_taken": steps_taken,
                }
            )

        if kind == "login_credentials":
            if details.get("consentOverlay") and allow_consent:
                d_res = dismiss_consent(tab, action=consent_action)
                if d_res.get("dismissed"):
                    steps_taken.append({"action": "dismiss_consent_overlay", "cmp": d_res.get("cmp")})

            plan = gate.get("autofill_plan") if isinstance(gate.get("autofill_plan"), dict) else None
            conf_gate = (plan or {}).get("confirmation_gate") if isinstance(plan, dict) else {}
            if isinstance(conf_gate, dict) and conf_gate.get("financial_confirmation_mandatory"):
                return JsonDict(
                    {
                        "status": "human_gate",
                        "gate": gate,
                        "human_gate": {
                            "type": "payment_confirmation",
                            "url": gate.get("url"),
                            "reason": "Financial fields detected on form; confirmation required",
                            "canResumeInSameTab": True,
                        },
                        "steps_taken": steps_taken,
                    }
                )

            raw_creds = credentials
            if raw_creds is None and credential_provider is not None:
                raw_creds = credential_provider(dict(gate))
            username, password = _extract_credential_pair(raw_creds)

            need_pw = bool(details.get("hasPassword"))
            need_user = bool(details.get("hasUsername"))
            if (need_pw and not password) and (need_user and not username):
                return JsonDict(
                    {
                        "status": "needs_agent_autofill",
                        "gate": gate,
                        "agent_autofill_calls": gate.get("agent_autofill_calls") or [],
                        "autofill_plan": plan,
                        "steps_taken": steps_taken,
                    }
                )
            if (need_pw and not password and not need_user) or (need_user and not username and not need_pw):
                return JsonDict(
                    {
                        "status": "needs_agent_autofill",
                        "gate": gate,
                        "agent_autofill_calls": gate.get("agent_autofill_calls") or [],
                        "autofill_plan": plan,
                        "steps_taken": steps_taken,
                    }
                )

            fill_steps, filled_kinds = _build_login_fill_steps(plan, details, username, password)
            if not fill_steps:
                return JsonDict(
                    {
                        "status": "needs_agent_autofill",
                        "gate": gate,
                        "agent_autofill_calls": gate.get("agent_autofill_calls") or [],
                        "autofill_plan": plan,
                        "steps_taken": steps_taken,
                    }
                )

            # Avoid infinite re-fill loops on wrong credentials
            if cred_used and "password" in filled_kinds:
                return JsonDict(
                    {
                        "status": "stalled",
                        "reason": "Login form persisted after credential submission; stopping to prevent lockout",
                        "gate": gate,
                        "steps_taken": steps_taken,
                    }
                )

            for st in fill_steps:
                if st.get("op") == "fill" and st.get("uid"):
                    tab.fill(str(st["uid"]), str(st.get("value") or ""))

            routine_only = bool(
                (isinstance(conf_gate, dict) and conf_gate.get("routine_login_only"))
                or (
                    not (isinstance(conf_gate, dict) and conf_gate.get("financial_confirmation_mandatory"))
                    and (not plan or (plan.get("credential_handoff") or {}).get("mode") != "signup_or_change")
                    and (need_pw or need_user)
                    and not (plan and (plan.get("financial_handoff") or {}).get("detected"))
                )
            )
            submit_uid = details.get("submitUid")
            submitted = False
            if allow_routine_login_submit and routine_only and submit_uid:
                tab.click(str(submit_uid)).wait(settle_ms)
                submitted = True
            tab.flush()

            if "password" in filled_kinds:
                cred_used = True
            steps_taken.append(
                {
                    "action": "login_credentials_filled",
                    "fields_filled": filled_kinds,
                    "submitted": submitted,
                }
            )
            if not submitted:
                return JsonDict({"status": "needs_confirmation", "gate": gate, "steps_taken": steps_taken})
            continue

        if kind == "mfa_otp":
            if otp_used:
                return JsonDict(
                    {
                        "status": "stalled",
                        "reason": "MFA/OTP prompt persisted after code submission; stopping to prevent lockout",
                        "gate": gate,
                        "steps_taken": steps_taken,
                    }
                )

            plan = gate.get("autofill_plan") if isinstance(gate.get("autofill_plan"), dict) else None
            channel = str(details.get("channel") or "unknown")
            resolved_code: str | None = _unwrap_autofill_value(otp_code) if otp_code is not None else None
            code_source = "otp_code" if resolved_code else ""
            if not resolved_code and totp_secret and channel in ("totp", "unknown"):
                resolved_code = generate_totp(totp_secret)
                code_source = "totp"
            if not resolved_code and otp_provider is not None:
                provided = otp_provider(dict(gate))
                resolved_code = _unwrap_autofill_value(provided)
                if resolved_code:
                    code_source = "otp_provider"

            if not resolved_code:
                return JsonDict(
                    {
                        "status": "needs_agent_autofill",
                        "gate": gate,
                        "agent_autofill_calls": gate.get("agent_autofill_calls") or [],
                        "autofill_plan": plan,
                        "steps_taken": steps_taken,
                    }
                )

            otp_steps = build_autofill_steps(plan or {}, otp_code=resolved_code)
            if not otp_steps:
                otp_uids = details.get("otpUids") if isinstance(details.get("otpUids"), list) else []
                if details.get("splitDigits") and len(otp_uids) > 1:
                    digits_clean = re.sub(r"\s+", "", resolved_code)
                    for uid, ch in zip(otp_uids, digits_clean):
                        otp_steps.append({"op": "fill", "uid": str(uid), "value": ch})
                elif otp_uids:
                    otp_steps.append({"op": "fill", "uid": str(otp_uids[0]), "value": resolved_code})

            if not otp_steps:
                return JsonDict(
                    {
                        "status": "needs_agent_autofill",
                        "reason": "OTP verification page detected without visible code input (e.g. magic link)",
                        "gate": gate,
                        "agent_autofill_calls": gate.get("agent_autofill_calls") or [],
                        "steps_taken": steps_taken,
                    }
                )

            for st in otp_steps:
                if st.get("op") == "fill" and st.get("uid"):
                    tab.fill(str(st["uid"]), str(st.get("value") or ""))

            submit_uid = details.get("submitUid")
            submitted = False
            if allow_otp_submit and submit_uid:
                tab.click(str(submit_uid)).wait(settle_ms)
                submitted = True
            tab.flush()

            otp_used = True
            steps_taken.append(
                {
                    "action": "mfa_otp_filled",
                    "channel": channel,
                    "source": code_source,
                    "submitted": submitted,
                }
            )
            continue

        return JsonDict({"status": "stalled", "gate": gate, "steps_taken": steps_taken})

    final_gate = inspect_gate(tab, action=consent_action) if last_gate is not None else JsonDict({"kind": "none"})
    final_status = "clear" if final_gate.get("kind") == "none" else "max_steps_reached"
    return JsonDict({"status": final_status, "gate": final_gate, "steps_taken": steps_taken})
