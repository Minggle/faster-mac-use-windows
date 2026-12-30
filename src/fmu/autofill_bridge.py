# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Atomic form-metadata extractor, OTP handoff planner, and confirmation-gated fill bridge for Agent Autofill."""

from __future__ import annotations

import json
import re
from typing import Any

from fmu.autofill_broker import HANDLE
from fmu.autofill_extract import (
    _CONSENT_TERMS as _CONSENT_TERMS,
    _MATCH_FORM_FIELD_KEYS as _MATCH_FORM_FIELD_KEYS,
    _ORIGIN_ATTR_RE as _ORIGIN_ATTR_RE,
    _PUNCT_RE as _PUNCT_RE,
    _REQUIRED_SUFFIX_RE as _REQUIRED_SUFFIX_RE,
    _SELECT_PLACEHOLDER_VALUES as _SELECT_PLACEHOLDER_VALUES,
    _SKIP_INPUT_TYPES as _SKIP_INPUT_TYPES,
    _SNAPSHOT_LINE_RE as _SNAPSHOT_LINE_RE,
    _SPACE_RE as _SPACE_RE,
    _SUBMIT_BUTTON_TERMS as _SUBMIT_BUTTON_TERMS,
    _UID_TOKEN_RE,
    _VAL_ATTR_RE as _VAL_ATTR_RE,
    _VOID_HTML_TAGS as _VOID_HTML_TAGS,
    _StaticFormHTMLParser as _StaticFormHTMLParser,
    _clean_text,
    _detect_section_from_text as _detect_section_from_text,
    _has_term,
    _norm_tokens,
    _parse_autocomplete_tokens,
    _sanitize_descriptor,
    extract_form_metadata_from_html,
    extract_form_metadata_from_snapshot,
    normalize_target_origin,
)

_OTP_TERMS = (
    "one time password",
    "one time code",
    "verification code",
    "security code",
    "confirmation code",
    "authenticator code",
    "2fa code",
    "mfa code",
    "sms code",
    "enter the code",
    "passcode",
    "idvpin",
    "otp",
    "2fa",
)
_CREDENTIAL_AUTOCOMPLETE = frozenset({"username", "current-password", "new-password"})
_CREDENTIAL_TERMS = ("password", "passphrase", "username", "user name", "login")
_FINANCIAL_AUTOCOMPLETE = frozenset(
    {
        "cc-name",
        "cc-given-name",
        "cc-additional-name",
        "cc-family-name",
        "cc-number",
        "cc-exp",
        "cc-exp-month",
        "cc-exp-year",
        "cc-csc",
        "cc-type",
        "transaction-currency",
        "transaction-amount",
    }
)
_FINANCIAL_TERMS = (
    "card number",
    "credit card",
    "debit card",
    "cardholder",
    "card holder",
    "name on card",
    "cvv",
    "cvc",
    "cid",
    "card security code",
    "expiration date",
    "expiration month",
    "expiration year",
    "exp month",
    "exp year",
    "expiry",
    "mm yy",
    "routing number",
    "bank routing",
    "iban",
    "bank account",
    "swift code",
    "sort code",
)
_PAYMENT_IFRAME_HOSTS = (
    "stripe.com",
    "stripecdn.com",
    "braintreegateway.com",
    "adyen.com",
    "adyen",
    "squareup.com",
    "squarecdn.com",
    "checkout.com",
    "recurly.com",
    "zuora.com",
    "cybersource.com",
    "worldpay.com",
    "paypal.com",
)
_AUTOFILL_TOOLS_ROUTER = "autofill_tools"


def _build_core_router_fallback(operations: list[str]) -> dict[str, Any]:
    """Return compact autofill_tools discovery guidance for non-Core operations."""
    routed_ops = list(operations)
    return {
        "tool": _AUTOFILL_TOOLS_ROUTER,
        "operations": routed_ops,
        "list": {"action": "list"},
        "describe": [{"action": "describe", "name": op} for op in routed_ops],
        "note": (
            "If absent from the direct MCP tool list (default Core profile), inspect schemas via "
            "autofill_tools list/describe, then invoke action 'call' with only schema-valid, "
            "approved, scoped arguments after the usual grants and confirmation checks "
            "(never infer confirmed or pass placeholder/page values; full-profile clients can call directly)."
        ),
    }


class JsonDict(dict):
    """Dict that renders as valid JSON when returned directly from cua_repl."""

    def __str__(self) -> str:
        return json.dumps(self, ensure_ascii=False)


class JsonList(list):
    """List that renders as valid JSON when returned directly from cua_repl."""

    def __str__(self) -> str:
        return json.dumps(self, ensure_ascii=False)


def _is_otp_descriptor(field: dict[str, Any]) -> bool:
    label = field.get("label", "")
    aria_label = field.get("aria_label", "")
    placeholder = field.get("placeholder", "")
    name = field.get("name", "")
    _, ac_tok = _parse_autocomplete_tokens(field.get("autocomplete", ""))
    if ac_tok == "one-time-code":
        return True
    for text in (label, aria_label, placeholder, name, field.get("field_id", ""), field.get("id", "")):
        if _has_term(text, _OTP_TERMS):
            return True
    max_len = field.get("maxlength")
    inputmode = (field.get("inputmode") or "").lower()
    if isinstance(max_len, int) and 4 <= max_len <= 8 and inputmode in {"numeric", "decimal"}:
        combined = f"{label} {aria_label} {placeholder} {name}"
        if any(k in _norm_tokens(combined) for k in ("code", "verify", "digit", "pin", "token", "auth")):
            return True
    return False


def _detect_split_otp_boxes(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect 4..8 consecutive maxlength=1 single-digit verification inputs."""
    run: list[dict[str, Any]] = []
    for f in fields:
        is_single_box = (
            f.get("maxlength") == 1
            and (f.get("type") or "text").lower() in {"text", "tel", "number"}
            and not f.get("consent")
        )
        if is_single_box:
            run.append(f)
        else:
            if 4 <= len(run) <= 8:
                return run
            run = []
    if 4 <= len(run) <= 8:
        return run
    return []


def _is_credential_descriptor(field: dict[str, Any]) -> tuple[bool, bool]:
    """Return (is_credential, is_signup_or_change)."""
    input_type = field.get("type", "").lower()
    _, ac_tok = _parse_autocomplete_tokens(field.get("autocomplete", ""))
    label = field.get("label", "")
    if ac_tok == "new-password" or _has_term(
        label, ("new password", "confirm password", "create password", "repeat password")
    ):
        return True, True
    if input_type == "password" or ac_tok in _CREDENTIAL_AUTOCOMPLETE or _has_term(label, _CREDENTIAL_TERMS):
        return True, False
    return False, False


def _is_financial_descriptor(field: dict[str, Any]) -> bool:
    _, ac_tok = _parse_autocomplete_tokens(field.get("autocomplete", ""))
    if ac_tok in _FINANCIAL_AUTOCOMPLETE:
        return True
    for key in ("label", "placeholder", "group_legend", "name"):
        if _has_term(field.get(key, ""), _FINANCIAL_TERMS):
            return True
    return False


def _is_payment_iframe(iframe: dict[str, Any]) -> bool:
    blob = f"{iframe.get('origin', '')} {iframe.get('label', '')}".lower()
    if any(host in blob for host in _PAYMENT_IFRAME_HOSTS):
        return True
    return _has_term(iframe.get("label", ""), _FINANCIAL_TERMS)


def _extract_raw_from_source(
    source: Any,
    *,
    target_origin: str | None = None,
    selector: str = "",
) -> dict[str, Any]:
    if hasattr(source, "_read_value"):
        raw = source._read_value("", 0, {"op": "prepareAutofill", "selector": selector.strip()})
        if isinstance(raw, dict):
            tab_url = getattr(source, "url", None)
            if callable(tab_url):
                tab_url = tab_url()
            document_url = raw.get("url")
            live_url = tab_url or document_url
            live_origin = normalize_target_origin(live_url)
            if not live_origin:
                raise ValueError("Live autofill requires an HTTP(S) document")
            if not raw.get("formDocument") or raw["formDocument"] != raw.get("documentToken"):
                raise ValueError("Missing autofill document identity. Prepare the form again.")
            if raw.get("chromeTabId") != source.chromeTabId or (source.chromeTabId and not raw.get("documentId")):
                raise ValueError("Autofill tab or document mismatch")
            if tab_url and document_url and normalize_target_origin(document_url) != live_origin:
                raise ValueError("Extracted document origin does not match the live tab origin")
            if live_url and target_origin is not None and normalize_target_origin(target_origin) != live_origin:
                raise ValueError("Requested target_origin does not match the live tab origin")
            raw["url"] = live_url or target_origin
            return raw
        raise RuntimeError(f"Unexpected form extraction response from tab: {type(raw).__name__}")

    if isinstance(source, dict):
        return {**source, "url": target_origin or source.get("url")}

    if isinstance(source, list):
        return {"fields": list(source), "url": target_origin or ""}

    if isinstance(source, str):
        stripped = source.lstrip()
        if stripped.startswith("<") and any(
            tag in stripped.lower() for tag in ("<form", "<input", "<select", "<textarea", "<fieldset", "<label")
        ):
            return extract_form_metadata_from_html(source, target_origin=target_origin)
        return extract_form_metadata_from_snapshot(source, target_origin=target_origin)

    raise TypeError("Expected a TabHandle, snapshot string, HTML string, or descriptor dict/list")


def prepare_autofill_plan(
    source: Any,
    *,
    target_origin: str | None = None,
    purpose: str | None = None,
    selector: str = "",
) -> JsonDict:
    """Extract structured form descriptors + OTP/credential/financial handoffs + confirmation gate."""
    raw = _extract_raw_from_source(source, target_origin=target_origin, selector=selector)
    raw_fields = raw.get("fields") or []
    fields = JsonList()
    for item in raw_fields:
        if isinstance(item, dict):
            cleaned = _sanitize_descriptor(item)
            if cleaned:
                fields.append(cleaned)

    resolved_origin = normalize_target_origin(raw.get("url"))
    otp_fields: list[dict[str, Any]] = []
    credential_fields: list[dict[str, Any]] = []
    financial_fields: list[dict[str, Any]] = []
    has_signup_or_change = False
    ordinary_count = 0
    consent_count = 0
    explicit_purpose = _clean_text(purpose, 80) if purpose else ""
    login = explicit_purpose.lower() == "login"

    for desc in fields:
        if desc.get("consent"):
            consent_count += 1
            continue
        if _is_financial_descriptor(desc):
            financial_fields.append(
                {k: desc[k] for k in ("uid", "field_id", "label", "autocomplete", "type") if k in desc}
            )
            continue
        is_cred, is_signup = _is_credential_descriptor(desc)
        if is_cred or (login and desc.get("type") == "email"):
            if is_signup:
                has_signup_or_change = True
            credential_fields.append(
                {k: desc[k] for k in ("uid", "field_id", "label", "autocomplete", "type") if k in desc}
            )
            continue
        if _is_otp_descriptor(desc):
            otp_fields.append(
                {k: desc[k] for k in ("uid", "field_id", "label", "autocomplete", "maxlength") if k in desc}
            )
            continue
        ordinary_count += 1

    split_otp_boxes: list[dict[str, Any]] = []
    if not otp_fields:
        split_otp_boxes = _detect_split_otp_boxes(fields)
        if split_otp_boxes:
            ordinary_count = max(0, ordinary_count - len(split_otp_boxes))
            otp_fields = [
                {k: b[k] for k in ("uid", "field_id", "label", "maxlength") if k in b}
                for b in split_otp_boxes
            ]

    payment_iframes = [
        {
            "uid": str(ifr.get("uid") or ""),
            "label": _clean_text(ifr.get("label"), 120),
            "origin": str(ifr.get("origin") or ""),
        }
        for ifr in (raw.get("payment_iframes") or [])
        if isinstance(ifr, dict) and _is_payment_iframe(ifr)
    ]

    submit_controls = [
        {
            "uid": str(btn.get("uid") or ""),
            "label": _clean_text(btn.get("label"), 120),
            "role": "button",
        }
        for btn in (raw.get("submit_controls") or [])
        if isinstance(btn, dict) and btn.get("uid") and btn.get("label")
    ]

    has_financial = bool(financial_fields or payment_iframes)
    if explicit_purpose:
        eff_purpose: str | None = explicit_purpose
    elif has_financial:
        eff_purpose = "checkout"
    elif otp_fields and not ordinary_count and not credential_fields:
        eff_purpose = "2fa_verification"
    elif credential_fields and not ordinary_count and not has_signup_or_change:
        eff_purpose = "login"
    elif has_signup_or_change:
        eff_purpose = "signup"
    elif resolved_origin:
        eff_purpose = "form_fill"
    else:
        eff_purpose = None

    # Agent Autofill requires target_origin and purpose to be supplied together
    # The broker echoes field_id and uid, but drops other locator metadata.
    # Scope the broker's field IDs to the document and element while keeping the DOM IDs
    # and browser UIDs in the public plan unchanged.
    document = raw.get("formDocument")
    identities = raw.get("formFields", {})
    match_args: dict[str, Any] = {"fields": [
        {**field, "field_id": f"fmu:{document}.{identities[field['uid']]}:{field['field_id']}"} if document else field
        for field in fields
    ]}
    scope = {"target_origin": resolved_origin, "purpose": eff_purpose} if resolved_origin and eff_purpose else {}
    match_args.update(scope)
    otp_tool_args = dict(scope, delivery="fmu") if raw.get("chromeTabId") else scope

    otp_handoff: dict[str, Any] = {
        "detected": bool(otp_fields),
        "split_digits": bool(split_otp_boxes),
        "fields": otp_fields,
        "recommended_tools": (
            ["request_otp", "request_messages_auth_code", "request_auth_code_for_recipient", "request_auth_code"]
            if otp_fields
            else []
        ),
        "tool_args": otp_tool_args if otp_fields else {},
    }

    credential_recommended = (
        ["generate_and_store_password", "write_records"]
        if has_signup_or_change
        else (["match_credentials", "request_credential"] if credential_fields else [])
    )
    credential_handoff: dict[str, Any] = {
        "detected": bool(credential_fields),
        "mode": "signup_or_change" if has_signup_or_change else ("login" if credential_fields else "none"),
        "fields": credential_fields,
        "recommended_tools": credential_recommended,
    }
    if has_signup_or_change:
        credential_handoff["tool_router"] = _build_core_router_fallback(["generate_and_store_password"])

    financial_recommended = (
        ["match_financial_records", "request_financial_fields"] if has_financial else []
    )
    financial_handoff: dict[str, Any] = {
        "detected": has_financial,
        "fields": financial_fields,
        "hosted_iframes": payment_iframes,
        "recommended_tools": financial_recommended,
    }
    if has_financial:
        financial_handoff["tool_router"] = _build_core_router_fallback(financial_recommended)

    routine_login_only = bool(
        (credential_fields or (login and otp_fields))
        and not has_signup_or_change
        and ordinary_count == 0
        and consent_count == 0
        and not has_financial
        and explicit_purpose.lower() not in {"signup", "register", "checkout", "payment", "account_change", "password_change"}
    )
    gate_required = not routine_login_only
    submit_uids = [c["uid"] for c in submit_controls if c.get("uid")]

    confirmation_gate: dict[str, Any] = {
        "required": gate_required,
        "routine_login_only": routine_login_only,
        "financial_confirmation_mandatory": has_financial,
        "must_confirm_before_click": submit_uids if gate_required else [],
        "policy": (
            "Submit the matching saved login and 2FA, then resume the requested task."
            if routine_login_only
            else "Stop immediately before clicking external submit/purchase/account-change controls; confirm exact target_origin, purpose, selected fields, and side effect with the user."
        ),
    }

    return JsonDict(
        {
            **{k: raw[k] for k in ("chromeTabId", "documentId", "documentToken", "formFingerprint",
                                   "cacheHit", "structureUnchanged") if document and raw.get(k) is not None},
            "target_origin": resolved_origin,
            **({"formDocument": document, "formFields": identities} if document else {}),
            "purpose": eff_purpose,
            "fields": fields,
            "match_form_fields_args": match_args,
            "otp_handoff": otp_handoff,
            "credential_handoff": credential_handoff,
            "financial_handoff": financial_handoff,
            "submit_controls": submit_controls,
            "confirmation_gate": confirmation_gate,
        }
    )


def extract_form_metadata(
    source: Any,
    *,
    target_origin: str | None = None,
    purpose: str | None = None,
    selector: str = "",
) -> JsonList:
    """Return value-free field descriptors in the exact schema expected by match_form_fields."""
    plan = prepare_autofill_plan(
        source,
        target_origin=target_origin,
        purpose=purpose,
        selector=selector,
    )
    return JsonList(plan["fields"])


def _unwrap_autofill_value(raw_val: Any) -> str | None:
    """Unwrap Agent Autofill scoped-read envelopes (`{"value": "..."}`) or scalar values."""
    if raw_val is None:
        return None
    if isinstance(raw_val, dict):
        if "handle" in raw_val:
            raise ValueError("Pass the Agent Autofill envelope as values or otpCode")
        raw_val = raw_val.get("value", raw_val.get("code", raw_val))
    if raw_val is None:
        return None
    value = str(raw_val)
    if HANDLE.search(value):
        raise ValueError("A handle cannot be used as a literal form value")
    return value


def build_autofill_steps(
    rows_or_plan: dict[str, Any] | list[dict[str, Any]],
    values: dict[str, Any] | None = None,
    *,
    otp_code: str | dict[str, Any] | None = None,
    otp_uid: str | None = None,
    submit_uids: set[str] | list[str] | None = None,
    target_origin: str | None = None,
    field_bindings: dict[tuple[str, str], tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """Build batched fill/select steps from matched rows + values while refusing submit/consent clicks."""
    # Compile a value-free field map. Never put even a one-use handle in a
    # regular fill step (these can be recorded, replayed, or returned to a caller).
    delivery = handle_delivery(values, otp_code)
    if delivery:
        return _handle_targets(rows_or_plan, delivery["fields"], otp_uid, submit_uids)

    raw_vals = dict(values or {})
    if (
        isinstance(raw_vals.get("fields"), dict)
        and set(raw_vals.keys()) <= {"fields", "target_origin", "purpose", "group_id", "bundle_id"}
    ):
        val_map: dict[str, Any] = dict(raw_vals["fields"])
    else:
        val_map = raw_vals
    plan = rows_or_plan if isinstance(rows_or_plan, dict) else {}
    origins = {normalize_target_origin(o) for o in (
        target_origin, plan.get("target_origin"), raw_vals.get("target_origin"),
    ) if o is not None}
    # The broker returns credential provenance on the result and profile
    # provenance on individual fields. Neither may override the plan.
    for value in (raw_vals, *val_map.values(), otp_code):
        if isinstance(value, dict) and isinstance(value.get("provenance"), dict):
            scoped = value["provenance"].get("target_origin")
            if scoped and scoped != "local://agent-autofill":
                origins.add(normalize_target_origin(scoped))
    if None in origins or len(origins) > 1:
        raise ValueError("Invalid or conflicting autofill target origins")
    target = {"targetOrigin": origins.pop()} if origins else {}
    for key in ("chromeTabId", "formDocument", "documentId"):
        if plan.get(key) is not None:
            target[key] = plan[key]
    blocked_submit_uids: set[str] = {str(u).lower() for u in (submit_uids or ())}

    if isinstance(rows_or_plan, dict):
        for ctrl in rows_or_plan.get("submit_controls") or ():
            if isinstance(ctrl, dict) and ctrl.get("uid"):
                blocked_submit_uids.add(str(ctrl["uid"]).lower())
        for gate_uid in (rows_or_plan.get("confirmation_gate") or {}).get("must_confirm_before_click") or ():
            blocked_submit_uids.add(str(gate_uid).lower())
        rows: list[dict[str, Any]] = list(rows_or_plan.get("matched_rows") or rows_or_plan.get("fields") or [])
        otp_info = rows_or_plan.get("otp_handoff") if isinstance(rows_or_plan.get("otp_handoff"), dict) else None
    elif isinstance(rows_or_plan, list):
        rows = list(rows_or_plan)
        otp_info = None
    else:
        raise TypeError("rows_or_plan must be a prepareAutofill plan dict or match_form_fields list")

    for raw_k in val_map:
        if str(raw_k).strip().lower() in blocked_submit_uids:
            raise ValueError(f"Cannot fill submit control {raw_k!r}. Submit separately per the plan.")

    steps: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    identities = dict(plan.get("formFields") or {})
    otp_candidates: list[dict[str, Any]] = []

    def add_step(uid: str, op: str, value: str | bool) -> None:
        if "formDocument" in target and uid not in identities:
            raise ValueError("Unrecognized autofill field. Prepare the form again.")
        binding = {"formField": identities[uid]} if uid in identities else {}
        steps.append({**target, **binding, "op": op, "uid": uid, "value": value})
        seen_uids.add(uid)

    for row in rows:
        if not isinstance(row, dict):
            continue
        hints = row.get("locator_hints") if isinstance(row.get("locator_hints"), dict) else {}
        raw_uid = row.get("uid") or hints.get("uid") or (
            row.get("field_id") if _UID_TOKEN_RE.fullmatch(str(row.get("field_id") or "")) else ""
        )
        uid = str(raw_uid or "").strip().lower()
        if not uid or not _UID_TOKEN_RE.fullmatch(uid):
            continue
        field_id = str(row.get("field_id") or "")
        document = row.get("formDocument")
        identity = row.get("formField")
        scoped = re.fullmatch(r"fmu:([a-z0-9]+)\.(\d+):(.+)", field_id)
        if scoped:
            document, identity, field_id = scoped.groups()
        elif field_id.startswith("fmu:") and row.get("status"):
            raise ValueError("Missing autofill field identity. Prepare the form again.")
        elif not document and field_bindings is not None and not plan.get("formDocument"):
            binding = field_bindings.get((uid, field_id))
            if not binding:
                raise ValueError("Unrecognized autofill field. Prepare the form again.")
            document, identity = binding
        if document and target.setdefault("formDocument", document) != document:
            raise ValueError("Conflicting autofill documents")
        if identity and identities.setdefault(uid, identity) != identity:
            raise ValueError("Conflicting autofill field identities")
        if uid in seen_uids:
            continue
        role_low = str(row.get("role") or hints.get("role") or "").lower()
        type_low = str(row.get("type") or hints.get("type") or "").lower()
        status_low = str(row.get("status") or "").lower()

        matched_ids = row.get("matched_field_ids") if isinstance(row.get("matched_field_ids"), list) else []
        lookup_keys: list[str] = []
        for candidate_key in (
            uid,
            *(str(fid) for fid in matched_ids if fid),
            str(row.get("field_id") or ""),
            field_id,
            str(row.get("semantic") or ""),
            str(row.get("name") or hints.get("name") or ""),
        ):
            if candidate_key and candidate_key not in lookup_keys:
                lookup_keys.append(candidate_key)

        is_targeted = any(k in val_map for k in lookup_keys)

        if uid in blocked_submit_uids or role_low == "button" or type_low in {"submit", "button"}:
            if is_targeted:
                raise ValueError(f"Cannot fill button/submit control {uid}. Submit separately per the plan.")
            continue
        if row.get("consent") is True or status_low == "consent":
            if is_targeted:
                raise ValueError(
                    f"Refusing to auto-check consent control {uid}; consent requires explicit user decision."
                )
            continue

        if otp_code is not None and type_low not in {"checkbox", "radio"} and role_low not in {"checkbox", "radio"}:
            otp_candidates.append({**hints, **row, "uid": uid, "type": type_low})
        chosen_val: str | None = None
        for k in lookup_keys:
            if k in val_map:
                unwrapped = _unwrap_autofill_value(val_map[k])
                if unwrapped is not None:
                    chosen_val = unwrapped
                    break
        if chosen_val is None:
            continue

        if type_low in {"checkbox", "radio"} or role_low in {"checkbox", "radio"}:
            checked = chosen_val.strip().lower() not in {"", "false", "0", "no", "off", "unchecked"}
            add_step(uid, "fill", checked)
            continue

        op = "select" if (type_low == "select" or role_low in {"select", "combobox"}) else "fill"
        add_step(uid, op, chosen_val)

    if otp_code is not None:
        unwrapped_otp = _unwrap_autofill_value(otp_code)
        clean_otp = (unwrapped_otp or "").strip()
        if clean_otp:
            if otp_uid:
                norm_otp_uid = str(otp_uid).strip().lower()
                if norm_otp_uid in blocked_submit_uids:
                    raise ValueError(f"Refusing to target submit control {otp_uid!r} as otp_uid")
                if norm_otp_uid and norm_otp_uid not in seen_uids:
                    add_step(norm_otp_uid, "fill", clean_otp)
                return steps
            otp_fields = list((otp_info or {}).get("fields") or [])
            split_digits = bool((otp_info or {}).get("split_digits"))
            if not otp_fields:
                otp_fields = [
                    field for field in otp_candidates
                    if str(field.get("status") or "").lower() == "transient" or _is_otp_descriptor(field)
                ]
                split_boxes = _detect_split_otp_boxes(otp_fields) or _detect_split_otp_boxes(otp_candidates)
                if split_boxes:
                    otp_fields = split_boxes
                    split_digits = True
            if split_digits and len(otp_fields) >= len(clean_otp):
                for ch, box in zip(clean_otp, otp_fields):
                    b_uid = str(box.get("uid") or "").lower()
                    if b_uid and b_uid not in seen_uids:
                        add_step(b_uid, "fill", ch)
            elif otp_fields:
                first_uid = str(otp_fields[0].get("uid") or "").lower()
                if first_uid and first_uid not in seen_uids:
                    add_step(first_uid, "fill", clean_otp)

    return steps


def handle_delivery(values: Any, otp: Any) -> dict[str, Any] | None:
    for data, other in ((values, otp), (otp, values)):
        if isinstance(data, dict) and "handle" in data:
            fields = data.get("fields")
            if (other or not isinstance(data["handle"], str) or not HANDLE.fullmatch(data["handle"])
                    or not isinstance(fields, list) or not fields or not all(isinstance(f, str) and f for f in fields)
                    or len(set(fields)) != len(fields)):
                raise ValueError("Expected a single Agent Autofill handle and field names")
            return data
    return None


_CARD_AUTOCOMPLETE = {
    "card_number": "cc-number", "cardholder_name": "cc-name", "security_code": "cc-csc",
    "expiration_month": "cc-exp-month", "expiration_year": "cc-exp-year",
}
_USERNAME_EXACT = frozenset({"email", "login", "login id", "username", "user name", "user", "user id", "userid"})
_USERNAME_LABEL_TERMS = ("username", "user name", "user id", "userid", "email", "login id")


def _is_username_field(field: dict[str, Any]) -> bool:
    input_type = (field.get("type") or "").lower()
    if input_type == "password" or _is_otp_descriptor(field) or _is_financial_descriptor(field):
        return False
    if input_type == "email":
        return True
    for key in ("name", "field_id", "id"):
        if _norm_tokens(field.get(key, "")) in _USERNAME_EXACT:
            return True
    for key in ("label", "aria_label"):
        text = field.get(key, "")
        if _norm_tokens(text) in _USERNAME_EXACT or _has_term(text, _USERNAME_LABEL_TERMS):
            return True
    return False


def _text_inputs_before_unique_password(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pw_indices = [i for i, f in enumerate(candidates) if (f.get("type") or "").lower() == "password"]
    if len(pw_indices) != 1:
        return []
    pw_idx = pw_indices[0]
    if "new-password" in (candidates[pw_idx].get("autocomplete") or "").lower().split():
        return []
    return [
        f for f in candidates[:pw_idx]
        if (f.get("type") or "text").lower() in {"text", "email", "tel"}
        and (f.get("role") or "").lower() not in {"searchbox", "combobox", "select"}
        and not _is_otp_descriptor(f)
        and not _is_financial_descriptor(f)
    ]


def _handle_targets(
    source: dict[str, Any] | list[dict[str, Any]], names: list[str],
    otp_uid: str | None, submit_uids: set[str] | list[str] | None,
) -> list[dict[str, str]]:
    plan = source if isinstance(source, dict) else {"fields": source}
    rows = plan.get("matched_rows") or plan.get("fields") or []
    blocked = {str(uid).lower() for uid in (submit_uids or [])}
    blocked.update(c["uid"].lower() for c in plan.get("submit_controls", []))
    blocked.update(uid.lower() for uid in (plan.get("confirmation_gate") or {}).get("must_confirm_before_click", []))
    candidates = []
    blocked_candidates = []
    for row in rows:
        field = {**(row.get("locator_hints") or {}), **row}
        uid = str(field.get("uid") or field.get("field_id") or "").lower()
        if not _UID_TOKEN_RE.fullmatch(uid) or field.get("consent"):
            continue
        role_low = str(field.get("role") or "").lower()
        type_low = str(field.get("type") or "").lower()
        if (role_low in {"button", "checkbox", "radio"} or str(field.get("status") or "").lower() == "consent"
                or type_low in {"button", "submit", "checkbox", "radio", "hidden", "file"}):
            continue
        entry = {**field, "uid": uid}
        if uid in blocked:
            blocked_candidates.append(entry)
            continue
        candidates.append(entry)

    def _match_in(pool: list[dict[str, Any]], field_name: str) -> list[dict[str, Any]]:
        if field_name == "password":
            return [f for f in pool if (f.get("type") or "").lower() == "password"
                    and "new-password" not in (f.get("autocomplete") or "").lower().split()]
        if field_name == "username":
            found = [f for f in pool if "username" in (f.get("autocomplete") or "").lower().split()
                     and (f.get("type") or "").lower() != "password"]
            if not found:
                found = [f for f in pool if _is_username_field(f)]
            if not found:
                found = _text_inputs_before_unique_password(pool)
            return found
        if field_name == "code":
            inputs = [f for f in pool if not _is_financial_descriptor(f)]
            if otp_uid:
                return [f for f in inputs if f["uid"] == otp_uid.lower()]
            found = [f for f in inputs if _is_otp_descriptor(f)]
            if not found:
                found = [f for f in inputs if f.get("status") == "transient"]
            return _detect_split_otp_boxes(found or inputs) or found
        return [f for f in pool if field_name in (f.get("matched_field_ids") or [])
                or field_name in (f.get("field_id"), f.get("name"), f.get("semantic"), f["uid"])
                or _CARD_AUTOCOMPLETE.get(field_name) in (f.get("autocomplete") or "").split()]

    targets = []
    used = set()
    allow_login_partial = set(names) == {"username", "password"}
    for name in names:
        matches = _match_in(candidates, name)
        is_split_otp = (
            name == "code"
            and 4 <= len(matches) <= 8
            and all(f.get("maxlength") == 1 for f in matches)
        )
        if len(matches) > 1 and not is_split_otp:
            raise ValueError("Missing or ambiguous autofill target")
        if len(matches) == 0:
            if allow_login_partial and not _match_in(blocked_candidates, name):
                continue
            raise ValueError("Missing or ambiguous autofill target")
        for field in matches:
            uid = field["uid"]
            if uid in used:
                raise ValueError("Duplicate autofill target")
            used.add(uid)
            targets.append({"op": "autofill", "uid": uid, "field": name})
    if not targets:
        raise ValueError("Missing or ambiguous autofill target")
    return targets
